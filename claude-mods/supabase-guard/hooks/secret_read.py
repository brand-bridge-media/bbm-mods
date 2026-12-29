#!/usr/bin/env python3
"""S1: a session query may use a secret, never return one (WORK-3282).

WHAT IT DOES. Answers one question about an `execute_sql` call: could the result carry a value
out of the Vault? Returns the reason to refuse it, or None.

WHY IT EXISTS. In a cloud session a query result is saved with the conversation, so a key that is
selected once stays readable there. Skills told sessions to do exactly that with the Webflow,
Gemini, R2 and Google keys until 2026-12-29 (WORK-3074, WORK-3282). Think of a safe: the job may
be done by someone standing inside it, but the contents are never carried out to the desk.

WHY IT BLOCKS FROM DAY ONE. These keys can change the live site and spend money, and a printed key
can only be fixed by replacing it. A wrong refusal costs one rewrite, and the refusal says how.
Review by 2027-03-29: keep, narrow or remove (claude-mods/README.md).

WHAT STAYS ALLOWED. The value inside the arguments of net.http_get/post/delete (a request header),
vault.create_secret/update_secret (a rotation), or length/md5/sha256/digest (a check that shows no
value); `is null` tests; names and descriptions; and every statement that only defines or grants a
function. A DO block returns nothing, so it is refused only when it also raises or stores.

LIMITS. A CTE that prepares the header is refused although it may be fine: put the select inside
the headers argument. Dynamic SQL (EXECUTE '...') and a stored function that returns a secret under
an unusual name are not seen. It is a reminder for a session in good faith, not a wall. Stdlib only.

Self-test: python3 secret_read.py --selftest
"""
from __future__ import annotations

import re
import sys

import sql_lexer
from page_regex import DO_BODY

SAFE_CALL = re.compile(r"(?<![\w$.])(?:net\.http_(?:get|post|delete)|vault\.(?:create|update)_secret"
                       r"|length|octet_length|char_length|md5|sha256|digest)\s*\(")
NULL_TEST = re.compile(r"(?<![\w$])decrypted_secret\s+is\s+(?:not\s+)?null\b")
# The column, a function that hands a secret back (public.get_secret, get_webflow_api_token...), or the raw decrypt.
VALUE = re.compile(r"(?<![\w$])(?:decrypted_secret(?![\w$])"
                   r"|get_(?:\w+_)?(?:secret|key|token|service_account)\s*\(|_crypto_aead\w*\s*\()")
VIEW = re.compile(r"(?<![\w$])decrypted_secrets(?![\w$])")
STAR = re.compile(r"(?:\bselect|\ball|\bdistinct|[,.])\s*\*")
# The view read as a plain source, with its alias. Any other use of its name is the whole row.
SOURCE = re.compile(r"(?:\bfrom|\bjoin|,)\s+(?:only\s+)?(?:vault\s*\.\s*)?decrypted_secrets(?![\w$])"
                    r"(?:\s+(?:as\s+)?(?!(?:where|on|using|join|inner|left|right|full|cross|natural|order|group"
                    r"|limit|offset|union|except|intersect|having|window|fetch|for|returning)\b)([a-z_]\w*))?")
DEFINES_ONLY = re.compile(r"(?:grant|revoke|alter|drop|comment)\b"
                          r"|create\s+(?:or\s+replace\s+)?(?:function|procedure|trigger|policy)\b")
SHOWS_OR_STORES = re.compile(r"\b(?:raise|insert|update|create|copy)\b")

REASON = (
    "S1 this query can return a secret value, and a result is saved with the conversation, so the key would "
    "stay there (bbm-work#3282). Safe way: build the header inside the request, e.g. select net.http_get(url, "
    "headers => jsonb_build_object('Authorization', 'Bearer ' || (select decrypted_secret from "
    "vault.decrypted_secrets where name = '...'))) as request_id, then read net._http_response by id; or run the "
    "workflow or Edge Function that reads the key itself. To see what is stored: select name, description, "
    "updated_at from vault.secrets. To check a value: length() or md5().")


def _without_safe_uses(text: str) -> str:
    """The statement with every safe call's arguments blanked out."""
    out, i = [], 0
    for m in SAFE_CALL.finditer(text):
        end = sql_lexer.close_paren(text, m.end() - 1)
        if m.start() < i or end < 0:
            continue
        out.append(text[i:m.start()] + " ? ")
        i = end + 1
    return NULL_TEST.sub(" ? ", "".join(out) + text[i:])


def _whole_row(text: str) -> bool:
    """`select d from vault.decrypted_secrets d`, to_jsonb(d), `table vault.decrypted_secrets`."""
    aliases = [m.group(1) for m in SOURCE.finditer(text) if m.group(1)]
    rest = SOURCE.sub(" from ? ", text)
    names = "|".join(["decrypted_secrets", *map(re.escape, aliases)])
    return bool(re.search(rf"(?<![\w$.])(?:vault\s*\.\s*)?(?:{names})(?![\w$])(?!\s*\.)", rest))


def _leaks(statement: str) -> bool:
    text = _without_safe_uses(statement)
    if VALUE.search(text):
        return True
    return bool(VIEW.search(text)) and (bool(STAR.search(text)) or _whole_row(text))


def check(sql: str) -> str | None:
    """The reason to refuse this SQL call, or None."""
    for st in sql_lexer.statements(sql):
        if not DEFINES_ONLY.match(st) and _leaks(st):
            return REASON
    for m in DO_BODY.finditer(sql):
        body = " ; ".join(sql_lexer.statements(m.group(2)))
        if SHOWS_OR_STORES.search(body) and _leaks(body):
            return REASON
    return None


def _selftest() -> int:
    checks = fails = 0
    one = "(select decrypted_secret from vault.decrypted_secrets where name = 'k')"

    blocked = {
        "what the skills said": "SELECT decrypted_secret FROM vault.decrypted_secrets WHERE name = 'webflow_api_token';",
        "quoted names": 'select "decrypted_secret" from "vault"."decrypted_secrets"',
        "alias column": "select s.decrypted_secret as v from vault.decrypted_secrets s",
        "a comment in the way": "select/**/decrypted_secret from vault.decrypted_secrets",
        "part of the value": "select left(decrypted_secret, 6) from vault.decrypted_secrets",
        "star": "select * from vault.decrypted_secrets",
        "alias star": "select name, s.* from vault.decrypted_secrets s",
        "whole row by alias": "select s from vault.decrypted_secrets s where s.name = 'k'",
        "whole row as json": "select to_jsonb(x) from vault.decrypted_secrets as x",
        "whole row by view name": "select decrypted_secrets from vault.decrypted_secrets",
        "table command": "table vault.decrypted_secrets",
        "second statement": "select 1; select decrypted_secret from vault.decrypted_secrets",
        "through a CTE": "with s as (select decrypted_secret v from vault.decrypted_secrets) select v from s",
        "getter": "select public.get_secret('webflow_api_token')",
        "named getter": "select get_webflow_api_token()",
        "service account getter": "select public.get_google_service_account()",
        "getter as a source": "select * from public.get_vault_secret('k')",
        "raw decrypt": "select vault._crypto_aead_det_decrypt(message := decode(secret, 'base64')) from vault.secrets",
        "copied into a table": "insert into public.t select decrypted_secret from vault.decrypted_secrets",
        "copied into a temp table": f"create temp table t as select {one} v",
        "beside a safe use": f"select net.http_get('u', headers => jsonb_build_object('a', {one})), {one}",
        "after a safe use": f"select length({one}), decrypted_secret from vault.decrypted_secrets",
        "a look-alike of a safe call": f"select public.length({one})",
        "unclosed safe call": "select net.http_get('u', (select decrypted_secret from vault.decrypted_secrets",
        "raised in a DO block": f"do $x$ declare v text; begin v := {one}; raise notice '%', v; end $x$",
    }
    allowed = {
        "in a request header": f"select net.http_get('u', headers => jsonb_build_object('x-cron-secret', {one}), "
                               "timeout_milliseconds => 60000) as request_id",
        "post with a Bearer header": f"select net.http_post(url := 'u', body := '{{}}'::jsonb, headers := "
                                     f"jsonb_build_object('Authorization', 'Bearer ' || {one})) as id",
        "one request per row": f"select m, net.http_get(m, headers => jsonb_build_object('a', {one})) from t m",
        "star beside a header": f"select *, net.http_get(u, headers => jsonb_build_object('a', {one})) from public.t",
        "getter in a header": "select net.http_post('u', headers => jsonb_build_object('x', public.get_enrich_secret()))",
        "two safe uses": f"select length({one}), md5({one})",
        "a safe call inside another": f"select length(md5('a') || {one})",
        "names and descriptions": "select name, description, updated_at from vault.secrets order by name",
        "names from the view": "select s.name from vault.decrypted_secrets s where s.name like 'g%' order by s.name",
        "names, no alias": "select name from vault.decrypted_secrets where name = 'k'",
        "count": "select count(*) from vault.decrypted_secrets",
        "is it set": "select name from vault.decrypted_secrets where decrypted_secret is not null",
        "rotation between entries": f"select vault.update_secret('00000000-0000-0000-0000-000000000000', {one})",
        "defining a getter": "create or replace function public.get_secret(p_name text) returns text language sql "
                             "as $$ select decrypted_secret from vault.decrypted_secrets where name = p_name $$",
        "granting a getter": "revoke all on function public.get_secret(text) from anon; "
                             "grant execute on function public.get_secret(text) to service_role",
        "a DO block that only sends": f"do $x$ declare v text; begin v := {one}; perform net.http_get('u', "
                                      "headers => jsonb_build_object('a', v)); end $x$",
        "text that mentions it": "insert into public.knowledge_memories (content) values ('never run select "
                                 "decrypted_secret from vault.decrypted_secrets')",
        "a comment that mentions it": "select 1 -- decrypted_secret from vault.decrypted_secrets",
        "searching function bodies": "select proname from pg_proc where prosrc ilike '%decrypted_secrets%'",
        "other names": "select my_decrypted_secret, target_key, get_keyword(1) from public.t",
        "empty": "",
    }
    for want, cases in ((True, blocked), (False, allowed)):
        for label, sql in cases.items():
            checks += 1
            if (check(sql) is not None) is not want:
                fails += 1
                sys.stderr.write(f"  FAIL: {label} should be {'blocked' if want else 'allowed'}\n")
    checks += 1
    if not all(w in REASON for w in ("net.http_get(", "vault.secrets", "workflow")):
        fails += 1
        sys.stderr.write("  FAIL: the refusal must name the safe ways\n")

    print(f"secret_read selftest: {checks - fails}/{checks} checks passed")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(_selftest() if "--selftest" in sys.argv else 0)

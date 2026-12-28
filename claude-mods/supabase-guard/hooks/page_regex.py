#!/usr/bin/env python3
"""P1: no regular expressions over the web pages pg_net saved in production (WORK-3273).

WHAT IT DOES. Answers one question about a SQL call: does it run a regular expression while
reading page bodies from `net._http_response`? Returns the reason to refuse it, or None.

WHY IT EXISTS. On 2026-12-28 at 21:08 UTC production Postgres stopped without a clean
shutdown while a session ran several regular expressions over eleven saved pages of about
500 KB each (HEALTH-1254). The link is likely, not proven: Postgres logged no reason. The
first query had already been stopped by a 60 second limit, so a time limit is not enough.
Think of a photocopier: one page is nothing, but this asks it to copy whole books at once,
on the same machine every other job depends on.

WHY IT BLOCKS FROM DAY ONE. A crash takes down every scheduled job, publish gate and price
write at once, and empties the saved pages. A wrong refusal costs one rewrite, and the
refusal says how. Review by 2027-03-28: keep, narrow or remove (claude-mods/README.md).

WHAT STAYS ALLOWED. `strpos` / `substr` / LIKE on pages, and regular expressions on the
small columns (`error_msg`, `content_type`) when the page body is not read. A stored
function's body is not judged: creating it runs nothing. A DO block's body IS judged.

LIMITS. One call is judged at a time and dynamic SQL (EXECUTE '...') is not read. It is a
reminder for a session in good faith, not a wall. Stdlib only.

Self-test: python3 page_regex.py --selftest
"""
from __future__ import annotations

import re
import sys

import sql_lexer

SAVED_PAGES = re.compile(r"(?<![\w$])_http_response(?![\w$])")
# The body column by name, or a star that brings it along. `count(*)` and `a * b` do not.
PAGE_BODY = re.compile(r"(?<![\w$])content(?![\w$])|(?:\bselect|\ball|\bdistinct|[,.])\s*\*")
REGEX_CALL = re.compile(r"(?<![\w$])regexp_\w+\s*\(")
# ~ ~* !~ !~* are regular expressions; ~~ and ~~* are only LIKE and ILIKE.
REGEX_OPERATOR = re.compile(r"(?<!~)~(?!~)")
SIMILAR_TO = re.compile(r"\bsimilar\s+to\b")
SUBSTRING = re.compile(r"(?<![\w$])substring\s*\(")
DO_BODY = re.compile(r"\bdo\s+(?:language\s+\w+\s+)?(\$\w*\$)(.*?)\1", re.I | re.S)

REASON = (
    "P1 this runs a regular expression over saved web pages (net._http_response.content). Two such queries "
    "most likely crashed production on 2026-12-28 (bbm-health-issues#1254). Safe way: find the text with "
    "strpos() and cut a short piece with substr() on a few rows by id, or fetch the page and parse it "
    "outside the database. A regular expression on error_msg or content_type is fine when the query does not "
    "also read content.")


def _pattern_substring(text: str) -> bool:
    """substring(x from 'pattern') and substring(x, 'pattern') are regular expressions too."""
    for m in SUBSTRING.finditer(text):
        end = sql_lexer.close_paren(text, m.end() - 1)
        args = text[m.end():end] if end >= 0 else text[m.end():]
        for sep in (",", "from", "similar"):
            parts = sql_lexer.split_top(args, sep)
            if len(parts) > 1 and re.match(r"e?'", parts[1]):
                return True
    return False


def check(sql: str) -> str | None:
    """The reason to refuse this SQL call, or None. The whole call is judged together, so a
    temp table filled from the saved pages and searched in the next statement is still seen."""
    parts = [sql] + [m.group(2) for m in DO_BODY.finditer(sql)]
    text = " ; ".join(st for p in parts for st in sql_lexer.statements(p))
    if not SAVED_PAGES.search(text) or not PAGE_BODY.search(text):
        return None
    if any(rx.search(text) for rx in (REGEX_CALL, REGEX_OPERATOR, SIMILAR_TO)) or _pattern_substring(text):
        return REASON
    return None


def _selftest() -> int:
    checks = fails = 0
    pages = "from net._http_response where id in (1, 2)"

    blocked = {
        "strip tags, the incident's shape": f"with p as (select id, regexp_replace(content, '<[^>]+>', ' ', 'g') t {pages}) "
                                            "select id, regexp_matches(t, 'Width[^0-9]*([0-9.]+)', 'g') from p",
        "regexp_match": f"select regexp_match(content, 'a') {pages}",
        "regexp_split_to_table": f"select regexp_split_to_table(content, 'a') {pages}",
        "~": "select id from net._http_response where content ~ 'sofa'",
        "~*": "select id from net._http_response where content ~* 'sofa'",
        "!~": "select id from net._http_response where content !~ 'sofa'",
        "no spaces round ~": "select id from net._http_response where content~'sofa'",
        "similar to": "select id from net._http_response where content similar to '%(a|b)%'",
        "substring from pattern": f"select substring(content from 'a.*b') {pages}",
        "substring from an E'' pattern": f"select substring(content from E'a\\\\d') {pages}",
        "substring, pattern": f"select substring(lower(content), 'a.*b') {pages}",
        "substring similar": f"select substring(content similar 'a' escape '#') {pages}",
        "second substring is the pattern": f"select substring(content, 1, 5), substring(content, 'a') {pages}",
        "unbalanced substring still read": "select id from net._http_response where substring(content from 'a'",
        "star brings the body": "select * from net._http_response where error_msg ~ 'x'",
        "alias star": "select 1, r.* from net._http_response r where r.error_msg ~ 'x'",
        "star after a comma": "select 1, * from net._http_response where error_msg ~ 'x'",
        "distinct star": "select distinct * from net._http_response where error_msg ~ 'x'",
        "all star": "select all * from net._http_response where error_msg ~ 'x'",
        "quoted names, upper case": 'SELECT REGEXP_REPLACE("content", \'a\', \'\') FROM "net"."_http_response"',
        "through a temp table": "create temp table t as select content from net._http_response; "
                                "select regexp_replace(content, 'a', '') from t",
        "inside a DO block": "do $x$ begin perform regexp_replace(content, 'a', '') from net._http_response; end $x$",
        "DO language": "DO LANGUAGE plpgsql $$ begin perform regexp_count(content, 'a')\n from net._http_response; end $$",
    }
    allowed = {
        "strpos and substr, the safe way": f"select id, substr(content, strpos(content, 'Width'), 200) {pages}",
        "position substring": f"select substring(content from 10 for 200), substring(content, 1, 5) {pages}",
        "substring from strpos": f"select substring(content from strpos(content, 'a') for 50) {pages}",
        "a FROM 'literal' after the substring closed": "select substring(content, 1, 5) from net._http_response "
                                                      "where created > trim(both from '2026-12-28')::date",
        "like and ilike": "select id from net._http_response where content like '%a%' or content ilike '%b%'",
        "like operators": "select id from net._http_response where content ~~ '%a%' or content !~~* '%b%'",
        "small column": "select id, status_code from net._http_response where error_msg ~* 'timeout'",
        "content_type is not the body": "select id from net._http_response where content_type ~ 'html'",
        "count(*) is not the body": "select count(*) from net._http_response where error_msg ~ 'timeout'",
        "multiplication is not the body": "select status_code * 2 from net._http_response where error_msg ~ 'x'",
        "another table": "select regexp_replace(content, 'a', '') from public.knowledge_memories",
        "a longer table name": "select regexp_replace(content, 'a', '') from public.cron_http_responses",
        "a table that only ends the same": "select regexp_replace(content, 'a', '') from public.x_http_response",
        "text that only mentions it": "insert into public.knowledge_memories (content) values "
                                      "('never run regexp_replace(content) on net._http_response')",
        "a comment that mentions it": f"select content {pages} -- not regexp_replace(",
        "a function being created": "create function public.f() returns int language sql set search_path = '' as "
                                    "$$ select count(*) from net._http_response where content ~ 'x' $$",
        "empty": "",
    }
    for want, cases in ((True, blocked), (False, allowed)):
        for label, sql in cases.items():
            checks += 1
            if (check(sql) is not None) is not want:
                fails += 1
                sys.stderr.write(f"  FAIL: {label} should be {'blocked' if want else 'allowed'}\n")
    checks += 1
    if not all(w in REASON for w in ("strpos()", "substr()", "outside the database")):
        fails += 1
        sys.stderr.write("  FAIL: the refusal must name the safe way\n")

    print(f"page_regex selftest: {checks - fails}/{checks} checks passed")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(_selftest() if "--selftest" in sys.argv else 0)

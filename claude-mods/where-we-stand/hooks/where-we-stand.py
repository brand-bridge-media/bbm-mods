#!/usr/bin/env python3
"""where-we-stand — the lookup behind the card (LC-1893). Read-only everywhere.

This file is the thin joint between the mod (register.ts, which owns the network calls and the
session limits) and the four single-job modules next to it:

  wws_trigger   WHEN is a card worth injecting?
  wws_checks    four sources, four receipts (PASS / BLOCK / NOT CHECKED)
  wws_card      conflicts, verdict, rendering

It does two more small things, both pure: it BUILDS the read-only SQL (so the queries live in
one reviewed place, not in TypeScript), and it PARSES what came back into the evidence the
checks read. It never opens a socket. register.ts runs the SQL through the session's own
Supabase MCP and calls GitHub through the session's own GitHub MCP, so the card needs no new
credential, no Edge Function and no cron.

Protocol: `python3 -I where-we-stand.py` reads ONE JSON object from stdin,
{"cmd": "...", ...}, and prints one JSON object. Commands:

  trigger          {tool_name, tool_input}                   -> wws_trigger.classify
  sql_knowledge    {terms, tickets, like?}                        -> {sql}
  sql_production   {terms, tickets, kind, refs?}             -> {sql, asked}   (refs: the moot read, LC-1907)
  moot_refs        {jira}                                    -> {needed, tickets, runs, slugs}
  parse_knowledge  {rows, terms?, tickets?} | {error}        -> {evidence}
  parse_production {rows, asked, functions_raw?, terms} | {error} -> {evidence}
  discover         {tickets, knowledge, production, jira?}   -> {tickets, prs}
  parse_issues     {tickets, items:[{key, issue, comments|error}]} -> {evidence, aliases, like}
  parse_prs        {asked, items:[{number, text|error}]} | {error} -> {evidence}
  render           {topic, today, evidence, terms?, tickets?} -> {card, verdict, receipts}
  normalize        {tickets?, terms?, prs?, kind?}           -> {kind, topic, tickets, terms, prs}  (on-demand tool)
  branch_ticket    {branch}                                  -> {tickets}  (the session's own ticket)
  gate             {transcript_path, stop_hook_active, cards} -> {block?}   (wws_gate, then wws_needs_you)
  t2_prs           {transcript_path}                         -> {prs}     (PRs a NEEDS YOU banner asks T2 approval for)
  t2_order         {transcript_path, t2_evidence, moot_blocks} -> {block?} (wws_t2_order, LCH-663)

Every identifier that reaches SQL is shape-checked first (ticket key, lowercase slug-like term,
14-digit version, integer id); anything else is dropped, never quoted.

Self-test: python3 where-we-stand.py --selftest
"""
from __future__ import annotations

import html
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wws_card  # noqa: E402
import wws_checks  # noqa: E402
import wws_gate  # noqa: E402
import wws_moot  # noqa: E402
import wws_needs_you  # noqa: E402
import wws_t2_order  # noqa: E402
import wws_trigger  # noqa: E402

TICKET = wws_trigger.TICKET
TERM = wws_trigger.TERM
VERSION = re.compile(r"^\d{14}$")
RUN_ID = wws_trigger.RUN_ID
BRANCH_TICKET = re.compile(r"^(work|health)(\d{1,6})(?:[-_]|$)", re.IGNORECASE)
KINDS = ("ticket-status", "diagnosis", "article-status")
MIGRATED = re.compile(r"\AMigrated from ([A-Z]{2,4}-\d{1,6})\b")  # first line of every issue copied from Jira
LIKE_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,39}")
LIKE_MAX = 4  # memories found only by likeness to the issue's title


def _tickets(vals) -> list:
    return [v for v in dict.fromkeys(str(x).upper() for x in vals or []) if TICKET.match(v)]


def _terms(vals) -> list:
    return [v for v in dict.fromkeys(str(x).lower() for x in vals or []) if TERM.match(v)]


def _prs(vals) -> list:
    """PR numbers as ints, from 694, "694" or "#694"; at most 5 (the card's PR cap); anything else is dropped."""
    if not isinstance(vals, list):
        return []
    return list(dict.fromkeys(int(str(v).strip().lstrip("#")) for v in vals if re.fullmatch(r"#?\d{1,7}", str(v).strip())))[:5]


def _arr(vals: list, cast: str = "text") -> str:
    return "array[" + ",".join("'" + v + "'" for v in vals) + f"]::{cast}[]" if vals else f"array[]::{cast}[]"


def like_words(text) -> str:
    """The plain words of a title, safe to quote: letters, digits and underscores only. Fewer than 3 words is too vague."""
    words = list(dict.fromkeys(LIKE_WORD.findall(str(text or ""))))[:20]
    return " ".join(words) if len(words) >= 3 else ""


def sql_knowledge(terms: list, tickets: list, like: str | None = "") -> str:
    """Memories matching any term or ticket (score = how many match), plus the few most like an issue's title (score 0:
    a new issue is named by no memory yet), plus the whole supersession chain of every hit so the card can walk to the
    terminal node; non-outdated articles. SELECT only."""
    words = like_words(like)
    near = f" union select id from public.knowledge_capture_similar('{words}', {LIKE_MAX})" if words else ""
    needles = _terms(terms) + [t.lower() for t in _tickets(tickets)]
    n = _arr(needles)
    hit = ("lower(t) = any(select lower(x) from unnest(m.topics) x) or m.content ilike '%'||t||'%' "
           "or m.source_id ilike t or m.id::text like t||'%'")
    return (
        f"with recursive t(t) as (select unnest({n})), "
        f"scored as (select m.id, m.created_at, (select count(*) from t where {hit}) s from public.knowledge_memories m), "
        f"base as ((select id from scored where s > 0 order by s desc, created_at desc limit 12){near}), "
        "chain(id) as (select id from base union select m.superseded_by from public.knowledge_memories m "
        "join chain c on m.id = c.id where m.superseded_by is not null) "
        "select json_build_object("
        "'memories', coalesce((select json_agg(json_build_object('id', m.id, 'is_active', m.is_active, "
        "'superseded_by', m.superseded_by, 'memory_type', m.memory_type, 'source_id', m.source_id, "
        "'created', to_char(m.created_at at time zone 'utc', 'YYYY-MM-DD'), 'content', left(m.content, 1600), """
        "'score', coalesce((select s from scored where scored.id = m.id), 0)) "
        "order by m.created_at desc) from public.knowledge_memories m where m.id in (select id from chain)), '[]'::json), "
        "'articles', coalesce((select json_agg(a) from (select ka.slug, ka.summary, ka.confidence, "
        "to_char(ka.last_verified_at at time zone 'utc', 'YYYY-MM-DD') as last_verified, ka.sc, "
        # `ctx` = the sentences AROUND a topic term. PR numbers and ticket keys are read from these windows
        # in Python (which also drops refs that name another repo), so a long article that cites fifty PRs
        # contributes only the few that are about this topic.
        # `wins` = a window of text around EVERY occurrence of a topic term, with its start position, so Python can
        # merge the overlapping ones (a regexp 'g' match would swallow the next occurrence's right-hand context).
        # Built from regexp_split_to_array, not substr(content, i, n) in a loop: that detoasts the whole article for
        # every character position and timed out at 60 s (measured).
        "(select coalesce(json_agg(json_build_object('p', o.p, 'w', o.w) order by o.p), '[]'::json) from ("
        "select cum.s - length(right(pp.a[k], 170)) as p, right(pp.a[k], 170) || substr(pp.c, cum.s, length(t.t)) || left(pp.a[k + 1], 170) as w "
        "from t, lateral (select left(ka.content, 60000) as c, regexp_split_to_array(left(ka.content, 60000), regexp_replace(t.t, '\\.', '\\\\.', 'g'), 'i') as a) pp, "
        "lateral generate_series(1, coalesce(array_length(pp.a, 1), 1) - 1) k, "
        "lateral (select (coalesce(sum(length(x)), 0) + (k - 1) * length(t.t) + 1)::int as s from unnest(pp.a[1:k]) x) cum "
        "order by (right(pp.a[k], 170) || left(pp.a[k + 1], 170) ~ '#[0-9]{3,5}') desc, cum.s limit 24) o) as wins "
        "from (select a2.slug, a2.title, a2.summary, a2.confidence, a2.last_verified_at, a2.content, "
        "(select count(*) from t where lower(t.t) = any(select lower(x) from unnest(a2.topics) x) or a2.slug ilike '%'||t.t||'%' "
        "or a2.title ilike '%'||t.t||'%' or a2.content ilike '%'||t.t||'%') as sc "
        "from public.knowledge_articles a2 where a2.confidence <> 'outdated') ka "
        "where ka.sc > 0 order by ka.sc desc, ka.last_verified_at desc nulls last limit 3) a), '[]'::json)) as j"
    )


def sql_moot(tickets: list, runs: list, slugs: list) -> str:
    """The moot read (LC-1907): for the run ids and article slugs a ticket's decision comments name, and every run whose
    jira_keys holds the ticket, the run's status and the article's publish date. Read-only, bounded."""
    rid = _arr([v for v in dict.fromkeys(str(x).lower() for x in runs or []) if RUN_ID.match(v)][:wws_moot.MAX_REFS])
    s = _arr(_terms(slugs)[:wws_moot.MAX_REFS])
    tk = _arr(_tickets(tickets))
    run_where = f"jira_keys && {tk} or article_slug = any({s}) or exists (select 1 from unnest({rid}) u where id::text like u||'%')"
    return (
        "select json_build_object("
        "'articles', coalesce((select json_agg(a) from (select slug, status, "
        "to_char(webflow_last_published at time zone 'utc', 'YYYY-MM-DD\"T\"HH24:MI\"Z\"') as webflow_last_published "
        f"from public.articles where slug = any({s}) or slug in (select article_slug from public.refresh_runs where {run_where}) "
        "order by webflow_last_published desc nulls last limit 12) a), '[]'::json), "
        "'runs', coalesce((select json_agg(r) from (select id, article_slug, status, current_stage, jira_keys, "
        "to_char(updated_at at time zone 'utc', 'YYYY-MM-DD\"T\"HH24:MI\"Z\"') as updated_at "
        f"from public.refresh_runs where {run_where} order by updated_at desc limit 12) r), '[]'::json)) as j"
    )


def moot_refs(jira: dict) -> dict:
    """What the moot read must look up, from the Jira slice: tickets whose newest comment still holds an open decision,
    and the run ids / slugs that comment and the comment that raised it name."""
    tickets, runs, slugs = [], [], []
    for t in (jira or {}).get("tickets") or []:
        if t.get("error") or not (t.get("comment") or {}).get("created"):
            continue
        items, _, refs = wws_moot.refs_for(t["comment"], t.get("comments") or [])
        if items:
            tickets.append(str(t["key"]))
            runs += refs["runs"]
            slugs += refs["slugs"]
    return {"needed": bool(tickets), "tickets": _tickets(tickets), "runs": list(dict.fromkeys(runs)), "slugs": _terms(slugs)}


def sql_production(terms: list, tickets: list, kind: str, refs: dict | None = None) -> tuple:
    """Publish dates, newest runs and applied migrations for what the topic names. Returns (sql, asked);
    `asked` is what the production check must find -- slugs only for an article-status topic, so a
    job name like catalog-ingest is never reported as an article that was not found."""
    if refs is not None:
        return sql_moot(tickets, refs.get("runs"), refs.get("slugs")), {"slugs": [], "runs": [], "migrations": [], "functions": []}
    ts = _terms(terms)
    tk = _tickets(tickets)
    versions = [v for v in dict.fromkeys(str(x) for x in terms or []) if VERSION.match(v)]
    run_ids = [v for v in ts if RUN_ID.match(v)]
    slugs = [v for v in ts if not RUN_ID.match(v) and not VERSION.match(v)]
    asked = {"slugs": slugs if kind == "article-status" else [], "runs": run_ids if kind == "article-status" else [],
             "migrations": versions, "functions": []}
    s = _arr(slugs)
    rid = _arr(run_ids)
    diag = kind == "diagnosis"
    names = _arr(ts)
    # For a diagnosis, the present tense is the cron schedule and the alert's own recurrence record, not a
    # ticket: "the 40s budget shipped" is only true if the job runs on the schedule it shipped with.
    extra = (
        ", 'crons', coalesce((select json_agg(c) from (select jobname, schedule, active from cron.job "
        f"where exists (select 1 from unnest({names}) u where jobname ilike '%'||u||'%') limit 3) c), '[]'::json)"
        ", 'alerts', coalesce((select json_agg(a) from (select check_type, severity, recurrence_count, "
        "to_char(last_seen_at at time zone 'utc', 'YYYY-MM-DD\"T\"HH24:MI\"Z\"') as last_seen, resolved_at is null as open "
        f"from public.pipeline_health_log where checked_at > now() - interval '30 days' and exists (select 1 from unnest({names}) u "
        "where details::text ilike '%'||u||'%' or check_type ilike '%'||u||'%') order by last_seen_at desc nulls last limit 3) a), '[]'::json)"
    ) if diag else ""
    sql = (
        "select json_build_object("
        "'articles', coalesce((select json_agg(a) from (select slug, status, "
        "to_char(webflow_last_published at time zone 'utc', 'YYYY-MM-DD\"T\"HH24:MI\"Z\"') as webflow_last_published "
        f"from public.articles where slug = any({s}) or exists (select 1 from unnest({s}) u where slug ilike '%'||u||'%') "
        "order by webflow_last_published desc nulls last limit 3) a), '[]'::json), "
        "'runs', coalesce((select json_agg(r) from (select id, article_slug, status, current_stage, jira_keys, "
        "to_char(updated_at at time zone 'utc', 'YYYY-MM-DD\"T\"HH24:MI\"Z\"') as updated_at "
        f"from public.refresh_runs where article_slug = any({s}) or jira_keys && {_arr(tk)} "
        f"or exists (select 1 from unnest({rid}) u where id::text like u||'%') "
        "order by updated_at desc limit 3) r), '[]'::json), "
        "'migrations', coalesce((select json_agg(g) from (select version, name from supabase_migrations.schema_migrations "
        f"where version = any({_arr(versions)})) g), '[]'::json)" + extra + ") as j"
    )
    return sql, asked


def _obj(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def parse_knowledge(p: dict) -> dict:
    if p.get("error"):
        return {"ok": False, "error": str(p["error"])[:200]}
    j = _obj((p.get("rows") or [{}])[0].get("j")) if p.get("rows") else None
    if not isinstance(j, dict):
        return {"ok": False, "error": "knowledge query returned no row"}
    arts = []
    for a in j.get("articles") or []:
        a = dict(a)
        a["ctx"] = wws_card.merge_windows(a.pop("wins", []))  # raw windows never leave this function
        arts.append(a)
    return {"ok": True, "memories": j.get("memories") or [], "articles": arts}


def parse_production(p: dict) -> dict:
    asked = dict(p.get("asked") or {})
    if p.get("error"):
        return {"ok": False, "error": str(p["error"])[:200], "asked": asked}
    j = _obj((p.get("rows") or [{}])[0].get("j")) if p.get("rows") else None
    if not isinstance(j, dict):
        return {"ok": False, "error": "production query returned no row", "asked": asked}
    if not isinstance(j.get("articles"), list) or not isinstance(j.get("runs"), list):
        # Both lists are always in the row the SQL builds; a row without them is a broken read, not an empty one (LC-1907).
        return {"ok": False, "error": "production query returned an unexpected shape", "asked": asked}
    terms = set(_terms(p.get("terms")))
    fns = [f for f in p.get("functions_raw") or [] if str(f.get("slug") or "") in terms]
    if fns:
        asked["functions"] = [f["slug"] for f in fns]
    return {"ok": True, "asked": asked, "articles": j.get("articles") or [], "runs": j.get("runs") or [],
            "migrations": j.get("migrations") or [], "crons": j.get("crons") or [], "alerts": j.get("alerts") or [],
            "functions": [{"slug": f.get("slug"), "version": f.get("version"),
                           "updated_at": _fn_day(f.get("updated_at"))} for f in fns]}


def _fn_day(v) -> str:
    """Edge-function updated_at arrives as epoch milliseconds or an ISO string."""
    if isinstance(v, (int, float)):
        import datetime
        return datetime.datetime.fromtimestamp(v / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
    return str(v or "")[:10]


def _issue_status(d: dict) -> str:
    """`open`, `closed` or `closed (not planned)`, plus the labels that say more than open: in-progress, deferred."""
    state = str(d.get("state") or "").lower()
    names = [str(x.get("name") if isinstance(x, dict) else x) for x in d.get("labels") or []]
    more = [n for n in names if n in ("in-progress", "deferred", "deprioritised", "needs-operator") or n.startswith("state:")]
    return f"{state} ({', '.join(more)})" if state == "open" and more else state


def parse_issues(p: dict) -> dict:
    """Per ticket, from the GitHub issue and the LAST page of its comments: state, title and the newest comment. Also what
    the knowledge read needs next: the retired Jira key the issue was copied from, and the title's words."""
    items = {str(i.get("key")): i for i in p.get("items") or [] if isinstance(i, dict)}
    out, aliases, like = [], [], ""
    for k in _tickets(p.get("tickets")):
        t: dict = {"key": k, "total": None, "comment": None}
        out.append(t)
        if k.split("-")[0] not in wws_card.ISSUE_KEYS:
            t["error"] = f'Jira is retired; its GitHub copy starts with "Migrated from {k}"'
            continue
        it = items.get(k) or {}
        d = _obj(it.get("issue"))
        d = d.get("issue") if isinstance(d, dict) and isinstance(d.get("issue"), dict) else d
        if it.get("error") or not isinstance(d, dict) or not d.get("state"):
            t["error"] = str(it.get("error") or "unreadable issue response")[:120]
            continue
        t.update(status=_issue_status(d), summary=str(d.get("title") or ""), updated=d.get("updated_at"), total=d.get("comments"))
        old = MIGRATED.match(str(d.get("body") or ""))
        aliases += [old.group(1)] if old else []
        like = like or str(d.get("title") or "")
        cs = _obj(it.get("comments"))
        cs = cs.get("comments") if isinstance(cs, dict) else cs
        cs = sorted((c for c in cs or [] if isinstance(c, dict) and c.get("created_at")), key=lambda c: str(c["created_at"]))
        if cs:
            new = cs[-1]
            t["comment"] = {"id": str(new.get("id") or ""), "created": new["created_at"], "author": (new.get("user") or {}).get("login"),
                            "body": str(new.get("body") or "")[:1500]}
            t["comments"] = [wws_moot.profile({"id": str(c.get("id") or ""), "created": c["created_at"], "body": str(c.get("body") or "")}) for c in cs]
            t["comments_complete"] = wws_moot.history_complete(t["total"], t["comments"])
    return {"evidence": {"ok": True, "tickets": out}, "aliases": aliases, "like": like}


def parse_prs(p: dict) -> dict:
    asked = [int(n) for n in p.get("asked") or [] if str(n).isdigit()]
    if p.get("error"):
        return {"ok": False, "error": str(p["error"])[:200], "asked": asked}
    prs = []
    for it in p.get("items") or []:
        n = it.get("number")
        d = _obj(it.get("text")) if it.get("text") else None
        if it.get("error") or not isinstance(d, dict):
            prs.append({"number": n, "error": str(it.get("error") or "unreadable PR response")[:120]})
            continue
        prs.append({"number": n, "state": d.get("state"), "merged": bool(d.get("merged")) or bool(d.get("merged_at")),
                    "merged_at": d.get("merged_at"), "updated_at": d.get("updated_at"), "base": (d.get("base") or {}).get("ref"),
                    "sha": d.get("merge_commit_sha") or (d.get("merge_commit") or {}).get("sha"),
                    "head_sha": (d.get("head") or {}).get("sha"),
                    "title": d.get("title"), "keys": sorted(set(wws_checks.KEY.findall(f"{d.get('title') or ''} {d.get('body') or ''}")))})
    return {"ok": True, "asked": asked, "prs": prs}


def normalize(p: dict) -> dict:
    """A hand-made lookup request (the on-demand tool): only validated tickets and terms survive, and
    `kind` defaults so that a job name is never demanded as an article."""
    tickets, terms = _tickets(p.get("tickets")), _terms(p.get("terms"))
    # LCH-554: PR numbers are a lookup subject of their own, so a PR-only status claim has a request the tool accepts.
    prs = _prs(p.get("prs"))
    kind = p.get("kind") if p.get("kind") in KINDS else ("ticket-status" if tickets and not terms else "diagnosis")
    return {"kind": kind, "topic": " ".join(tickets + terms + [f"#{n}" for n in prs])[:80], "tickets": tickets, "terms": terms, "prs": prs}


def branch_ticket(branch) -> dict:
    """The ticket a session's own branch names (`work3089-lookup` -> WORK-3089), for the session-start card."""
    m = BRANCH_TICKET.match(str(branch or "").strip().split("/")[-1])
    return {"tickets": [f"{m.group(1).upper()}-{int(m.group(2))}"]} if m else {"tickets": []}


def render(p: dict) -> dict:
    receipts = wws_checks.run_all(p.get("evidence") or {})
    found = wws_card.conflicts({}, receipts)
    terms = _terms(p.get("terms")) + _tickets(p.get("tickets"))
    dm = {r["source"]: r for r in receipts}.get(wws_moot.SOURCE) or {}
    # What the NEEDS YOU guard keeps from this card: per ticket the card read, the moot sentence (if any), and the receipt.
    moot = {m["ticket"]: m["message"] for m in (dm.get("facts") or {}).get("moot") or []}
    return {"card": wws_card.render(str(p.get("topic") or "?")[:80], str(p.get("today") or "")[:10], receipts, terms),
            "verdict": wws_card.verdict(receipts, found), "receipts": [{k: r[k] for k in ("source", "verdict", "reason")} for r in receipts],
            "moot": {"verdict": dm.get("verdict"), "reason": dm.get("reason"), "tickets": moot,
                     "open": [a["ticket"] for a in (dm.get("facts") or {}).get("open") or []],
                     "clean": list((dm.get("facts") or {}).get("clean") or []),
                     "unchecked": dict((dm.get("facts") or {}).get("unchecked") or {})}}


def handle(p: dict) -> dict:
    cmd = p.get("cmd")
    if cmd == "trigger":
        return wws_trigger.classify(p.get("tool_name"), p.get("tool_input"))
    if cmd == "sql_knowledge":
        return {"sql": sql_knowledge(p.get("terms"), p.get("tickets"), p.get("like"))}
    if cmd == "sql_production":
        sql, asked = sql_production(p.get("terms"), p.get("tickets"), str(p.get("kind") or ""), p.get("refs"))
        return {"sql": sql, "asked": asked}
    if cmd == "moot_refs":
        return moot_refs(p.get("jira") or {})
    if cmd == "parse_knowledge":
        return {"evidence": parse_knowledge(p)}
    if cmd == "parse_production":
        return {"evidence": parse_production(p)}
    if cmd == "discover":
        return wws_card.discover(_tickets(p.get("tickets")), p.get("knowledge"), p.get("production"), p.get("jira"))
    if cmd == "parse_issues":
        return parse_issues(p)
    if cmd == "parse_prs":
        return {"evidence": parse_prs(p)}
    if cmd == "render":
        return render(p)
    if cmd == "normalize":
        return normalize(p)
    if cmd == "branch_ticket":
        return branch_ticket(p.get("branch"))
    if cmd == "gate":
        why = wws_gate.evaluate(p) or wws_needs_you.evaluate(p)
        return {"block": why} if why else {}
    if cmd == "t2_prs":
        return {"prs": wws_t2_order.asked_prs(wws_t2_order.reply_of(p))}
    if cmd == "t2_order":
        why = wws_t2_order.evaluate(p)
        return {"block": why} if why else {}
    return {"error": f"unknown cmd {cmd!r}"}


def _selftest() -> int:
    fails: list[str] = []
    total = [0]

    def ck(cond: bool, msg: str) -> None:
        total[0] += 1
        if not cond:
            fails.append(msg)

    ck(_tickets(["lc-1", "LC-1", "bad key", "x'; drop", "LCH-22"]) == ["LC-1", "LCH-22"], "tickets: upper-cased, deduped, shape-checked")
    ck(_terms(["Catalog-Ingest", "catalog-ingest", "a'b", "ab", "ok_term"]) == ["catalog-ingest", "ok_term"], "terms: lower-cased, deduped, shape-checked")
    ck(_arr([]) == "array[]::text[]" and _arr(["a-b", "c"]) == "array['a-b','c']::text[]", "array literal")

    k = sql_knowledge(["catalog-ingest", "bad'term"], ["LC-1345", "nope"])
    ck("array['catalog-ingest','lc-1345']::text[]" in k and "bad'term" not in k and "nope" not in k, "knowledge: only validated needles reach SQL")
    ck("union select m.superseded_by" in k and "with recursive t(t)" in k, "knowledge: the supersession chain is fetched recursively (plain WITH cannot self-reference)")
    ck(not re.search(r"\b(insert|update|delete|drop|alter)\b", k, re.IGNORECASE), "knowledge SQL is read-only")
    ck("regexp_split_to_array(left(ka.content, 60000)" in k and "as wins" in k and "limit 24" in k and "regexp_matches(ka.content" not in k and "substr(ka.content" not in k, "knowledge: articles return a window per term occurrence with its position (bounded, no per-character detoast); Python merges the overlapping ones")
    ck("~ '#[0-9]{3,5}') desc, cum.s limit 24" in k, "knowledge: windows that cite a PR come first, so the cap does not cut them")
    ck("substr(pp.c, cum.s, length(t.t))" in k, "knowledge: the matched text in a window is the article's own, not the lowercased search term (verbatim quotes)")
    ck("a2.content ilike '%'||t.t||'%'" in k and "order by ka.sc desc" in k, "knowledge: articles rank by terms matched anywhere in them, body included")
    ck("left(m.content, 1600)" in k, "knowledge: memories keep enough text to cite a PR late in the body")
    ck("'score', coalesce((select s from scored" in k, "knowledge: each memory carries its match score so the card can rank by relevance")
    ck("confidence <> 'outdated'" in k and "limit 12" in k and "limit 3" in k, "knowledge: outdated articles excluded, result sizes capped")
    ck("array[]::text[]" in sql_knowledge([], []), "empty needles still build")

    sql, asked = sql_production(["most-comfortable-couches", "896655cd", "20261008120000"], ["LC-1860"], "article-status")
    ck(asked == {"slugs": ["most-comfortable-couches"], "runs": ["896655cd"], "migrations": ["20261008120000"], "functions": []}, "production: asked for an article-status topic")
    ck("jira_keys && array['LC-1860']::text[]" in sql and "schema_migrations" in sql, "production SQL reads runs by ticket and migrations")
    ck("webflow_last_published" in sql and not re.search(r"\b(insert|update|delete|drop|alter)\b", sql, re.IGNORECASE), "production SQL is read-only")
    _, asked2 = sql_production(["catalog-ingest"], [], "diagnosis")
    ck(asked2["slugs"] == [] and asked2["runs"] == [], "a diagnosis term is never demanded as an article")
    dsql, _ = sql_production(["catalog-ingest"], [], "diagnosis")
    ck("from cron.job" in dsql and "from public.pipeline_health_log" in dsql and "interval '30 days'" in dsql, "a diagnosis also reads the cron schedule and the alert's recurrence record")
    ck("cron.job" not in sql and "pipeline_health_log" not in sql, "an article-status lookup does not")
    ck(not re.search(r"\b(insert|update|delete|drop|alter)\b", dsql, re.IGNORECASE), "diagnosis SQL is read-only")
    ck(sql_production(["bad'x"], [], "article-status")[1]["slugs"] == [], "invalid slug dropped")

    near = sql_knowledge([], ["WORK-1"], "Show the brand's return window'); drop table x")
    ck("knowledge_capture_similar('Show the brand return window drop table', 4)" in near and "work-1" in near, "a title is reduced to plain words before it is quoted")
    ck("knowledge_capture_similar" not in sql_knowledge(["a-b"], [], "Fix it") + sql_knowledge(["a-b"], []), "a title of fewer than 3 words is too vague to search by")

    ck(parse_knowledge({"error": "boom"}) == {"ok": False, "error": "boom"}, "knowledge error is carried")
    ck(parse_knowledge({"rows": []})["ok"] is False, "no row is not ok")
    ck(parse_knowledge({"rows": [{"j": {"memories": [{"id": "a"}], "articles": []}}]}) == {"ok": True, "memories": [{"id": "a"}], "articles": []}, "knowledge rows parsed")
    pk = parse_knowledge({"rows": [{"j": {"memories": [], "articles": [{"slug": "s", "sc": 2, "wins": [{"p": 1, "w": "catalog-ingest claimed 8% (see PR #770)"[:25]}, {"p": 20, "w": "catalog-ingest claimed 8% (see PR #770)"[19:]}]}]}}]})
    ck("wins" not in pk["articles"][0] and pk["articles"][0]["ctx"] == ["catalog-ingest claimed 8% (see PR #770)"], "raw windows become merged passages and are dropped from the evidence")
    ck(parse_knowledge({"rows": [{"j": json.dumps({"memories": [], "articles": [{"slug": "s"}]})}]})["articles"] == [{"slug": "s", "ctx": []}], "json as text")
    ck(parse_knowledge({"rows": [{"j": "not json"}]})["ok"] is False, "garbage is not ok")

    pe = parse_production({"error": "e", "asked": {"slugs": ["a"]}})
    ck(pe["ok"] is False and pe["asked"] == {"slugs": ["a"]}, "production error keeps what was asked")
    pj = {"j": {"articles": [{"slug": "a"}], "runs": [], "migrations": []}}
    pp = parse_production({"rows": [pj], "asked": {"slugs": ["a"]}, "terms": ["catalog-ingest"],
                           "functions_raw": [{"slug": "catalog-ingest", "version": 12, "updated_at": 1760000000000}, {"slug": "other", "version": 1}]})
    ck(pp["ok"] and pp["asked"]["functions"] == ["catalog-ingest"] and pp["functions"][0]["version"] == 12, "functions are filtered to the topic")
    ck(pp["functions"][0]["updated_at"] == "2025-10-09", "function updated_at epoch ms becomes a date")
    ck(_fn_day("2026-10-08T01:00:00Z") == "2026-10-08" and _fn_day(None) == "", "fn day from text")
    ck(parse_production({"rows": [], "asked": {}})["ok"] is False, "no production row")
    pc = parse_production({"rows": [{"j": {"articles": [], "runs": [], "migrations": [], "crons": [{"jobname": "daily-catalog-ingest"}], "alerts": [{"check_type": "cron_http_failure"}]}}], "asked": {}, "terms": []})
    ck(pc["crons"][0]["jobname"] == "daily-catalog-ingest" and pc["alerts"][0]["check_type"] == "cron_http_failure", "production: crons and alerts are carried")

    def iss(n=0, title="Fix the slow queue", body="b", state="open", labels=(), **extra):
        return json.dumps({"issue": {"state": state, "title": title, "body": body, "comments": n, "updated_at": "2026-12-23T10:00:00Z", "labels": list(labels)}, **extra})

    def com(*bodies):
        return json.dumps({"comments": [{"id": i, "created_at": f"2026-12-{i:02d}T10:00:00Z", "user": {"login": "S"}, "body": b} for i, b in enumerate(bodies, 1)]})

    def one(**item):
        return parse_issues({"tickets": ["WORK-1"], "items": [{"key": "WORK-1", **item}]})["evidence"]["tickets"][0]

    pi = parse_issues({"tickets": ["WORK-1", "HEALTH-2", "LC-3", "WORK-4"], "items": [
        {"key": "WORK-1", "issue": iss(2, labels=["track:seo", "in-progress"], body="Migrated from LC-2510 (link)"), "comments": com("first", "removed " + "x" * 2000)},
        {"key": "HEALTH-2", "error": "HTTP 401"}, "junk"]})
    t1, t2, t3, t4 = pi["evidence"]["tickets"]
    ck(pi["evidence"]["ok"] is True and t1["status"] == "open (in-progress)" and t1["summary"] == "Fix the slow queue" and t1["updated"] == "2026-12-23T10:00:00Z" and t1["total"] == 2, "issue: state with the label that says more, title, date")
    ck(t1["comment"]["created"] == "2026-12-02T10:00:00Z" and t1["comment"]["author"] == "S" and t1["comment"]["id"] == "2" and t1["comment"]["body"].startswith("removed") and len(t1["comment"]["body"]) == 1500, "issue: the newest comment, at most 1500 characters")
    ck(t1["comments_complete"] is True and len(t1["comments"]) == 2, "issue: the whole thread was read")
    ck(t2["error"] == "HTTP 401" and "status" not in t2, "issue: a failed read is carried on that ticket")
    ck("Migrated from LC-3" in t3["error"], "a retired Jira key says how to find its copy")
    ck(t4["error"] == "unreadable issue response" and t4["total"] is None, "issue: one never read is an error, not an empty ticket")
    ck(pi["aliases"] == ["LC-2510"] and pi["like"] == "Fix the slow queue", "the old key and the title feed the knowledge read")
    ck(parse_issues({"tickets": ["WORK-1"], "items": [{"key": "WORK-1", "issue": iss(body="see Migrated from LC-1")}]})["aliases"] == [], "only a first line names the old key")
    ck(parse_issues({}) == {"evidence": {"ok": True, "tickets": []}, "aliases": [], "like": ""}, "no ticket, nothing read")
    ck(one(issue=iss(state="closed", labels=["in-progress"]))["status"] == "closed" and one(issue=iss(labels=[{"name": "deferred"}, {"name": "x"}]))["status"] == "open (deferred)", "a closed issue is closed whatever its labels; label objects are read too")
    ck(one(issue=iss(0))["comment"] is None and one(issue=iss(0))["total"] == 0, "zero comments")
    ck(one(issue=iss(1), comments="oops")["comment"] is None and wws_checks.check_jira({"ok": True, "tickets": [one(issue=iss(1), comments="oops")]})["verdict"] == wws_checks.NOT_CHECKED, "comments that could not be read are NOT CHECKED, never none")
    ck(one(issue=json.dumps({"state": "open", "comments": 1}), comments=json.dumps([{"created_at": "2026-12-01T00:00:00Z"}]))["comment"]["body"] == "", "the bare GitHub shape is read too")
    ck(one(issue='"x"')["error"] == one(issue="{}")["error"] == "unreadable issue response", "an answer without a state is an error")
    ck(one(issue=iss(1), comments=json.dumps(["x", {"body": "no date"}, {"created_at": "2026-12-01T00:00:00Z", "body": "y"}]))["comment"]["body"] == "y", "a comment that is not a record, or has no date, is skipped")
    ck(one(issue=iss(250), comments=com("a"))["comments_complete"] is False, "a thread longer than the page read says so")

    body = json.dumps({"state": "closed", "merged": True, "merged_at": "2026-07-05T00:00:00Z", "base": {"ref": "main"}, "title": "LCH-224 fix", "body": "Refs LC-1345"})
    pr = parse_prs({"asked": [694, "x", 770], "items": [{"number": 694, "text": body}, {"number": 770, "error": "404"}]})
    ck(pr["asked"] == [694, 770] and pr["prs"][0]["merged"] and pr["prs"][0]["base"] == "main", "PR parsed")
    ck(pr["prs"][0]["keys"] == ["LC-1345", "LCH-224"] and pr["prs"][1]["error"] == "404", "PR keys from title and body; per-PR error")
    shaed = parse_prs({"asked": [1, 2], "items": [{"number": 1, "text": json.dumps({"state": "closed", "merged": True, "merge_commit_sha": "abc123", "updated_at": "2026-07-05T00:00:00Z", "base": {"ref": "main"}})},
                                                  {"number": 2, "text": json.dumps({"state": "closed", "merged": True, "merge_commit": {"sha": "def456"}, "base": {"ref": "main"}})}]})
    ck(shaed["prs"][0]["sha"] == "abc123" and shaed["prs"][0]["updated_at"] == "2026-07-05T00:00:00Z" and shaed["prs"][1]["sha"] == "def456", "PR evidence carries the merge commit sha and the last update")
    ck(parse_prs({"asked": [1], "items": [{"number": 1, "text": json.dumps({"state": "open", "merged": False, "base": {"ref": "main"}})}]})["prs"][0]["merged"] is False, "open PR")
    ck(parse_prs({"asked": [1], "items": [{"number": 1, "text": json.dumps({"state": "closed", "merged_at": "2026-01-01", "base": {}})}]})["prs"][0]["merged"] is True, "merged_at implies merged")
    ck(parse_prs({"asked": [1], "items": [{"number": 1, "text": "garbage"}]})["prs"][0]["error"] == "unreadable PR response", "garbage PR")
    ck(parse_prs({"asked": [1], "error": "403"}) == {"ok": False, "error": "403", "asked": [1]}, "github error")

    ev = {"knowledge": {"ok": True, "memories": [], "articles": []}}
    out = render({"topic": "t", "today": "2026-10-22T00:00", "evidence": ev})
    ck(out["verdict"] == "not verified" and out["card"].startswith("WHERE WE STAND — t (as of 2026-10-22)"), "render: nothing external means not verified")
    ck([r["source"] for r in out["receipts"]] == ["knowledge", "jira", "github", "production", "decision_moot"], "render: five receipts")

    # --- LC-1907: the LC-1755 case end to end through the joint (real comment ids and dates; production read 2026-10-23)
    raw = [("121832", "2026-10-09T17:09:51Z", "Started."),
           ("122959", "2026-10-10T01:11:20Z", "Open: the operator's \"Most Durable\" ruling. Run f312eb7b blocked in run-heading-research, asked 20261010."),
           ("122964", "2026-10-10T01:13:26Z", "Still waiting on the \"Most Durable\" ruling."),
           ("151900", "2026-10-22T22:53:27Z", "STATE (2026-10-22): OPEN. Remaining: a live v2_s2b research session end to end on a real run, and the operator's open \"Most Durable\" ruling.")]
    pj = parse_issues({"tickets": ["WORK-1755"], "items": [{"key": "WORK-1755", "issue": iss(4), "comments": json.dumps({"comments": [
        {"id": int(i), "created_at": at, "user": {"login": "BBM"}, "body": b} for i, at, b in raw]})}]})["evidence"]
    t = pj["tickets"][0]
    ck(t["comment"]["id"] == "151900" and t["comments_complete"] is True and [c["id"] for c in t["comments"]] == [r[0] for r in raw], "LC-1755: the newest comment's id and the comment profiles are carried")
    ck(t["comments"][1]["r"] == ["f312eb7b"] and t["comments"][1]["s"] == ["run-heading-research"], "LC-1755: run ids and slugs are picked from a comment (a date is neither)")
    for label, tot, want in (("exact", 4, True), ("missing", None, False), ("larger than the page", 250, False), ("more than the comments read", 6, False)):
        ck(one(issue=iss(tot), comments=com("a", "b", "c", "d"))["comments_complete"] is want, f"parse_issues: comments_complete for a total that is {label} is {want}")
    mr = moot_refs(pj)
    ck(mr == {"needed": True, "tickets": ["WORK-1755"], "runs": ["f312eb7b"], "slugs": ["run-heading-research"]}, "moot_refs: the run id comes from the comment that raised the decision")
    withc = {"key": "LC-3", "comment": {"created": "2026-10-01T00:00Z", "body": "Awaiting operator ruling."}}
    ck(moot_refs({"tickets": [{**withc, "error": "404"}]})["needed"] is False and moot_refs({"tickets": [{"key": "LC-3", "comment": {"body": "Awaiting operator ruling."}}]})["needed"] is False and moot_refs({"tickets": [withc]})["tickets"] == ["LC-3"], "moot_refs: a ticket that errored, or whose comment has no date, is not looked up; a readable one is")
    ck(moot_refs({"tickets": [{"key": "LC-9", "comment": {"created": "2026-10-01T00:00Z", "body": "Shipped."}}]})["needed"] is False and moot_refs(None)["needed"] is False, "moot_refs: no open decision, no second read")
    msql, masked = sql_production([], ["WORK-1755"], "ticket-status", mr)
    ck("jira_keys && array['WORK-1755']::text[]" in msql and "like u||'%'" in msql and "array['f312eb7b']::text[]" in msql and "array['run-heading-research']::text[]" in msql, "moot SQL: the ticket's own runs, the named run ids and slugs")
    ck("webflow_last_published" in msql and "refresh_runs" in msql and not re.search(r"\b(insert|update|delete|drop|alter)\b", msql, re.IGNORECASE) and masked["slugs"] == [], "moot SQL: reads the publish date and run status only, read-only, asks the topic check for nothing")
    ck("bad'x" not in sql_production([], ["LC-1"], "x", {"runs": ["bad'x", "zzzzzzzz"], "slugs": ["bad'x"]})[0], "moot SQL: only shape-checked ids reach it")
    ck("array[]::text[]" in sql_production([], [], "x", {"runs": [], "slugs": []})[0], "moot SQL: no refs is still valid SQL")
    ck(parse_production({"rows": [{"j": {}}], "asked": {}})["ok"] is False and parse_production({"rows": [{"j": {"articles": [], "runs": "x"}}], "asked": {}})["ok"] is False and parse_production({"rows": [{"j": {"articles": [], "runs": []}}], "asked": {}})["ok"] is True, "parse_production: a row without both lists is a broken read, not an empty one")
    prod = parse_production({"rows": [{"j": {"articles": [{"slug": "best-kid-pet-friendly-sofas", "status": "published", "webflow_last_published": "2026-10-21T17:01Z"}],
                                             "runs": [{"id": "f312eb7b-9b8a-49c0-8c2e-00446c76f199", "article_slug": "best-kid-pet-friendly-sofas", "status": "blocked", "updated_at": "2026-10-22T22:52Z", "jira_keys": []}]}}],
                             "asked": masked, "terms": []})
    lc = render({"topic": "WORK-1755", "today": "2026-10-23", "tickets": ["WORK-1755"], "evidence": {"jira": pj, "production": {"ok": True, "asked": {}}, "moot_production": prod}})
    ck(lc["moot"]["open"] == [] and lc["moot"]["clean"] == [] and lc["moot"]["unchecked"] == {}, "render: the per-ticket lists ride along with the moot summary")
    ck(lc["verdict"] == "conflict" and "open decision on WORK-1755 may be moot: best-kid-pet-friendly-sofas published 2026-10-21 after it was raised (comment 122959, 2026-10-10)" in lc["card"], "LC-1755: the card shows the CONFLICT and the verdict is conflict")
    ck("decision_moot BLOCK" in lc["card"] and list(lc["moot"]["tickets"]) == ["WORK-1755"] and lc["moot"]["verdict"] == "BLOCK", "LC-1755: the receipt is on the card and the guard gets the moot ticket")
    neg = render({"topic": "WORK-1755", "today": "2026-10-23", "tickets": ["WORK-1755"], "evidence": {"jira": pj, "production": {"ok": True, "asked": {}}, "moot_production": {**prod, "articles": [], "runs": []}}})
    ck("decision_moot PASS" in neg["card"] and neg["moot"]["tickets"] == {} and neg["verdict"] != "conflict", "negative: an open decision with no linked published article or closed run stays OPEN")
    blind = render({"topic": "WORK-1755", "today": "2026-10-23", "tickets": ["WORK-1755"], "evidence": {"jira": pj, "production": {"ok": True, "asked": {}}}})
    ck(blind["moot"]["verdict"] == "NOT CHECKED" and blind["moot"]["tickets"] == {}, "render: with an open decision and no moot read the receipt is NOT CHECKED; the topic's own production read does not stand in for it")
    ck(neg["moot"]["open"] == ["WORK-1755"] and neg["moot"]["clean"] == [], "render: an open decision with no linked publish is listed under open")
    ck(list(blind["moot"]["unchecked"]) == ["WORK-1755"] and blind["moot"]["open"] == [], "render: an unread decision is listed under unchecked, not open")
    shipped = render({"topic": "LC-9", "today": "2026-10-23", "tickets": ["LC-9"], "evidence": {"jira": {"ok": True, "tickets": [{"key": "LC-9", "comment": {"created": "2026-10-01T00:00Z", "body": "Shipped."}}]}, "production": {"ok": True, "asked": {}}}})
    ck(shipped["moot"]["clean"] == ["LC-9"], "render: a ticket with no open decision is listed under clean")
    ck(handle({"cmd": "moot_refs", "jira": pj})["needed"] is True and "sql" in handle({"cmd": "sql_production", "tickets": ["WORK-1755"], "refs": mr}), "cmds moot_refs and sql_production(refs)")
    rows = [{"type": "user", "message": {"role": "user", "content": "go"}}, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "> **NEEDS YOU:** LC-1755 — ruling needed on the heading."}]}}]
    g = handle({"cmd": "gate", "transcript_rows": rows, "cards": [{"tickets": ["LC-1755"], "at": None, "moot": {"verdict": "BLOCK", "tickets": {"LC-1755": "open decision on LC-1755 may be moot: x"}}}]})
    ck("block" in g and "may be moot" in g["block"], "cmd gate: the NEEDS YOU guard runs after the status gate")
    t2rows = [{"type": "user", "message": {"role": "user", "content": "go"}}, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "> **NEEDS YOU:** LC-1934 · PR #3214 needs your bbm-approver approval."}]}}]
    ck(handle({"cmd": "t2_prs", "transcript_rows": t2rows}) == {"prs": [3214]}, "cmd t2_prs")
    ck("T2 order" in handle({"cmd": "t2_order", "transcript_rows": t2rows, "t2_evidence": {}}).get("block", ""), "cmd t2_order: no evidence is held")

    ck(handle({"cmd": "trigger", "tool_name": "mcp__a__issue_read", "tool_input": {"method": "get", "owner": "brand-bridge-media", "repo": "bbm-work", "issue_number": 1}})["kind"] == "ticket-status", "cmd trigger")
    ck("sql" in handle({"cmd": "sql_knowledge", "terms": ["abc"], "tickets": []}), "cmd sql_knowledge")
    ck("asked" in handle({"cmd": "sql_production", "terms": ["abc"], "kind": "diagnosis"}), "cmd sql_production")
    ck(handle({"cmd": "parse_knowledge", "error": "x"})["evidence"]["ok"] is False, "cmd parse_knowledge")
    ck(handle({"cmd": "parse_knowledge", "rows": [{"j": {"memories": [], "articles": [{"slug": "s", "wins": [{"p": 1, "w": "a-b-c here #1234"}]}]}}]})["evidence"]["articles"][0]["ctx"] == ["a-b-c here #1234"], "cmd parse_knowledge merges the windows")
    ck(handle({"cmd": "parse_production", "error": "x"})["evidence"]["ok"] is False, "cmd parse_production")
    ck(handle({"cmd": "parse_issues", "tickets": ["WORK-1"], "items": [{"key": "WORK-1", "error": "x"}]})["evidence"]["tickets"][0]["error"] == "x", "cmd parse_issues")
    ck(handle({"cmd": "parse_prs", "error": "x"})["evidence"]["ok"] is False, "cmd parse_prs")
    ck(handle({"cmd": "discover", "tickets": ["LC-2", "bad"], "knowledge": {}, "production": {}}) == {"tickets": ["LC-2"], "prs": []}, "cmd discover")
    ck("card" in handle({"cmd": "render", "topic": "t", "today": "d", "evidence": {}}), "cmd render")
    ck(handle({"cmd": "discover", "tickets": [], "knowledge": {}, "production": {}, "jira": {"tickets": [{"key": "LC-1", "comment": {"body": "see PR #1867"}}]}})["prs"] == [1867], "cmd discover reads PR numbers from ticket comments")
    ev2 = {"knowledge": {"ok": True, "memories": [{"id": "m1", "is_active": True, "superseded_by": None, "created": "2026-09-03", "content": "x" * 300 + " mutation-check was removed from the required list"}]}}
    ck("mutation-check was removed" in handle({"cmd": "render", "topic": "t", "today": "d", "evidence": ev2, "terms": ["mutation-check"]})["card"], "cmd render passes the topic terms to the excerpt")
    ck("mutation-check was removed" not in handle({"cmd": "render", "topic": "t", "today": "d", "evidence": ev2})["card"], "without terms the clip stays at the front")
    ck(handle({"cmd": "nope"}) == {"error": "unknown cmd 'nope'"}, "unknown cmd")
    # Surviving mutants of the first sweep, each turned into a case:
    good_row = {"j": {"articles": [{"slug": "a"}], "runs": [{"id": "r"}], "migrations": [{"version": "v"}], "crons": [], "alerts": []}}
    ck(parse_production({"error": "e", "rows": [good_row], "asked": {}})["ok"] is False and parse_knowledge({"error": "e", "rows": [{"j": {"memories": [], "articles": []}}]})["ok"] is False, "an error wins over rows: a failed read is never half-trusted")
    pp2 = parse_production({"rows": [good_row], "asked": {"slugs": ["a"]}, "terms": []})
    ck(pp2["articles"] == [{"slug": "a"}] and pp2["runs"] == [{"id": "r"}] and pp2["migrations"] == [{"version": "v"}] and pp2["asked"] == {"slugs": ["a"]}, "production rows pass through unchanged")
    ck(handle({"cmd": "sql_production", "terms": ["some-slug"], "kind": "article-status"})["asked"]["slugs"] == ["some-slug"], "cmd sql_production passes the kind through")
    ck(handle({"cmd": "normalize", "tickets": ["LC-1"]})["kind"] == "ticket-status" and handle({"cmd": "branch_ticket", "branch": "work7-x"}) == {"tickets": ["WORK-7"]}, "cmd normalize and branch_ticket")
    ck(parse_prs({"asked": [1], "items": [{"number": 1, "text": json.dumps({"state": "open"})}]}) == {"ok": True, "asked": [1], "prs": [{"number": 1, "state": "open", "merged": False, "merged_at": None, "updated_at": None, "base": None, "sha": None, "head_sha": None, "title": None, "keys": []}]}, "parse_prs: the full shape of a PR record")
    me = os.path.abspath(__file__)
    import subprocess
    run1 = subprocess.run([sys.executable, "-I", me], input=json.dumps({"cmd": "branch_ticket", "branch": "work42-x"}), capture_output=True, text=True, timeout=30)
    ck(run1.returncode == 0 and json.loads(run1.stdout) == {"tickets": ["WORK-42"]}, "main: one JSON object in, one JSON object out")
    run2 = subprocess.run([sys.executable, "-I", me], input="", capture_output=True, text=True, timeout=30)
    ck(json.loads(run2.stdout) == {"error": "unknown cmd None"}, "main: empty stdin is an unknown command, not a crash")
    run3 = subprocess.run([sys.executable, "-I", me], input="{not json", capture_output=True, text=True, timeout=30)
    ck(run3.returncode == 0 and "error" in json.loads(run3.stdout), "main: garbage on stdin is reported as an error and exits 0 (a lookup never stops a session)")
    run4 = subprocess.run([sys.executable, "-I", me], input="[1,2]", capture_output=True, text=True, timeout=30)
    ck(json.loads(run4.stdout) == {"error": "unknown cmd None"}, "main: a JSON array is not a request")
    run5 = subprocess.run([sys.executable, "-I", me, "--other"], input="{}", capture_output=True, text=True, timeout=30)
    ck(run5.returncode == 2 and run5.stdout == "", "main: an unknown argument is refused, never answered as a request")
    ck(normalize({"tickets": ["lc-1345", "bad key"], "terms": ["Catalog-Ingest", "x'y"]}) == {"kind": "diagnosis", "topic": "LC-1345 catalog-ingest", "tickets": ["LC-1345"], "terms": ["catalog-ingest"], "prs": []}, "normalize: validated, kind defaults to diagnosis when terms are present")
    ck(normalize({"tickets": ["LC-1"]})["kind"] == "ticket-status" and normalize({"terms": ["some-slug"], "kind": "article-status"})["kind"] == "article-status", "normalize: ticket-only defaults to ticket-status; an explicit kind is kept")
    ck(normalize({"terms": ["some-slug"], "kind": "drop table"})["kind"] == "diagnosis", "normalize: an unknown kind is ignored")
    ck(normalize({"prs": [694, "#770", "x", "1; drop", 694]}) == {"kind": "diagnosis", "topic": "#694 #770", "tickets": [], "terms": [], "prs": [694, 770]}, "normalize (LCH-554): a PR-only request keeps validated, deduplicated numbers and names them in the topic")
    rows = [{"type": "user", "message": {"role": "user", "content": "q"}}, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "#2065, #2066 merged."}]}}]
    blocked = wws_gate.evaluate({"transcript_rows": rows, "cards": []}) or ""
    req = json.loads(blocked.split("lookup with ")[1].split(" (add")[0])
    got = normalize(req)
    ck(got["topic"] and got["prs"] == [2065, 2066] and wws_gate.evaluate({"transcript_rows": rows, "cards": [{"topic": got["topic"], "tickets": got["tickets"], "terms": got["terms"], "prs": got["prs"]}]}) is None, "LCH-554 round trip: the request the gate block asks for passes normalize, and the card it yields covers the reply")
    ck(normalize({"prs": "694"})["prs"] == [] and normalize({"prs": [1, 2, 3, 4, 5, 6, 7]})["prs"] == [1, 2, 3, 4, 5], "normalize: prs must be a list, capped at 5")
    ck(branch_ticket("work3089-lookup") == {"tickets": ["WORK-3089"]} and branch_ticket("claude/health528-mods") == {"tickets": ["HEALTH-528"]}, "branch_ticket: the ticket a branch names")
    ck(branch_ticket("main") == {"tickets": []} and branch_ticket("feature/clean-stuff") == {"tickets": []} and branch_ticket(None) == {"tickets": []} and branch_ticket("work-1893") == branch_ticket("lc1893-x") == {"tickets": []}, "branch_ticket: no ticket, no card")
    gate_rows = [{"type": "user", "message": {"role": "user", "content": "q"}}, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "LC-9 is Done."}]}}]
    ck("LC-9" in handle({"cmd": "gate", "transcript_rows": gate_rows, "cards": []})["block"] and handle({"cmd": "gate", "transcript_rows": gate_rows, "cards": [{"tickets": ["LC-9"]}]}) == {}, "cmd gate: blocks an uncovered claim, passes a covered one")
    for x in fails:
        print("FAIL:", x)
    print(f"where-we-stand selftest: {total[0] - len(fails)}/{total[0]} checks passed")
    return 1 if fails else 0


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    if sys.argv[1:]:   # WORK-3222: the hook is called with no arguments; without this a broken --selftest switch exits 0 having tested nothing
        return 2
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        out = handle(payload if isinstance(payload, dict) else {})
    except Exception as exc:  # noqa: BLE001 -- a lookup failing must never stop a session
        out = {"error": f"{type(exc).__name__}"}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())

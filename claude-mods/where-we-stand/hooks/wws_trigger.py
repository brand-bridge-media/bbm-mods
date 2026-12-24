#!/usr/bin/env python3
"""wws_trigger — decides WHEN the where-we-stand card is worth injecting (LC-1893).

ONE JOB: given one tool call, say whether it is a "diagnosing a recurring problem" or
"about to state a ticket's / article's status" moment, and name the topic. Nothing else:
no network, no SQL run, no state. The session-level limits (once per topic, three per
session) live in register.ts, which owns the store.

Why it is narrow. A card on every tool call would be read as noise within a day and then
ignored, which is the failure CLAUDE.md section 1 already describes (knowledge existed,
nothing delivered it). So a call triggers only on a RECOGNISED shape:

  ticket-status    a read of one GitHub issue in bbm-work or bbm-health-issues (issue_read, or `gh api` in Bash) -- the
                   moment a session is about to say what state a ticket is in (the LC-1345 shape). Jira is retired.
  new field        a search of information_schema.columns by LIKE, or of the constraint catalog: the lookup that comes just
                   before proposing a column that may already exist (bbm-work#437). Carded as a diagnosis of that name.
  diagnosis        a SELECT on an alert / cron / http-response surface that names a job or error
                   class in a string literal (the catalog-ingest 546 shape). No literal, no card.
  article-status   a SELECT on refresh_runs / articles that names a slug or an 8-hex run id (the
                   most-comfortable-couches shape).

A query that reads the knowledge tables is the OPPOSITE signal: the session is already
reading prior art, so its terms are returned as `seen` and never carded.

Self-test: python3 wws_trigger.py --selftest
"""
from __future__ import annotations

import re
import sys

TICKET = re.compile(r"^[A-Z][A-Z0-9]{1,9}-\d{1,6}$")
TICKET_ANY = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d{1,6}\b")
ISSUE_READ_TOOL = re.compile(r"(?:^|__)issue_read$")
OWNER = "brand-bridge-media"
REPO_KEY = {"bbm-work": "WORK", "bbm-health-issues": "HEALTH"}  # the key a session, a branch and a memory use for an issue
GH_ISSUE = re.compile(r"\brepos/" + OWNER + r"/(" + "|".join(REPO_KEY) + r")/issues/(\d{1,6})\b")
GH_WRITE = re.compile(r"\s(?:-X|--method|-f|-F|--field|--raw-field|--input)\b")
SQL_TOOL = re.compile(r"(?:^|__)execute_sql$")

DIAGNOSIS_SURFACE = re.compile(
    r"\b(?:pipeline_health_log|cron\.job_run_details|cron\.job|net\._http_response|"
    r"check_knowledge_health|alert_state)\b", re.IGNORECASE)
STATUS_SURFACE = re.compile(r"\b(?:from|join)\s+(?:public\.)?(?:refresh_runs|articles)\b", re.IGNORECASE)
KNOWLEDGE_SURFACE = re.compile(r"\b(?:from|join)\s+(?:public\.)?knowledge_(?:memories|articles)\b", re.IGNORECASE)
COLUMN_SEARCH = re.compile(r"\binformation_schema\.columns\b", re.IGNORECASE)
CONSTRAINT_SEARCH = re.compile(r"\bpg_(?:constraint|get_constraintdef)\b", re.IGNORECASE)
LIKE_LITERAL = re.compile(r"\bi?like\s+'%?([a-z0-9][a-z0-9_.-]{3,59})%?'", re.IGNORECASE)
WRITE_WORD = re.compile(r"\b(?:insert|update|delete|alter|drop|create|truncate|grant|revoke)\b", re.IGNORECASE)
LITERAL = re.compile(r"'([^'\\]{3,80})'")
TERM = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,59}$")
RUN_ID = re.compile(r"^[0-9a-f]{8}$")
MAX_TERMS = 3


def _literals(query: str) -> list[str]:
    """String literals of the query with LIKE wildcards stripped, in order, duplicates dropped."""
    out: list[str] = []
    for raw in LITERAL.findall(query):
        s = raw.strip("%").strip().lower()
        if s and s not in out:
            out.append(s)
    return out


def _terms(query: str, want_run_ids: bool) -> list[str]:
    """Names worth looking up: slug-shaped literals with a `-`, `_` or `.` (a job, a class,
    a slug), or an 8-hex run id when asked. Plain filter words (`critical`, `done`) have none of
    those and never qualify."""
    found: list[str] = []
    for s in _literals(query):
        if not TERM.match(s):
            continue
        named = any(c in s for c in "-_.")
        if (named and not re.match(r"^\d", s)) or (want_run_ids and RUN_ID.match(s)):
            found.append(s)
    return found[:MAX_TERMS]


def _issue_key(tool_name: str, tool_input: dict) -> str:
    """`WORK-12` when this call reads exactly one issue of ours, else ''. A command that writes, or that reads several
    issues (a census), is not a status read."""
    if ISSUE_READ_TOOL.search(tool_name):
        repo, n = str(tool_input.get("repo") or ""), str(tool_input.get("issue_number") or "")
        if tool_input.get("owner") == OWNER and repo in REPO_KEY and re.fullmatch(r"\d{1,6}", n):
            return f"{REPO_KEY[repo]}-{n}"
        return ""
    if tool_name == "Bash":
        command = str(tool_input.get("command") or "")
        found = set(GH_ISSUE.findall(command))
        if "gh api" in command and len(found) == 1 and not GH_WRITE.search(command):
            repo, n = found.pop()
            return f"{REPO_KEY[repo]}-{n}"
    return ""


def classify(tool_name: str, tool_input: dict) -> dict:
    """{} when this call is not a trigger, else {kind, topic, tickets, terms} (+ `seen` for a
    knowledge read, which is never a trigger)."""
    tool_name = str(tool_name or "")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    key = _issue_key(tool_name, tool_input)
    if key:
        return {"kind": "ticket-status", "topic": key, "tickets": [key], "terms": []}
    if not SQL_TOOL.search(tool_name):
        return {}
    query = str(tool_input.get("query") or "")
    if KNOWLEDGE_SURFACE.search(query):
        return {"seen": _terms(query, False) + sorted(set(TICKET_ANY.findall(query)))}
    if WRITE_WORD.search(query):
        return {}
    if COLUMN_SEARCH.search(query) or CONSTRAINT_SEARCH.search(query):
        terms = ([t.lower() for t in LIKE_LITERAL.findall(query)][:MAX_TERMS] if COLUMN_SEARCH.search(query) else _terms(query, False))
        return {"kind": "diagnosis", "topic": " ".join(terms), "tickets": [], "terms": terms} if terms else {}
    if DIAGNOSIS_SURFACE.search(query):
        terms = _terms(query, False)
        if terms:
            return {"kind": "diagnosis", "topic": " ".join(terms), "tickets": [], "terms": terms}
        return {}
    if STATUS_SURFACE.search(query):
        terms = _terms(query, True)
        if terms:
            return {"kind": "article-status", "topic": " ".join(terms), "tickets": [], "terms": terms}
    return {}


def _selftest() -> int:
    fails: list[str] = []
    total = [0]

    def ck(cond: bool, msg: str) -> None:
        total[0] += 1
        if not cond:
            fails.append(msg)

    rd = {"method": "get", "owner": OWNER, "repo": "bbm-work", "issue_number": 1345}
    t = classify("mcp__GitHub_Custom__issue_read", rd)
    ck(t == {"kind": "ticket-status", "topic": "WORK-1345", "tickets": ["WORK-1345"], "terms": []}, "an issue read triggers ticket-status with its key")
    ck(classify("mcp__x__issue_read", {**rd, "repo": "bbm-health-issues", "issue_number": "9"}).get("tickets") == ["HEALTH-9"], "the health repo has its own key")
    ck(classify("mcp__x__issue_read", {**rd, "repo": "bbm-content"}) == {} and classify("mcp__x__issue_read", {**rd, "owner": "x"}) == {}, "an issue of another repo or owner: no trigger")
    ck(classify("mcp__x__issue_read", {**rd, "issue_number": "1; drop"}) == {} and classify("mcp__x__issue_read", {**rd, "issue_number": None}) == {}, "a number with trailing junk, or none, never triggers")
    ck(classify("mcp__x__issue_write", rd) == {} and classify("mcp__x__list_issues", rd) == {}, "a write or a census is not a status read")
    gh = "gh api repos/brand-bridge-media/bbm-work/issues/3086"
    ck(classify("Bash", {"command": gh + " --jq .body; " + gh + "/comments"}).get("tickets") == ["WORK-3086"], "one issue read with gh, twice, is one status read")
    ck(classify("Bash", {"command": gh + "; gh api repos/brand-bridge-media/bbm-work/issues/9"}) == {}, "two issues in one command are a census")
    ck(all(classify("Bash", {"command": gh + "/comments" + w}) == {} for w in (" -f body=x", " -X POST", " --method PATCH", " -F a=b", " --input x", " --field a=b", " --raw-field a=b")), "a gh write is not a read")
    ck(classify("Bash", {"command": "echo repos/brand-bridge-media/bbm-work/issues/3"}) == {}, "a path with no gh api call reads nothing")
    ck(classify("mcp__x__getJiraIssue", {"issueIdOrKey": "LC-1"}) == {}, "Jira is retired: no trigger")
    col = "select column_name from information_schema.columns where table_schema = 'public' and column_name ilike '%Ceased%'"
    ck(classify("mcp__S__execute_sql", {"query": col}) == {"kind": "diagnosis", "topic": "ceased", "tickets": [], "terms": ["ceased"]}, "a search for a column by name asks what is known about it")
    ck(classify("mcp__S__execute_sql", {"query": "select * from information_schema.columns where table_name = 'brand-x_y'"}) == {}, "listing one table's columns is not a proposal")
    ck(classify("mcp__S__execute_sql", {"query": "select pg_get_constraintdef(oid) from pg_constraint where conname = 'brands_status_check'"}).get("terms") == ["brands_status_check"], "a constraint read names the field")
    ck(classify("mcp__S__execute_sql", {"query": "select * from pg_constraint where conname = 'deadbeef'"}) == {}, "a run id is not a field name")
    ck(classify("mcp__S__execute_sql", {"query": "select * from pg_constraint"}) == {}, "with no name there is no topic")
    ck(classify("Bash", {"command": "ls"}) == {}, "a non-SQL, non-Jira tool never triggers")

    q = "select * from pipeline_health_log where alert_type = 'cron_http_failure' and details ilike '%catalog-ingest%'"
    d = classify("mcp__Supabase__execute_sql", {"query": q})
    ck(d.get("kind") == "diagnosis" and d["terms"] == ["cron_http_failure", "catalog-ingest"], "diagnosis names the job and the class")
    ck(d.get("topic") == "cron_http_failure catalog-ingest", "topic joins the terms")
    ck(classify("mcp__Supabase__execute_sql", {"query": "select * from pipeline_health_log where severity = 'critical'"}) == {},
       "a filter word alone is noise: no card")
    ck(classify("mcp__Supabase__execute_sql", {"query": "select count(*) from cron.job"}) == {}, "no literal, no card")
    ck(classify("mcp__Supabase__execute_sql", {"query": "update pipeline_health_log set x = 'a-b-c'"}) == {},
       "a write never triggers")
    ck(classify("mcp__Supabase__execute_sql", {"query": "select 'a-b-c' as x"}) == {}, "a surface is required")
    ck(classify("mcp__Supabase__execute_sql", {"query": "select * from cron.job_run_details where start_time > '2026-10-01'"}) == {},
       "a date literal is not a term")

    a = classify("mcp__Supabase__execute_sql", {"query": "select status from refresh_runs where article_slug = 'most-comfortable-couches'"})
    ck(a.get("kind") == "article-status" and a["terms"] == ["most-comfortable-couches"], "article-status names the slug")
    r = classify("mcp__Supabase__execute_sql", {"query": "select * from refresh_runs where id::text like '896655cd%'"})
    ck(r.get("terms") == ["896655cd"], "an 8-hex run id counts on a status surface")
    ck(classify("mcp__Supabase__execute_sql", {"query": "select * from pipeline_health_log where x = '896655cd'"}) == {},
       "a run id on a diagnosis surface is not a term")
    ck(classify("mcp__Supabase__execute_sql", {"query": "select * from refresh_runs where status = 'done'"}) == {},
       "status words are noise")

    k = classify("mcp__Supabase__execute_sql", {"query": "select * from knowledge_memories where 'catalog-ingest' = any(topics) -- LC-1345"})
    ck(k == {"seen": ["catalog-ingest", "LC-1345"]}, "a knowledge read is `seen`, never a trigger")
    ck("kind" not in k, "seen carries no kind")
    ck(len(classify("mcp__Supabase__execute_sql", {"query": "select 1 from pipeline_health_log where a='aa-1' or b='bb-2' or c='cc-3' or d='dd-4'"})["terms"]) == MAX_TERMS,
       "terms are capped")
    ck(classify("mcp__Supabase__execute_sql", {"query": ""}) == {}, "empty query")
    ck(classify("mcp__Supabase__execute_sql", {}) == {}, "no input")
    ck(classify("mcp__Supabase__execute_sql", "x") == {}, "non-dict input")
    ck(classify("", {}) == {}, "empty tool name")
    ck(classify("Bash", {"query": "select * from pipeline_health_log where a = 'aa-1'"}) == {}, "only an execute_sql tool is read as SQL")
    ck(_literals("x '%%%' y 'abc' z 'abc' w '%abc%'") == ["abc"], "literals: wildcards-only and duplicate literals are dropped")
    ck(classify("mcp__x__execute_sql", {"query": "select * from pipeline_health_log where a = 'two words-here'"}) == {}, "a literal that is not slug-shaped is not a term")
    ck(classify("mcp__x__execute_sql", {"query": "select * from knowledge_memories where x = '896655cd' and y = 'job-name'"}) == {"seen": ["job-name"]}, "seen never takes a bare run id")
    ck(_terms("a 'job-1' b '1234-5678'", False) == ["job-1"], "a literal starting with a digit is not a named term")
    ck(_terms("a '896655cd'", True) == ["896655cd"] and _terms("a '896655cd'", False) == [], "run ids only when asked")
    for f in fails:
        print("FAIL:", f)
    print(f"wws_trigger selftest: {total[0] - len(fails)}/{total[0]} checks passed")
    return 1 if fails else 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(__doc__)

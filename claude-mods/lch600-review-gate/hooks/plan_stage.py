#!/usr/bin/env python3
"""Plan-stage half of the LCH-600 review (LCH-744): no build of a CI, deploy or guardrail change without a permit.

WHAT IT DOES. On a session's edit (Write, Edit, MultiEdit, NotebookEdit) of a file that the PR-stage gate would
review (paths.json `gate`, minus the pure-addition and generated-file rules), it holds the edit until the LCH-600
speed desk has approved the session's PLAN. The permit is in this session's own recorded calls:
  * board: a read of `v_track_request_messages` whose newest `ci-speed` response carries verdict `accepted` or
    `ship_after_fixes` (the desk's `respond` payload); `not_yet` / `needs_info` mean revise and follow up;
  * `Skipping LCH-600 review: <reason>` commented on the story's GitHub issue (urgent fixes; the reason is on
    record). LC-2141 (bbm-work#2909) moved it from a Jira comment to a GitHub issue comment, Jira being read-only
    since 2026-12-13: the GitHub connector's add_issue_comment, or `gh api repos/O/R/issues/N/comments -f body=...`.
Until then each gated edit is denied with the next step: post the plan, or wait for the answer and read it.

WHY. Operator decision (2026-11-19, LCH-744): "no one starts building without the building permit". The PR-stage gate
(LC-2207) reviews code that already exists, so a design that slows every PR or weakens a gate was found after it was
built. The desk answers plan requests first (target 15 minutes); a plan it approved turns the PR-stage review into
a short "does the diff match the plan" check, so the total review time does not grow.

SCOPE TEST. The same file list as the PR gate, so the two can never disagree about what is speed-sensitive. Files
the PR gate passes as pure additions (a new dispatch-only test workflow, a new risk_tiers row, a selftest block)
and generated files are never asked about here: they are registrations, not designs. Exempt: a branch named
`lch<N>-...` (LC-2484's own work and incidents), the same exemption the PR gate uses. Before an edit is held, main's
current copy of the list is fetched and decides (rules_source.py, bbm-work#2874).

MODE. paths.json `plan.mode`: `enforce` (shipped, operator decision 2026-11-19: no shadow week) denies the edit;
`shadow` is the kill switch short of disabling the mod: one `SHADOW would-ask-plan` note per session, until
`plan.shadow_until` (the selftest fails after that date while still in shadow).

FAIL OPEN. Unreadable input, a file outside any git checkout, a bad paths.json or any exception allows the edit.
Self-test: python3 plan_stage.py --selftest
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("lch600_review_gate", os.path.join(HERE, "lch600-review-gate.py"))
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)  # type: ignore[union-attr]
sys.path.insert(0, HERE)
import transcript_reader  # noqa: E402

TAG = gate.TAG
EDIT_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
RUBRIC = "scripts/ci/lch600_review_desk.md (Plan review rubric)"
ASK_SQL = re.compile(r"ask_track\s*\(\s*'ci-speed'", re.I)
SQL_TOOL = re.compile(r"^mcp__Supabase\w*__execute_sql$")
SEND_TOOL = re.compile(r"^mcp__claude-code-remote__send_message$")
# LC-2141: the urgent skip is a GitHub issue comment (Jira is read-only). Two routes write one: the connector, and
# `gh api` from Bash (the route most project threads have). Only the two tracker repos count (desk review #973 item 2).
COMMENT_TOOL = re.compile(r"^mcp__(github|GitHub\w*)__add_issue_comment$", re.I)
SKIP_REPOS = ("brand-bridge-media/bbm-work", "brand-bridge-media/bbm-health-issues")
# A Bash skip is ONE plain `gh api` command (an optional leading `cd <dir> &&` allowed) that POSTs a new comment:
# .../issues/<n>/comments, never an edit (.../comments/<id>) or a read (-X GET). Anything chained, piped, commented
# or substituted is refused, because for Bash the "result" is the session's own stdout and `echo '{"id":1}'` after
# a `#` or `||` could forge it (desk review #973 item 1).
GH_CMD = re.compile(r"^\s*(?:cd\s+[^\s;&|#`$()]+\s*&&\s*)?gh\s+api\s")
GH_COMMENT = re.compile(r"\brepos/([\w.-]+/[\w.-]+)/issues/(\d+)/comments(?![/\w])")
GH_GET = re.compile(r"(-X|--method)[\s=]*['\"]?GET\b", re.I)
GH_UNSAFE = re.compile(r"[;|#`\n]|&&|\$\(")
# The body field on the same line: -f/-F/--field/--raw-field body=..., quoted around the pair or after the `=`.
# A multi-line (heredoc) body or --input - is not read, so it never grants (desk review #973 item 4).
GH_BODY = re.compile(r"""(?:^|\s)(?:-f|-F|--field|--raw-field)\s+['"]?body=['"]?(.*)""")
# Same 10-character reason rule as the PR body's `LCH-600-Review: skipped <reason>` (review finding 4).
SKIP = re.compile(r"^\s*Skipping LCH-600 review:\s*\S.{9,}", re.I)
STEP_TIMEOUT = 5


def plan_rules(rules: dict) -> dict:
    p = rules.get("plan")
    if not isinstance(p, dict) or p.get("mode") not in ("shadow", "enforce"):
        raise ValueError("paths.json: plan.mode must be shadow or enforce")
    if not gate._when(str(p.get("shadow_until")) + "T00:00:00+00:00"):
        raise ValueError("paths.json: plan.shadow_until must be YYYY-MM-DD")
    return p


def plan_shadow_ok(p: dict, today: str | None = None) -> bool:
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return p["mode"] != "shadow" or today <= str(p["shadow_until"])


def asks_plan(rel: str, r: dict) -> bool:
    """True when a change to `rel` is a design the desk should see: gated, and not a registration-only path."""
    if not gate._gated(rel, r):
        return False
    # dispatch_leaf (LC-2209) is a content check on any workflow file, judged at PR time; it is not a
    # registration-only path, so a workflow edit still needs the desk's plan approval before it is built.
    return not any((cfg := gate._rule_for(rel, r[k])) and cfg.get("rule") != "dispatch_leaf" for k in gate.RULE_KEYS)


def _failed(text: str) -> bool:
    return bool(re.search(r'"?(error|isError)"?\s*[:=]\s*(true|")', text or "", re.I))


VERDICT = re.compile(r'\\?"verdict\\?"\s*:\s*\\?"(accepted|ship_after_fixes|not_yet|needs_info)\\?"')
MESSAGES = re.compile(r"track_request_messages", re.I)
# bbm-work#2874: the desk's one-line answer when main gates none of the plan's files. It is about those files only, so it
# never opens the others: with main's list the named files pass without a permit anyway.
NO_REVIEW = re.compile(r'\\*"body\\*"\s*:\s*\\*"' + gate.NO_REVIEW, re.I)


def permit(rows: list[dict]) -> str:
    """'granted' (approved or skipped), 'posted' (plan sent, answer not yet read as approved) or 'none'."""
    state = "none"
    for name, inp, text in transcript_reader.tool_calls_with_results(rows):
        inp = inp if isinstance(inp, dict) else {}
        q = str(inp.get("query") or "")
        if SQL_TOOL.match(name) and ASK_SQL.search(q) and not _failed(text):
            state = "posted" if state == "none" else state
        # Any desk address counts (LC-2265 desk item 4a): the desk's session is the board's to know, not a constant
        # here, and a ring only marks the plan posted, never approved.
        elif SEND_TOOL.match(name) and "PLAN:" in str(inp.get("message") or ""):
            state = "posted" if state == "none" else state
        elif SQL_TOOL.match(name) and MESSAGES.search(q) and "ci-speed" in text:
            # The newest read decides: a later not_yet after an earlier accept takes the permit back.
            verdicts = VERDICT.findall(text)
            if len(verdicts) > len(NO_REVIEW.findall(text)):
                state = "granted" if set(verdicts) <= set(gate.APPROVED) else "posted"
    # Urgent skip: this session's own GitHub issue comment that STARTS with the skip marker, counted only when
    # GitHub returned the new comment's id (the write landed).
    for name, inp, text in transcript_reader.tool_calls_with_results(rows):
        inp = inp if isinstance(inp, dict) else {}
        where = _skip_body(name, inp)
        if where and _comment_landed(text, where, name == "Bash"):
            return "granted"
    return state


def _skip_body(name: str, inp: dict) -> tuple[str, str] | None:
    """(owner/repo, issue number) when the call writes a new comment on a tracker issue whose body starts with the
    skip marker and a 10-character reason; None otherwise."""
    if COMMENT_TOOL.match(name):
        repo = f"{inp.get('owner') or ''}/{inp.get('repo') or ''}".lower()
        if repo in SKIP_REPOS and SKIP.match(str(inp.get("body") or "")):
            return repo, str(inp.get("issue_number") or "")
        return None
    if name == "Bash":
        cmd = str(inp.get("command") or "")
        # The cd prefix is allowed by GH_CMD; strip it before looking for chaining in the rest.
        rest = re.sub(r"^\s*cd\s+\S+\s*&&", "", cmd, count=1)
        m = GH_COMMENT.search(cmd)
        if not GH_CMD.match(cmd) or not m or GH_GET.search(cmd) or GH_UNSAFE.search(rest):
            return None
        b = GH_BODY.search(cmd)
        if m.group(1).lower() in SKIP_REPOS and b and SKIP.match(b.group(1)):
            return m.group(1).lower(), m.group(2)
    return None


def _comment_landed(text, where: tuple[str, str], bash: bool) -> bool:
    """GitHub answered with the new comment: a JSON object with an id. For Bash, whose "result" is the session's own
    stdout, also an html_url pointing at github.com/<owner>/<repo>/issues/<n>#issuecomment-<the same id>. The
    connector's answer comes from the connector itself and may be its minimal {id, url} form, so the id suffices.
    What a determined forger can still do: run a real `gh api` POST of the marker comment (that IS a skip on record,
    which is the point), or put a fake `gh` earlier on PATH. The second is outside what a hook can see; the comment
    stays on the issue either way, and the PR-stage gate still needs its own `LCH-600-Review:` line."""
    obj = gate._json(text)
    if not isinstance(obj, dict) or not obj.get("id"):
        return False
    if not bash:
        return True
    repo, num = where
    url = str(obj.get("html_url") or "").lower()
    return url == f"https://github.com/{repo}/issues/{num}#issuecomment-{obj['id']}"


def _run(argv: list) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=STEP_TIMEOUT)
        return r.returncode, r.stdout
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def locate(path: str, run=_run) -> tuple[str, str, str, str] | None:
    """(owner, repo, repo-relative path, branch) of a file, or None outside a GitHub checkout. The file may not exist yet."""
    if not path:
        return None
    d = os.path.dirname(os.path.abspath(path))
    while d and not os.path.isdir(d):
        d = os.path.dirname(d)
    rc, top = run(["git", "-C", d or "/", "rev-parse", "--show-toplevel"])
    top = top.strip()
    if rc != 0 or not top:
        return None
    rc, url = run(["git", "-C", top, "remote", "get-url", "origin"])
    m = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?/?$", url.strip()) if rc == 0 else None
    if not m:
        return None
    _, branch = run(["git", "-C", top, "rev-parse", "--abbrev-ref", "HEAD"])
    rel = os.path.relpath(os.path.abspath(path), top)
    return m.group(1), m.group(2), rel, branch.strip()


READ_ANSWER = ("execute_sql `select request_id, kind, payload->>'verdict' as verdict, track, body from "
               "public.v_track_request_messages where request_id = <id> and kind = 'response' order by seq desc limit 1;`")


def ask_text(rel: str, state: str = "none") -> str:
    head = (f"BUILDING PERMIT (LCH-744): {rel} changes how code is tested, merged or deployed. No session builds such a "
            "change before LC-2484 (Deploy and CI speed) approves its plan (operator decision 2026-11-19).\n")
    if state == "posted":
        return head + (
            "Your plan is posted; the permit is the desk's answer. Do work that does not touch these files meanwhile "
            f"(the desk's target is 15 minutes). When the desk rings back, read its answer: {READ_ANSWER} "
            "`accepted` or `ship_after_fixes`: build, applying its points. `not_yet` or `needs_info`: revise the plan, "
            "`select public.follow_up(<id>, '<your session id>', 'PLAN v2: <what changed>');`, ring the desk again "
            "and wait. No answer after 60 minutes: give the operator a NEEDS YOU line naming the request id.\n"
            "Urgent fix that cannot wait: comment `Skipping LCH-600 review: <reason>` on the story's GitHub issue.")
    return head + (
        "1. Post the plan (about a minute): execute_sql `select public.ask_track('ci-speed', 'speed-review', 'PLAN: "
        "<ticket>: <what you will change and why; the files; seconds added per PR and which check it replaces; "
        "anything it loosens; runner label and worst-case runtime; rollout and back-out>', '<your session id>', "
        "'<ticket>', p_asker_track => '<your project desk>');`, then send_message the `ring` it returns and run `mark_delivered`. No execute_sql? "
        "send_message the ci-speed desk (its session is `reached_at` in public.v_track_desk_health) a message "
        "starting `PLAN:` with the same content.\n"
        f"2. Check your plan against the rubric in {RUBRIC} while you wait; do work that does not touch these files.\n"
        f"3. When the desk rings back, read its answer: {READ_ANSWER} The permit is `accepted` or `ship_after_fixes`.\n"
        "Urgent fix that cannot wait: comment `Skipping LCH-600 review: <reason>` on the story's GitHub issue. A branch named "
        "lch<N>-... is exempt.")


def decide(payload: dict, rules: dict, run=_run) -> dict | None:
    """The hook answer for one edit, or None to allow silently."""
    inp = payload.get("tool_input") or {}
    where = locate(str(inp.get("file_path") or inp.get("notebook_path") or ""), run)
    if not where:
        return None
    owner, repo, rel, branch = where
    if gate.EXEMPT_BRANCH.match(branch) or not asks_plan(rel, gate.repo_rules(rules, owner, repo)):
        return None
    state = permit(transcript_reader.rows_for(payload))
    if state == "granted":
        return None
    p = plan_rules(rules)
    if p["mode"] == "enforce":
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": f"{TAG} {ask_text(rel, state)}\nThe edit was not made."}}
    if payload.get("told"):
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext":
            f"{TAG} SHADOW would-ask-plan (shadow mode: the edit goes through): {ask_text(rel, state)}"}}


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if str(payload.get("tool_name") or "") not in EDIT_TOOLS:
            return 0
        import rules_source  # here, not at the top: rules_source loads this file for its desk command
        inp = payload.get("tool_input") or {}
        near = os.path.dirname(os.path.abspath(str(inp.get("file_path") or inp.get("notebook_path") or "")))
        out = rules_source.decide(gate, gate.load_rules(), lambda rules: decide(payload, rules), near)
        if out:
            print(json.dumps(out))
        return 0
    except Exception as exc:  # fail open: a broken check must never stop an edit
        print(f"{TAG} plan check did not run: {exc}", file=sys.stderr)
        return 1


# ---- selftest -------------------------------------------------------------------------------------------------------

def _row_calls(*calls):
    rows = []
    for i, (name, inp, text) in enumerate(calls):
        rows.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"p{i}", "name": name, "input": inp}]}})
        rows.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"p{i}", "content": text}]}})
    return rows


def _fake_git(top="/w/bbm-infrastructure", url="https://github.com/brand-bridge-media/bbm-infrastructure.git",
              branch="claude/project-thread-x", rc=0):
    def run(argv):
        if argv[-1] == "--show-toplevel":
            return rc, top + "\n"
        if argv[-1] == "origin":
            return 0, url + "\n"
        return 0, branch + "\n"
    return run


def _selftest() -> int:
    results: list[tuple[str, bool]] = []

    def check(label, got, want):
        results.append((label, got == want))
        if got != want:
            print(f"FAIL {label}: got {got!r}, want {want!r}")

    rules = gate.load_rules()
    p = plan_rules(rules)
    infra = gate.repo_rules(rules, "brand-bridge-media", "bbm-infrastructure")
    check("rules: plan check ships enforcing (operator decision 2026-11-19: no shadow week)", p["mode"], "enforce")
    check("rules: plan mode is in date", plan_shadow_ok(p), True)
    check("shadow: day after the end fails", plan_shadow_ok(dict(p, mode="shadow"), "2026-11-27"), False)
    check("shadow: last day passes", plan_shadow_ok(dict(p, mode="shadow"), "2026-11-26"), True)
    check("enforce: no end date needed", plan_shadow_ok(dict(p, mode="enforce"), "2099-01-01"), True)
    for bad in ({}, {"plan": {"mode": "off", "shadow_until": "2026-11-26"}}, {"plan": {"mode": "shadow", "shadow_until": "soon"}}):
        try:
            plan_rules(bad)
            check(f"rules: bad plan block refused {bad}", "accepted", "refused")
        except ValueError:
            check(f"rules: bad plan block refused {bad}", "refused", "refused")

    # Scope test: same list as the PR gate, registrations and generated files excluded.
    check("scope: a workflow edit asks", asks_plan(".github/workflows/deploy-workers.yml", infra), True)
    check("scope: a dispatch_leaf workflow still asks", asks_plan(".github/workflows/app-tool.yml", infra), True)
    check("scope: a not_gated mail script does not ask", asks_plan("scripts/ci/needs_you_mail.py", infra), False)
    check("scope: test-* registration path does not ask", asks_plan(".github/workflows/test-x.yml", infra), False)
    check("scope: a CI script asks", asks_plan("scripts/ci/merge_route.py", infra), True)
    check("scope: servers asks", asks_plan("infra/servers.json", infra), True)
    check("scope: Trunk config asks", asks_plan(".trunk/trunk.yaml", infra), True)
    check("scope: an article tool never asks", asks_plan("webflow/bulk-operations/x/run.py", infra), False)
    check("scope: a doc never asks", asks_plan("docs/notes.md", infra), False)
    check("scope: a new dispatch-only test workflow is a registration", asks_plan(".github/workflows/test-foo.yml", infra), False)
    check("scope: a selftest block is a registration", asks_plan("scripts/run_selftests.sh", infra), False)
    check("scope: a risk_tiers row is a registration", asks_plan("scripts/ci/risk_tiers.json", infra), False)
    derived = next(iter(infra["derived"]), None)
    if derived and "*" not in derived:
        check("scope: a generated file never asks", asks_plan(derived, infra), False)

    # register.ts only starts this check for paths its MAYBE_GATED pre-filter passes: every gate pattern must pass it.
    src = open(os.path.join(HERE, "register.ts"), encoding="utf-8").read()
    m = re.search(r"MAYBE_GATED = /(.+)/\n", src)
    pre = re.compile(m.group(1)) if m else None
    pats = [g for r in list((rules.get("repos") or {}).values()) + [rules["default"]] for g in r["gate"]]
    missed = [g for g in pats if not (pre and pre.search("/w/repo/" + g.replace("*", "x/y.yml")))]
    check("pre-filter in register.ts covers every gate pattern", missed, [])
    check("pre-filter skips ordinary files", bool(pre and pre.search("/w/repo/webflow/bulk-operations/a/run.py")), False)

    # Permit: only this session's own calls count, and only an approving answer is a permit.
    sql = "mcp__Supabase__execute_sql"
    ok_sql = {"project_id": "x", "query": "select public.ask_track('ci-speed', 'speed-review', 'PLAN: LC-1: x', 's', 'LC-1');"}
    read_q = {"project_id": "x", "query": "select request_id, kind, payload->>'verdict' as verdict, track from public.v_track_request_messages where request_id = 5"}

    def answer(verdict, track="ci-speed"):
        # As the Supabase MCP returns it: the rows as a JSON string inside the result text.
        return json.dumps({"result": json.dumps([{"request_id": 5, "kind": "response", "payload": {"verdict": verdict}, "track": track}])})

    posted = (sql, ok_sql, '[{"ask_track": {"id": 5}}]')
    check("posted: ask_track to ci-speed is not yet a permit", permit(_row_calls(posted)), "posted")
    check("granted: desk answered accepted", permit(_row_calls(posted, (sql, read_q, answer("accepted")))), "granted")
    check("granted: ship_after_fixes", permit(_row_calls(posted, (sql, read_q, answer("ship_after_fixes")))), "granted")
    check("not granted: not_yet means revise", permit(_row_calls(posted, (sql, read_q, answer("not_yet")))), "posted")
    check("not granted: needs_info", permit(_row_calls(posted, (sql, read_q, answer("needs_info")))), "posted")
    check("newest read decides: not_yet after accepted takes it back",
          permit(_row_calls(posted, (sql, read_q, answer("accepted")), (sql, read_q, answer("not_yet")))), "posted")
    check("newest read decides: accepted after not_yet grants",
          permit(_row_calls(posted, (sql, read_q, answer("not_yet")), (sql, read_q, answer("accepted")))), "granted")
    # bbm-work#2874: "No review needed" covers the files it names, never every gated file.
    def none_needed(verdict="accepted", body="No review needed: docs/a.md"):
        return json.dumps({"result": json.dumps([{"request_id": 6, "verdict": verdict, "track": "ci-speed", "body": body}])})
    check("not granted: a no-review-needed answer", permit(_row_calls(posted, (sql, read_q, none_needed()))), "posted")
    check("not granted: no-review-needed with nothing posted", permit(_row_calls((sql, read_q, none_needed()))), "none")
    check("not granted: no-review-needed read as plain rows", permit(_row_calls(posted, (sql, read_q,
          json.dumps([{"verdict": "accepted", "track": "ci-speed", "body": "no review needed."}])))), "posted")
    for lead in ("LCH-600-Review: accepted. ", "LCH-600-Review: accepted\n", "**LCH-600-Review: accepted.** ", " \n"):
        check(f"not granted: no-review-needed after {lead!r}", permit(_row_calls(posted, (sql, read_q,
              none_needed(body=lead + "No review needed: docs/a.md")))), "posted")
    check("granted: a verdict line, then a real answer", permit(_row_calls(posted, (sql, read_q,
          none_needed(body="LCH-600-Review: accepted. Build it. No review needed for the docs.")))), "granted")
    check("granted: a real answer that only mentions the words", permit(_row_calls(posted, (sql, read_q,
          none_needed(body="Build it. No review needed for the docs.")))), "granted")
    check("granted: a no-review-needed answer never takes a real permit back",
          permit(_row_calls(posted, (sql, read_q, answer("accepted")), (sql, read_q, none_needed()))), "granted")
    both = json.dumps([{"verdict": "accepted", "track": "ci-speed", "body": "No review needed"}, {"verdict": "accepted", "track": "ci-speed", "body": "Build it"}])
    check("granted: one read holding both kinds of answer", permit(_row_calls(posted, (sql, read_q, both))), "granted")
    check("not granted: another desk's accept", permit(_row_calls(posted, (sql, read_q, answer("accepted", "seo")))), "posted")
    check("not granted: a verdict not read from the board",
          permit(_row_calls(posted, (sql, {"query": "select 1"}, answer("accepted")))), "posted")
    check("posted: errored ask_track is nothing", permit(_row_calls((sql, ok_sql, '{"error": "function does not exist"}'))), "none")
    check("nothing: ask_track to another desk", permit(_row_calls(
        (sql, {"query": "select public.ask_track('seo', 'seo-review', 'x', 's', 'LC-1');"}, "[]"))), "none")
    check("nothing: a read that mentions ask_track", permit(_row_calls(
        (sql, {"query": "select * from track_requests where question like '%ask_track(%'"}, "[]"))), "none")
    check("posted: Muni-style Supabase server name too", permit(_row_calls(("mcp__Supabase_Muni__execute_sql", ok_sql, "[]"))), "posted")
    send = "mcp__claude-code-remote__send_message"
    check("posted: PLAN message sent straight to the desk", permit(_row_calls(
        (send, {"session_id": "session_desk", "message": "PLAN: LC-1: change deploy.yml"}, "delivered"))), "posted")
    check("posted: a PLAN ring to any desk address (desk item 4a)", permit(_row_calls(
        (send, {"session_id": "session_other", "message": "PLAN: x"}, "delivered"))), "posted")
    check("nothing: a desk message with no plan", permit(_row_calls(
        (send, {"session_id": "session_desk", "message": "hello"}, "delivered"))), "none")
    add = "mcp__GitHub_Custom__add_issue_comment"
    skip = "Skipping LCH-600 review: incident hotfix"
    ok = '{"id": 7894715397, "html_url": "https://github.com/brand-bridge-media/bbm-work/issues/1#issuecomment-7894715397"}'
    bw = {"owner": "brand-bridge-media", "repo": "bbm-work", "issue_number": 1}
    check("granted: stated skip through the GitHub connector", permit(_row_calls((add, {**bw, "body": skip}, ok))), "granted")
    check("granted: the github server name and the connector's minimal {id, url} answer", permit(_row_calls(
        ("mcp__github__add_issue_comment", {**bw, "repo": "bbm-health-issues", "body": skip}, '{"id": 3, "url": "x"}'))), "granted")
    check("nothing: a comment in another repo (desk review #973 item 2)", permit(_row_calls(
        (add, {**bw, "owner": "someone", "repo": "scratch", "body": skip}, ok))), "none")
    check("nothing: a review request comment is not a skip", permit(_row_calls(
        (add, {**bw, "body": "[LCH-600 review request] plan: ..."}, ok))), "none")
    check("nothing: a skip quoted mid-text", permit(_row_calls((add, {**bw, "body": "maybe " + skip}, ok))), "none")
    check("nothing: a skip write that did not land", permit(_row_calls((add, {**bw, "body": skip}, '{"error": true}'))), "none")
    check("nothing: a result that is not JSON", permit(_row_calls((add, {**bw, "body": skip}, "Comment added"))), "none")
    check("nothing: a result that is a JSON list", permit(_row_calls((add, {**bw, "body": skip}, '[{"id": 1}]'))), "none")
    check("nothing: a reason under 10 characters (review finding 4)", permit(_row_calls(
        (add, {**bw, "body": "Skipping LCH-600 review: x"}, ok))), "none")
    check("nothing: a skip with no reason", permit(_row_calls((add, {**bw, "body": "Skipping LCH-600 review:"}, ok))), "none")
    check("nothing: another connector call carrying the body", permit(_row_calls(
        ("mcp__GitHub_Custom__issue_write", {**bw, "method": "update", "body": skip}, ok))), "none")
    check("LC-2141: a Jira comment no longer grants", permit(_row_calls(
        ("mcp__Atlassian_MCP__addOrEditJiraIssueComment", {"issueIdOrKey": "LC-1", "commentBody": skip, "body": skip},
         '{"id": "1"}'))), "none")
    gh = "gh api repos/brand-bridge-media/bbm-work/issues/2909/comments "
    real = '{"id": 55, "html_url": "https://github.com/brand-bridge-media/bbm-work/issues/2909#issuecomment-55"}'
    for label, cmd in (("-f body=", gh + "-f body='" + skip + "'"), ("-f 'body=...'", gh + "-f 'body=" + skip + "'"),
                       ("--raw-field", gh + '--raw-field "body=' + skip + '"'), ("-X POST", gh + "-X POST -F body=\"" + skip + "\""),
                       ("cd prefix", "cd /w/bbm-infrastructure && " + gh + "-f body='" + skip + "'")):
        check(f"granted: gh api skip comment ({label})", permit(_row_calls(("Bash", {"command": cmd}, real))), "granted")
    cmd = gh + "-f body='" + skip + "'"
    for label, bad in (("a bare id (stdout is forgeable)", '{"id": 55}'),
                       ("an html_url for another issue", real.replace("/2909#", "/1#")),
                       ("an html_url for another repo", real.replace("bbm-work", "bbm-content")),
                       ("an html_url whose comment id differs", real.replace("issuecomment-55", "issuecomment-56")),
                       ("a 404", "gh: Not Found (HTTP 404)")):
        check(f"nothing: gh api skip whose result is {label}", permit(_row_calls(("Bash", {"command": cmd}, bad))), "none")
    # Desk review #973 item 1: the forging shapes it found, each with a result that would otherwise pass.
    for label, bad in (("echo of the command", "echo 'gh api repos/brand-bridge-media/bbm-work/issues/2909/comments -f body=\"" + skip + "\"'"),
                       ("echo then a # comment", "echo '" + real + "' # " + cmd),
                       ("|| echo fallback", cmd + " || echo '" + real + "'"),
                       ("; echo", cmd + "; echo '" + real + "'"),
                       ("&& echo", cmd + " && echo '" + real + "'"),
                       ("a pipe", cmd + " | cat"),
                       ("$(...) substitution", cmd + " $(echo x)"),
                       ("a second line", "true\n" + cmd),
                       ("another repo", cmd.replace("bbm-work", "scratch")),
                       ("-X GET", gh + "-X GET -f body='" + skip + "'"),
                       ("--method=GET", gh + "--method=GET -f body='" + skip + "'"),
                       ("a comment edit", "gh api -X PATCH repos/brand-bridge-media/bbm-work/issues/comments/5 -f body='" + skip + "'"),
                       ("another body", gh + "-f body='hello world, all fine'"),
                       ("a body from --input", gh + "--input body.json")):
        check(f"nothing: gh api forging shape ({label})", permit(_row_calls(("Bash", {"command": bad}, real))), "none")
    check("nothing: a Bash call with no command", permit(_row_calls(("Bash", {}, real))), "none")
    check("_skip_body names the repo and issue (connector)", _skip_body(add, {**bw, "issue_number": 7, "body": skip}),
          ("brand-bridge-media/bbm-work", "7"))
    check("_skip_body names the repo and issue (gh api)", _skip_body("Bash", {"command": cmd}),
          ("brand-bridge-media/bbm-work", "2909"))
    check("nothing: nothing recorded", permit([]), "none")

    # Locating the file.
    check("locate: repo, relative path and branch", locate("/w/bbm-infrastructure/.github/workflows/a.yml", _fake_git()),
          ("brand-bridge-media", "bbm-infrastructure", ".github/workflows/a.yml", "claude/project-thread-x"))
    check("locate: ssh remote", locate("/w/bbm-infrastructure/x.py", _fake_git(url="git@github.com:brand-bridge-media/bbm-infrastructure.git"))[:2],
          ("brand-bridge-media", "bbm-infrastructure"))
    check("locate: outside a checkout", locate("/tmp/x.py", _fake_git(rc=128)), None)
    check("locate: empty path", locate("", _fake_git()), None)

    # The decision.
    wf = {"tool_name": "Edit", "tool_input": {"file_path": "/w/bbm-infrastructure/.github/workflows/deploy-workers.yml"}}

    def reason(d):
        return (d or {}).get("hookSpecificOutput", {}).get("permissionDecisionReason", "")

    d = decide(wf, rules, _fake_git())
    r0 = reason(d)
    check("enforce: first gated edit denied", (d or {}).get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
    check("deny: names the board call, the desk, the rubric and how to read the answer",
          all(x in r0 for x in ("ask_track('ci-speed'", "v_track_desk_health", RUBRIC, "PLAN:", "v_track_request_messages",
                                 "Skipping LCH-600 review:")), True)
    check("deny: asks for minutes and what it replaces", "seconds added per PR" in r0 and "replaces" in r0, True)
    d = decide(dict(wf, transcript_rows=_row_calls(posted)), rules, _fake_git())
    check("posted, no answer yet: still denied, told to wait for the answer",
          "Your plan is posted" in reason(d) and "follow_up" in reason(d), True)
    check("posted: does not repeat the post-the-plan step", "1. Post the plan" in reason(d), False)
    check("not_yet: still denied", reason(decide(dict(wf, transcript_rows=_row_calls(posted, (sql, read_q, answer("not_yet")))),
                                                rules, _fake_git())) != "", True)
    check("approved: edit goes through", decide(dict(wf, transcript_rows=_row_calls(posted, (sql, read_q, answer("accepted")))),
                                               rules, _fake_git()), None)
    check("enforce: told flag never lifts the hold", reason(decide(dict(wf, told=True), rules, _fake_git())) != "", True)
    sh = dict(rules, plan=dict(p, mode="shadow"))
    d = decide(wf, sh, _fake_git())
    note = (d or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
    check("shadow (kill switch): note, never a decision", note.startswith(f"{TAG} SHADOW would-ask-plan")
          and "permissionDecision" not in d["hookSpecificOutput"], True)
    check("shadow: told once per session", decide(dict(wf, told=True), sh, _fake_git()), None)
    check("exempt: lch branch never asked", decide(wf, rules, _fake_git(branch="lch744-plan-stage")), None)
    check("other repo file: default rules still scope it",
          decide({"tool_input": {"file_path": "/w/x/README.md"}}, rules, _fake_git(top="/w/x", url="https://github.com/o/x")), None)
    check("unrelated file: never asked", decide({"tool_input": {"file_path": "/w/bbm-infrastructure/docs/a.md"}}, rules, _fake_git()), None)
    check("outside git: allowed", decide(wf, rules, _fake_git(rc=128)), None)
    check("notebook path is read", decide({"tool_input": {"notebook_path": "/w/bbm-infrastructure/scripts/ci/a.ipynb"}},
                                          rules, _fake_git()) is not None, True)

    # The hook itself: main() hands the edit, its folder and the built-in list to rules_source, and prints the answer.
    import contextlib
    import io
    import rules_source
    keep, seen = (rules_source.decide, globals()["decide"], sys.stdin), []

    def spy(g, bundled, judge, near):
        seen.append((g is gate, bundled == rules, near))
        return judge(bundled)
    path = "/w/bbm-infrastructure/.github/workflows/deploy-workers.yml"
    try:
        rules_source.decide = spy
        globals()["decide"] = lambda payload, r: {"asked": payload["tool_input"], "same": r == rules}
        buf = io.StringIO()
        for key in ("file_path", "notebook_path"):
            sys.stdin = io.StringIO(json.dumps({"tool_name": "Edit", "tool_input": {key: path}}))
            with contextlib.redirect_stdout(buf):
                check(f"hook: {key} answered", main(), 0)
        quiet = io.StringIO()
        sys.stdin = io.StringIO(json.dumps({"tool_name": "Read", "tool_input": {"file_path": path}}))
        with contextlib.redirect_stdout(quiet):
            check("hook: any other tool is let through unread", (main(), quiet.getvalue(), len(seen)), (0, "", 2))
        check("hook: the answer is printed", json.loads(buf.getvalue().splitlines()[0]), {"asked": {"file_path": path}, "same": True})
        check("hook: main's list is looked for from the edited file's folder", seen, [(True, True, os.path.dirname(path))] * 2)
    finally:
        rules_source.decide, globals()["decide"], sys.stdin = keep

    passed = sum(ok for _, ok in results)
    print(f"selftest: {passed}/{len(results)} checks passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())

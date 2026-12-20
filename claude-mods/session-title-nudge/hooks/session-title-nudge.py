#!/usr/bin/env python3
"""SessionStart + PostToolUse nudge — sessions are named by their ticket (LCH-528).

WHAT IT DOES.
  * SessionStart: injects the naming convention, so the first thing a session
    knows is to title itself `<TICKET> — <3-6 word summary>`.
  * PostToolUse on a new infrastructure issue (GitHub MCP issue_write method create,
    or a `gh api` POST, on brand-bridge-media/bbm-health-issues): when the issue is born
    mid-session, injects "if this session is still <PROJ>-TBD, rename it to HEALTH-<n> — ...".
    LC-2141 (2026-12-20): Jira is read-only, so the createJiraIssue trigger is gone. A bbm-work
    issue gets no nudge until the operator's naming line gives bbm-work issues a form (bbm-work #2911).

WHY A NUDGE, NOT A BAND. A hook cannot read the session's current title (no MCP
client, LC-1017), so it cannot tell a misnamed session from a well-named one. It can
put the rule in front of the model at the two moments it matters: the start, and
the moment the ticket key first exists. Operator preference: an untracked session is named <PROJ>-TBD,
renamed once the ticket exists.

Self-test: python3 session-title-nudge.py --selftest
"""
from __future__ import annotations

import json
import re
import sys

HEALTH_URL = re.compile(r'github\.com/brand-bridge-media/bbm-health-issues/issues/(\d+)')
HEALTH_POST = re.compile(r'\bgh\s+api\b[^\n|;&]*repos/brand-bridge-media/bbm-health-issues/issues(?=[\s\'"]|$)')
GITHUB_MCP = re.compile(r'^mcp__(github|GitHub\w*)__issue_write$', re.I)


def _creates_health_issue(tool: str, tool_input: dict) -> bool:
    if GITHUB_MCP.match(tool):
        return (str(tool_input.get("method") or "").lower() == "create"
                and str(tool_input.get("owner") or "").lower() == "brand-bridge-media"
                and str(tool_input.get("repo") or "").lower() == "bbm-health-issues")
    if tool == "Bash":
        return bool(HEALTH_POST.search(str(tool_input.get("command") or "")))
    return False

START = ("[mod:session-title-nudge] Name this session by its ticket: `<TICKET> — <3-6 word "
         "summary>` (LC / BBM; the ticket most of the work serves) via set_session_title. "
         "Infrastructure issues live in brand-bridge-media/bbm-health-issues, not Jira: name those "
         "`HEALTH-<issue#> — …`. Untracked: `<PROJ>-TBD — …`, renamed once the ticket exists. "
         "No project: `NOJIRA — …`.")


def evaluate(payload: dict) -> tuple[str, str] | None:
    event = payload.get("hook_event_name") or ""
    if event == "SessionStart":
        return "SessionStart", START
    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    if event == "PostToolUse" and _creates_health_issue(tool, tool_input):
        resp = payload.get("tool_response")
        text = resp if isinstance(resp, str) else json.dumps(resp, default=str)
        m = HEALTH_URL.search(text)
        if m:
            key = f"HEALTH-{m.group(1)}"
            return "PostToolUse", (
                f"[mod:session-title-nudge] {key} now exists. If this session's title is "
                f"still `<PROJ>-TBD — …` and {key} is the issue most of the work serves, "
                f"rename it to `{key} — <same summary>` with set_session_title.")
    return None


def _selftest() -> int:
    checks = fails = 0

    def ck(cond: bool, label: str) -> None:
        nonlocal checks, fails
        checks += 1
        if not cond:
            fails += 1
            sys.stderr.write(f"  FAIL: {label}\n")

    r = evaluate({"hook_event_name": "SessionStart"})
    ck(r and r[0] == "SessionStart" and "-TBD" in r[1], "SessionStart injects the convention")
    # LCH-794: the project list is LC / BBM plus HEALTH-<issue#>; LCH and LCC are no longer suggested.
    ck(r and "(LC / BBM;" in r[1] and "`HEALTH-<issue#> — …`" in r[1] and "bbm-health-issues" in r[1], "LCH-794: the list names LC / BBM and HEALTH-<issue#>")
    ck(r and "LCH" not in r[1] and "LCC" not in r[1], "LCH-794: LCH and LCC are dropped from the suggested list")
    H = "mcp__GitHub_Custom__issue_write"
    url = "https://github.com/brand-bridge-media/bbm-health-issues/issues/42"
    mk = {"method": "create", "owner": "brand-bridge-media", "repo": "bbm-health-issues", "title": "t"}
    post = lambda tool, inp, resp: evaluate({"hook_event_name": "PostToolUse", "tool_name": tool,  # noqa: E731
                                             "tool_input": inp, "tool_response": resp})
    r = post(H, mk, {"number": 42, "html_url": url})
    ck(r and "HEALTH-42 now exists" in r[1] and "`HEALTH-42 — <same summary>`" in r[1], "MCP create names HEALTH-<n>")
    r = post(H, mk, json.dumps(json.dumps({"html_url": url})))
    ck(r and "HEALTH-42" in r[1], "escaped string response is read")
    ck(post(H, mk, "error") is None, "no issue URL in result -> silent")
    ck(post(H, {**mk, "method": "update", "issue_number": 42}, {"html_url": url}) is None, "an update is not a birth")
    ck(post(H, {**mk, "repo": "bbm-work"}, {"html_url": url}) is None, "bbm-work has no naming form yet (#2911)")
    ck(post(H, {**mk, "owner": "someone"}, {"html_url": url}) is None, "another owner is ignored")
    ck(post("mcp__github__issue_write", mk, {"html_url": url}) is not None, "the github connector matches too")
    ck(post("mcp__Atlassian__createJiraIssue", {}, {"key": "LCH-528", "self": url}) is None, "LC-2141: Jira creation no longer nudges, even with a health URL in the result")
    cmd = "gh api repos/brand-bridge-media/bbm-health-issues/issues -f title=x -f body=y"
    ck(post("Bash", {"command": cmd}, url + "\n") is not None, "gh api POST of a health issue nudges")
    ck(post("Bash", {"command": "gh api repos/brand-bridge-media/bbm-health-issues/issues/42/comments -f body=x"},
            url) is None, "a comment on an existing issue does not")
    ck(post("Bash", {"command": "echo " + url}, url) is None, "a URL in other shell output does not")
    ck(evaluate({"hook_event_name": "Stop"}) is None and evaluate({}) is None, "other events silent")
    ck(post(H, mk, {"o": object()}) is None, "unserialisable response tolerated")
    ck(post(H, "not a dict", {"html_url": url}) is None, "non-dict input tolerated")

    import os
    import subprocess
    run = lambda s: subprocess.run([sys.executable, os.path.abspath(__file__)], input=s,  # noqa: E731
                                   capture_output=True, text=True)
    p = run(json.dumps({"hook_event_name": "SessionStart"}))
    out = json.loads(p.stdout)["hookSpecificOutput"]
    ck(p.returncode == 0 and out["hookEventName"] == "SessionStart" and "TICKET" in out["additionalContext"],
       "main(): SessionStart emits additionalContext")
    p = run("{x")
    ck(p.returncode == 1 and p.stdout == "", "main(): junk fails open and visible")

    print(f"session-title-nudge selftest: {checks - fails}/{checks} checks passed")
    return 1 if fails else 0


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        r = evaluate(payload if isinstance(payload, dict) else {})
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"session-title-nudge: could not evaluate ({e}).\n")
        return 1
    if r:
        json.dump({"hookSpecificOutput": {"hookEventName": r[0], "additionalContext": r[1]}},
                  sys.stdout)
        sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

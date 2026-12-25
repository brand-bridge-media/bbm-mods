#!/usr/bin/env python3
"""SessionStart + PostToolUse nudge — sessions are named by their ticket (LCH-528).

WHAT IT DOES.
  * SessionStart: injects the naming convention, so the first thing a session
    knows is to title itself `<TICKET> — <3-6 word summary>`.
  * PostToolUse on a new issue (GitHub MCP issue_write method create, or a `gh api` POST,
    on brand-bridge-media/bbm-work, bbm-health-issues or bbm): when the issue is born
    mid-session, injects "if this session is still <desk>-TBD, rename it to <KEY>-<n> — ...".
    bbm-work #2911 (2026-12-21): Jira is retired and the operator's naming line now gives every
    issue repo a key: WORK-<n> (bbm-work), HEALTH-<n> (bbm-health-issues), BBM-<n> (bbm).
    Untracked is <track desk>-TBD; no project is NOTRACK.

WHY A NUDGE, NOT A BAND. A hook cannot read the session's current title (no MCP
client, LC-1017), so it cannot tell a misnamed session from a well-named one. It can
put the rule in front of the model at the two moments it matters: the start, and
the moment the ticket key first exists. Operator preference: an untracked session is named <desk>-TBD,
renamed once the ticket exists.

NOT IN A PROJECT THREAD (bbm-work #3159). A thread of a claude.ai project has its own title, which
the project's own rules set and people find it by, so both reminders stay silent there. The
harness marks such a session with CLAUDE_CODE_ENTRYPOINT=remote_projects; any other value, or
none, keeps the reminders.

Self-test: python3 session-title-nudge.py --selftest
"""
from __future__ import annotations

import json
import os
import re
import sys

# Why a table: the operator's naming line (bbm-work #2911) gives each issue repo one key prefix.
KEYS = {"bbm-work": "WORK", "bbm-health-issues": "HEALTH", "bbm": "BBM"}
_REPOS = "|".join(re.escape(r) for r in sorted(KEYS, key=len, reverse=True))
ISSUE_URL = re.compile(r'github\.com/brand-bridge-media/(' + _REPOS + r')/issues/(\d+)')
ISSUE_POST = re.compile(r'\bgh\s+api\b[^\n|;&]*repos/brand-bridge-media/(' + _REPOS + r')/issues(?=[\s\'"]|$)')
GITHUB_MCP = re.compile(r'^mcp__(github|GitHub\w*)__issue_write$', re.I)


PROJECT_ENTRYPOINT = "remote_projects"


def _created_repo(tool: str, tool_input: dict) -> str | None:
    """The repo a new issue is being created in, when it is one of KEYS; else None."""
    if GITHUB_MCP.match(tool):
        repo = str(tool_input.get("repo") or "").lower()
        if (str(tool_input.get("method") or "").lower() == "create"
                and str(tool_input.get("owner") or "").lower() == "brand-bridge-media" and repo in KEYS):
            return repo
        return None
    if tool == "Bash":
        m = ISSUE_POST.search(str(tool_input.get("command") or ""))
        return m.group(1) if m else None
    return None

START = ("[mod:session-title-nudge] Name this session by its issue: `<KEY> — <3-6 word summary>` "
         "(the issue most of the work serves) via set_session_title. KEY is `WORK-<issue#>` for "
         "brand-bridge-media/bbm-work, `HEALTH-<issue#>` for bbm-health-issues, `BBM-<issue#>` for bbm. "
         "Untracked: `<track desk>-TBD — …`, renamed once the issue exists. No project: `NOTRACK — …`.")


def evaluate(payload: dict, entrypoint: str = "") -> tuple[str, str] | None:
    if entrypoint == PROJECT_ENTRYPOINT:
        return None
    event = payload.get("hook_event_name") or ""
    if event == "SessionStart":
        return "SessionStart", START
    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    repo = _created_repo(tool, tool_input) if event == "PostToolUse" else None
    if repo:
        resp = payload.get("tool_response")
        text = resp if isinstance(resp, str) else json.dumps(resp, default=str)
        # The URL must be in the repo the call created in, so a linked URL elsewhere never names it.
        m = next((x for x in ISSUE_URL.finditer(text) if x.group(1) == repo), None)
        if m:
            key = f"{KEYS[repo]}-{m.group(2)}"
            return "PostToolUse", (
                f"[mod:session-title-nudge] {key} now exists. If this session's title is "
                f"still `<desk>-TBD — …` and {key} is the issue most of the work serves, "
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
    # bbm-work #2911: keys are WORK / HEALTH / BBM; no Jira project key is suggested.
    ck(r and "`WORK-<issue#>`" in r[1] and "`HEALTH-<issue#>`" in r[1] and "`BBM-<issue#>`" in r[1], "#2911: names WORK, HEALTH and BBM keys")
    ck(r and "NOTRACK" in r[1] and "NOJIRA" not in r[1] and "Jira" not in r[1], "#2911: no-project form is NOTRACK, Jira gone")
    ck(r and "LC /" not in r[1] and "LCH" not in r[1] and "LCC" not in r[1], "#2911: Jira project keys are not suggested")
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
    wurl = "https://github.com/brand-bridge-media/bbm-work/issues/2911"
    r = post(H, {**mk, "repo": "bbm-work"}, {"html_url": wurl})
    ck(r and "WORK-2911 now exists" in r[1] and "`WORK-2911 — <same summary>`" in r[1], "#2911: bbm-work create names WORK-<n>")
    r = post(H, {**mk, "repo": "bbm"}, {"html_url": "https://github.com/brand-bridge-media/bbm/issues/7"})
    ck(r and "BBM-7 now exists" in r[1], "#2911: bbm create names BBM-<n>")
    ck(post(H, {**mk, "repo": "bbm-work"}, {"html_url": url}) is None, "a URL from another repo never names the new issue")
    ck(post(H, {**mk, "repo": "bbm-content"}, {"html_url": "https://github.com/brand-bridge-media/bbm-content/issues/3"}) is None, "a repo without a key is ignored")
    ck(post("Bash", {"command": "gh api repos/brand-bridge-media/bbm-work/issues -f title=x"}, wurl) is not None, "gh api POST of a bbm-work issue nudges")
    ck(post("Bash", {"command": "gh api repos/brand-bridge-media/bbm-workshop/issues -f title=x"},
            "https://github.com/brand-bridge-media/bbm-workshop/issues/1") is None, "a longer repo name is not bbm-work")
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

    ck(evaluate({"hook_event_name": "SessionStart"}, "remote_projects") is None, "#3159: silent at the start of a project thread")
    ck(evaluate({"hook_event_name": "PostToolUse", "tool_name": H, "tool_input": mk, "tool_response": {"html_url": url}},
                "remote_projects") is None, "#3159: no rename reminder in a project thread")
    ck(evaluate({"hook_event_name": "SessionStart"}, "remote") is not None, "#3159: any other session still gets it")

    import subprocess
    run = lambda s, ep="cli": subprocess.run([sys.executable, os.path.abspath(__file__)], input=s,  # noqa: E731
                                             capture_output=True, text=True, env={**os.environ, "CLAUDE_CODE_ENTRYPOINT": ep})
    p = run(json.dumps({"hook_event_name": "SessionStart"}), "remote_projects")
    ck(p.returncode == 0 and p.stdout == "", "#3159: main() reads the entrypoint and stays silent in a project thread")
    p = run(json.dumps({"hook_event_name": "SessionStart"}))
    out = json.loads(p.stdout)["hookSpecificOutput"]
    ck(p.returncode == 0 and out["hookEventName"] == "SessionStart" and "<KEY>" in out["additionalContext"],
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
        r = evaluate(payload if isinstance(payload, dict) else {}, os.environ.get("CLAUDE_CODE_ENTRYPOINT", ""))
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

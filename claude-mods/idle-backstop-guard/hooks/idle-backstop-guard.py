#!/usr/bin/env python3
"""Stop guard: a session that leaves a pull request open says who moves it next (LC-2167).

WHAT IT DECIDES. At the end of a turn, one question: "does this session leave a pull request it took on, still open,
without saying who acts next?" (operator decision 2026-11-16: no deliverable goes stale; the only exit is the operator
abandoning it in writing). The reply that stands must then carry ONE of:
  * a line `Next owner: <who, and when>` (e.g. `Next owner: this session, when the merge event arrives`), or
  * a line starting `NEEDS YOU:` (the operator is next, with the one action they take), or
  * the operator's written abandon: a line starting `ABANDONED BY OPERATOR` plus a `> quote` of the operator's words.
In a project thread an unanswered decision card counts too: it names the operator by itself.

THE REPLY THAT STANDS. In a terminal session it is the turn's last text. In a project thread the person never sees plain
text, only messages posted with the hearthbot tools, so it is the newest posted message, from this turn or an earlier one,
as it reads now: an edit counts when it changes that newest message, and an edit of an older message changes nothing.
So a turn that answers a bot event silently is judged by the reply the person already has.

WHICH PULL REQUESTS. Those the session subscribed to (`subscribe_pr_activity`, which every session calls right after it opens
a PR) and those it opened through the GitHub connector, minus those the transcript shows merged, closed or unsubscribed since.
Project threads have no connector and open PRs with `gh api` inside shell scripts; reading the scripts missed 2 of 3 real
creates in a replay, the subscription missed none (bbm-work#3159). A transcript can miss a merge, so before anything is
refused the mod asks GitHub for the live state of each one (`needs` in the first answer, `pr_states` in the second
question). Closed there: not open. Unreadable there: NOT CHECKED, never a refusal.

CHILD. A session another session created gets NOT CHECKED and is never blocked: nobody reads its replies live. A project
thread is started by the project's coordinator and so has a parent too, but a person reads it: `origin` is
`claude-in-hearth`, and it is judged like any other session a person watches (bbm-work#3159).

WHAT LEFT (bbm-work#3159, 2026-12-25). Until 0.3.0 this mod also refused a turn end while a fleet child or a watcher item was
open with no server-side check-in within 35 minutes (LC-2043). Its only sources were fleet-tracker, pr-ci-watch, dispatch-watch
and workflow-run-watch, retired in bbm-work#3159: GitHub events wake the session on the server (`subscribe_pr_activity`),
and project threads have no fleet children.

MODE is data, owner-rule.json beside this file: off | shadow | enforce. In shadow a miss is a toast and a receipt line.

FAIL OPEN. An unreadable source or a crash allows the turn, NOT CHECKED. MAX_BLOCKS refusals in a row release it, so an
unattended run is never trapped (LC-1910, LC-1968).

Input (stdin JSON): transcript_path, blocks (int, refusals in a row); second question also session (get_session text|null)
and pr_states {"pr:owner/repo#n": "open"|"closed"|null}.
Output (stdout JSON): {verdict: PASS|BLOCK|NOT CHECKED|OFF, reason, block, needs?: [pr keys], shadow?: text, released?: true}.
`needs` means "read these and ask again"; it never stands as a verdict.

Self-test: python3 idle-backstop-guard.py --selftest
Past turn ends of a real transcript: python3 idle-backstop-guard.py --replay <transcript.jsonl>
"""
from __future__ import annotations

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # `python3 -I` does not add the script directory
import transcript_reader as tr  # noqa: E402

OWN = "[mod:idle-backstop-guard]"
MAX_BLOCKS = 3            # refusals in a row, then the turn may end (toasted): a guard bug cannot trap a session
MODE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "owner-rule.json")
MODES = ("off", "shadow", "enforce")
THREAD_ORIGIN = "claude-in-hearth"


def _json_in(text: object):
    if not isinstance(text, str):
        return None
    # Outermost braces; with none, or in the wrong order, the slice is not JSON and the except returns None.
    try:
        return json.loads(text[text.find("{"):text.rfind("}") + 1])
    except ValueError:
        return None


def signal_of(text: object) -> str:
    """get_session (no id) reply -> 'child' | 'top' | 'unreadable'."""
    v = _json_in(text)
    ccr = v.get("ccr") if isinstance(v, dict) else None
    if not isinstance(ccr, dict) or not isinstance(ccr.get("id"), str) or not ccr["id"]:
        return "unreadable"
    if ccr.get("origin") == THREAD_ORIGIN:
        return "top"  # a project thread: its parent is the coordinator, but a person reads it
    p = ccr.get("parent_session_id")
    if p is None or (isinstance(p, str) and not p.strip()):
        return "top"
    return "child" if isinstance(p, str) else "unreadable"


# ---- the reply that stands --------------------------------------------------------------------

_MARKUP = re.compile(r"^[\s>*_`#-]+")
OWNER_LINE = re.compile(r"^(?:next owner|needs you)[*_`]*\s*[:\-]\s*(.+)$", re.IGNORECASE)
NOT_AN_OWNER = {"na", "unknown", "?", "-", "noone"}
# "NEEDS YOU: nothing" and "none for now" read as an owner line but name nobody, whatever follows the word (health#1287).
# Only the FIRST word counts: "this session; nothing needed from you" does name an owner.
NAMES_NOBODY = re.compile(r"(?:nothing|none|nobody|no[ -]one|no action|not needed|nil|n/a|tbd)\b", re.IGNORECASE)

THREAD = "hearthbot__"
POST = THREAD + "post_message"
EDIT = THREAD + "edit_message"
CARD = THREAD + "request_decision"
CARD_CLOSED = THREAD + "close_decision"
SILENT = THREAD + "no_reply_needed"
MESSAGE_ID = re.compile(r'"message_id"\s*:\s*"([^"]+)"')
CARD_ANSWERED = 'reason="decision-chosen"'


def next_owner(reply: str) -> str | None:
    """The owner named on a `Next owner:` or `NEEDS YOU:` line, or None. A placeholder (nothing, none, TBD, ?) names nobody."""
    for ln in reply.splitlines():
        m = OWNER_LINE.match(_MARKUP.sub("", ln).strip())
        if m:
            who = re.sub(r"[*_`]", "", m.group(1)).strip().rstrip(".")
            if len(who) >= 3 and who.lower() not in NOT_AN_OWNER and not NAMES_NOBODY.match(who):
                return who
    return None


def abandoned(reply: str) -> bool:
    """The operator's written abandon: an `ABANDONED BY OPERATOR` line AND a non-empty `> quote` (same marker as LCH-703)."""
    lines = reply.splitlines()
    head = any(_MARKUP.sub("", ln).strip().upper().startswith("ABANDONED BY OPERATOR") for ln in lines)
    quote = any(ln.lstrip().startswith(">") and len(re.sub(r"[\s>*_`\"]", "", ln)) >= 3 for ln in lines)
    return head and quote


def in_thread(rows: list[dict]) -> bool:
    return any(THREAD in name for name, _, _ in tr.tool_uses(rows))


def standing(rows: list[dict]) -> tuple[str, bool]:
    """(the newest reply the person has, is an unanswered decision card in front of them). See THE REPLY THAT STANDS."""
    if not in_thread(rows):
        return tr.final_reply_text(rows), False
    results = {b.get("tool_use_id"): _flat(b.get("content")) for r in rows if r.get("type") == "user"
               for b in tr._blocks(r) if b.get("type") == "tool_result"}
    newest, text, card = "", "", False
    for r in rows:
        if tr._is_prompt(r) and any(CARD_ANSWERED in (b.get("text") or "") for b in tr._blocks(r)):
            card = False
        for name, inp, tid in tr.tool_uses([r]):
            if name.endswith(CARD_CLOSED):
                card = False
            m = MESSAGE_ID.search(results.get(tid, ""))
            if not m:
                continue  # refused or failed: the person never got it
            if name.endswith(CARD):
                card = True
            elif name.endswith(POST):
                newest, text, card = m.group(1), str(inp.get("text") or ""), False
            elif name.endswith(EDIT) and inp.get("message_id") == newest:
                text = str(inp.get("text") or "")
    return text, card


def _flat(content: object) -> str:
    if isinstance(content, list):
        return "\n".join(str(x.get("text") or "") for x in content if isinstance(x, dict))
    return content if isinstance(content, str) else ""


# ---- the pull requests this session took on ---------------------------------------------------

FAILED = re.compile(r"\berror\b|\bfailed\b|not mergeable|\b40[0-9]\b|\b422\b", re.IGNORECASE)
PR_URL = re.compile(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(\d+)")
PR_DONE = re.compile(r'"outcome"\s*:\s*"(?:merged|closed)"\s*,\s*"pr"\s*:\s*"([\w.-]+/[\w.-]+)#(\d+)"')
# ALLOWLIST: only the tool's own success line counts, and not one that says another agent holds the events.
HELD = re.compile(r"^\s*Subscribed to activity on ([\w.-]+/[\w.-]+)#(\d+)", re.IGNORECASE)
NOT_HELD = re.compile(r"already watching|another (?:conversation|session|claude)", re.IGNORECASE)


def session_prs(rows: list[dict]) -> list[str]:
    """`pr:<owner>/<repo>#<n>` for every PR this session took on and the transcript does not show merged or closed.

    Read in transcript order, so the newest word on a PR wins: one unsubscribed and then subscribed again is taken on
    again (health#1287). Re-subscribing to a merged PR is harmless: the live read on GitHub finds it closed."""
    uses = {tid: (name, inp) for name, inp, tid in tr.tool_uses(rows)}
    held: dict[str, None] = {}  # a dict, not a set: the refusal lists them in the order they were taken on
    for r in rows:
        if r.get("type") != "user":
            continue
        prompt = tr._is_prompt(r)
        for b in tr._blocks(r):
            if b.get("type") == "tool_result":
                (name, inp), text = uses.get(b.get("tool_use_id"), ("", {})), _flat(b.get("content"))
            elif prompt and b.get("type") == "text":
                name, inp, text = "", {}, b.get("text") or ""
            else:
                continue
            short = name.split("__")[-1]
            if short == "subscribe_pr_activity":
                m = HELD.search(text)
                if m and not NOT_HELD.search(text):
                    held[f"pr:{m.group(1)}#{m.group(2)}"] = None
            elif short == "create_pull_request":
                m = PR_URL.search(text)
                if m:
                    held[f"pr:{m.group(1)}#{m.group(2)}"] = None
            elif (short in ("merge_pull_request", "unsubscribe_pr_activity")
                  or short == "update_pull_request" and str(inp.get("state", "")).lower() == "closed"):
                if not FAILED.search(text):  # a refused merge or close leaves the PR open
                    # A call missing owner/repo/number yields a key like `pr:None/r#7` that matches no PR: harmless.
                    held.pop(f"pr:{inp.get('owner')}/{inp.get('repo')}#{inp.get('pullNumber', inp.get('pull_number'))}", None)
            # The merge queue merges a PR outside the session; the session learns it from a GitHub event (a
            # ReadNotifications result or a wake), never from its own merge call. A forged line in a PR comment could
            # only relax a reminder.
            for repo, n in PR_DONE.findall(text):
                held.pop(f"pr:{repo}#{n}", None)
    return list(held)


# ---- the verdict ------------------------------------------------------------------------------

def read_mode(path: str = MODE_FILE) -> str | None:
    """off | shadow | enforce, or None when the file is unreadable (the rule is then NOT CHECKED, never enforced)."""
    try:
        with open(path) as fh:
            m = json.load(fh).get("mode")
    except (OSError, ValueError, AttributeError):
        return None
    return m if m in MODES else None


def block_text(prs: list[str], thread: bool, has_reply: bool) -> str:
    how = ("Add the line to your last message with edit_message; do not post the message again." if thread and has_reply
           else "Post one reply that carries the line." if thread
           else "Re-send the final reply with the line.")
    return (f"{OWN} Owner rule (LC-2167): this session leaves {len(prs)} open pull request(s) and the reply does not say "
            "who moves them next.\n" + "\n".join(f"- {k[len('pr:'):]}" for k in prs)
            + f"\n{how} The line is `Next owner: <who, and when they act>`: this session when the merge event arrives, the "
              "operator with the one action they take, or a named thread or issue. Only the operator can drop a pull request: "
              "a line `ABANDONED BY OPERATOR` plus a `> quote` of their words.")


def _said(verdict: str, reason: str, **more) -> dict:
    return {"verdict": verdict, "reason": reason, "block": None, **more}


def decide(p: dict, mode: str | None = "__file__") -> dict:
    """{verdict, reason, block, needs?, shadow?, released?}. The first question carries no `pr_states`."""
    if mode == "__file__":
        mode = read_mode()
    if mode == "off":
        return _said("OFF", "owner rule off")
    if mode is None:
        return _said("NOT CHECKED", "owner-rule.json unreadable")
    rows = tr.rows_for(p)
    if not rows:
        return _said("NOT CHECKED", "no transcript")
    prs = session_prs(rows)
    states = p.get("pr_states")
    if isinstance(states, dict):
        prs = [k for k in prs if states.get(k) != "closed"]
    if not prs:
        return _said("PASS", "no open pull request")
    reply, card = standing(rows)
    if abandoned(reply):
        return _said("PASS", f"{len(prs)} open; abandoned by the operator in writing")
    who = "the operator, on the decision card" if card else next_owner(reply)
    if who:
        return _said("PASS", f"{len(prs)} open; next owner: {who[:80]}")
    miss = f"{len(prs)} open pull request(s) and the reply names no next owner"
    if not isinstance(states, dict):
        return _said("NOT CHECKED", miss + "; live state not read yet", needs=prs)
    prs = [k for k in prs if states.get(k) == "open"]
    if not prs:
        return _said("NOT CHECKED", miss + "; GitHub did not say whether they are still open")
    if mode == "shadow":
        return _said("NOT CHECKED", miss + "; shadow mode", shadow=f"{OWN} SHADOW owner rule would block: {miss}")
    if signal_of(p.get("session")) != "top":
        return _said("NOT CHECKED", miss + "; not a readable session a person watches, not blocking")
    if _blocks(p) >= MAX_BLOCKS:
        # released: true tells the mod to re-arm (reset its count) so the next turn end is judged afresh.
        return _said("NOT CHECKED", f"{miss}; released after {MAX_BLOCKS} refusals", released=True)
    return {"verdict": "BLOCK", "reason": miss, "block": block_text(prs, in_thread(rows), bool(reply))}


def _blocks(p: dict) -> int:
    b = p.get("blocks")
    return b if isinstance(b, int) and not isinstance(b, bool) else 0


# ---- replay -----------------------------------------------------------------------------------

def turn_ends(rows: list[dict]) -> list[int]:
    """Row counts at which a past turn ended: before each prompt, after each silent end of a thread turn, and at the end.

    A compaction summary is not a stop. An end with no assistant row since the one before is the same end."""
    silent = {tid for name, _, tid in tr.tool_uses(rows) if name.endswith(SILENT)}
    ends = {len(rows)}
    for i, r in enumerate(rows):
        if tr._is_prompt(r) and not r.get("isCompactSummary"):
            ends.add(i)
        elif r.get("type") == "user" and any(b.get("tool_use_id") in silent for b in tr._blocks(r)):
            ends.add(i + 1)
    out, last = [], 0
    for e in sorted(ends):
        if any(r.get("type") == "assistant" for r in rows[last:e]):
            out.append(e)
            last = e
    return out


def replay(rows: list[dict]) -> list[str]:
    """The rule's answer at every past turn end that left a PR open. The live state is not known for the past, so a PR
    merged without an event in the transcript shows as open: check a WOULD ASK line against the PR's merge time."""
    out = []
    for e in turn_ends(rows):
        v = decide({"transcript_rows": rows[:e]}, "enforce")
        if v["reason"] != "no open pull request":
            ts = next((str(r["timestamp"]) for r in reversed(rows[:e]) if r.get("timestamp")), "?")
            out.append(f"{ts[:19]}  " + (f"WOULD ASK: {', '.join(v['needs'])}" if v.get("needs") else f"{v['verdict']}: {v['reason']}"))
    return out


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    if len(sys.argv) == 3 and sys.argv[1] == "--replay":
        rows = tr.rows_for({"transcript_path": sys.argv[2]})
        lines = replay(rows)
        print("\n".join(lines))
        print(f"turn ends: {len(turn_ends(rows))}; with an open pull request: {len(lines)}; "
              f"would ask GitHub, then block if still open: {sum('WOULD ASK' in ln for ln in lines)}")
        return 0
    try:
        payload = json.loads(sys.stdin.read())  # empty input is a ValueError too: the mod always sends a payload
        if not isinstance(payload, dict) or "blocks" not in payload:
            raise ValueError("not a guard payload")
        out = decide(payload)
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"{OWN} NOT CHECKED: {type(e).__name__}\n")
        return 1
    json.dump(out, sys.stdout)
    sys.stdout.write("\n")
    return 0


def _selftest() -> int:
    checks = fails = 0

    def ck(ok: bool, msg: str) -> None:
        nonlocal checks, fails
        checks += 1
        if not ok:
            fails += 1
            print(f"FAIL: {msg}")

    # --- signal_of
    ses = lambda **k: "Result:\n" + json.dumps({"ccr": {"id": "s1", **k}})
    ck(signal_of(ses()) == "top", "no parent is top")
    ck(signal_of(ses(parent_session_id=" ")) == "top", "a blank parent is top")
    ck(signal_of(ses(parent_session_id="s0")) == "child", "a parent makes a child")
    ck(signal_of(ses(parent_session_id="s0", origin="api")) == "child", "another origin with a parent stays a child")
    ck(signal_of(ses(parent_session_id="s0", origin=THREAD_ORIGIN)) == "top", "a project thread is read by a person")
    ck(signal_of(ses(parent_session_id=5)) == "unreadable", "an odd parent")
    for bad in (None, "", "no json", "{bad}", "[1]", json.dumps({"ccr": 1}), json.dumps({"ccr": {"id": 5}}), json.dumps({"ccr": {"id": ""}}),
                json.dumps({"ccr": {"origin": THREAD_ORIGIN}})):
        ck(signal_of(bad) == "unreadable", f"unreadable session: {bad!r}")

    # --- next_owner / abandoned
    ck(next_owner("Done.\n**Next owner:** this session, on the merge event.") == "this session, on the merge event", "bold owner line")
    ck(next_owner("- next owner - WORK-12") == "WORK-12", "bullet, lower case, dash")
    ck(next_owner("> **NEEDS YOU:** approve PR 7") == "approve PR 7", "a NEEDS YOU line names the operator")
    ck(next_owner("Nothing needs you: all done") is None and next_owner("The next owner is me") is None, "prose is not the line")
    ck(all(next_owner(f"Next owner: {w}") is None for w in ("none", "TBD", "?", "N/A.", "me", "")), "a placeholder names nobody")
    for w in ("nothing", "Nothing.", "**nothing**", "nothing right now", "nothing, all done", "none for now", "nobody yet", "no one",
              "no-one", "no action needed", "not needed", "nil", "n/a for now", "TBD later"):
        ck(next_owner(f"Done.\nNEEDS YOU: {w}") is None, f"names nobody: {w!r}")
    for w in ("this session, on the merge event; nothing needed from you", "Nonesuch desk", "Nils, on Monday", "approve PR 7, nothing else"):
        ck(next_owner(f"NEEDS YOU: {w}") == w, f"still an owner: {w!r}")
    ck(next_owner("NEEDS YOU: nothing\nNext owner: this session") == "this session", "a real line after an empty one counts")
    ck(next_owner("Next owner: TBD\nNext owner: Ann") == "Ann", "a placeholder does not hide a later real line")
    ck(next_owner("Next owner: Ann") == "Ann", "three letters are enough")
    ck(abandoned("ABANDONED BY OPERATOR\n> drop it"), "abandon marker plus quote")
    ck(abandoned("**Abandoned by operator** 12-25\n> yes"), "marked-up marker, three-letter quote")
    ck(not abandoned("ABANDONED BY OPERATOR\ndrop it") and not abandoned("> drop it"), "both halves are needed")
    ck(not abandoned("ABANDONED BY OPERATOR\n> **no**"), "a two-letter quote is not a quote")

    # --- transcripts
    n = [0]

    def call(name: str, inp: dict, result: object) -> list[dict]:
        n[0] += 1
        return [{"type": "assistant", "timestamp": f"2026-12-25T10:{n[0]:02d}:00Z",
                 "message": {"content": [{"type": "tool_use", "id": f"t{n[0]}", "name": name, "input": inp}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{n[0]}", "content": result}]}}]

    P = "mcp__hearthbot__"
    ask = lambda t="go", **k: [{"type": "user", "message": {"content": t}, **k}]
    say = lambda t: [{"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}}]
    post = lambda t, i: call(P + "post_message", {"text": t}, [{"type": "text", "text": json.dumps({"message_id": i})}])
    edit = lambda t, i, r=None: call(P + "edit_message", {"text": t, "message_id": i}, r or json.dumps({"message_id": i}))
    card = lambda r='{"message_id":"c1"}': call(P + "request_decision", {"question": "Go?"}, r)
    quiet = lambda: call(P + "no_reply_needed", {}, "Acknowledged")
    sub = lambda k, ok="Subscribed to activity on {}.": call("mcp__claude-code-remote__subscribe_pr_activity", {}, ok.format(k))
    gh = "mcp__github__"

    # --- standing
    ck(standing(ask() + say("one") + say("two")) == ("two", False), "a terminal session: the last text")
    ck(standing(ask() + post("A", "m1") + say("trailing")) == ("A", False), "a thread: the posted message, not plain text")
    ck(standing(ask() + post("A", "m1") + ask() + quiet()) == ("A", False), "a silent turn leaves the earlier reply standing")
    ck(standing(ask() + post("A", "m1") + post("B", "m2")) == ("B", False), "the newest post wins")
    ck(standing(post("A", "m1") + edit("A2", "m1")) == ("A2", False), "an edit of the newest message counts")
    ck(standing(post("A", "m1") + post("B", "m2") + edit("A2", "m1")) == ("B", False), "an edit of an older message does not")
    ck(standing(post("A", "m1") + edit("A2", "m1", "refused")) == ("A", False), "a refused edit does not")
    ck(standing(post("A", "m1") + call(P + "post_message", {"text": "B"}, "denied")) == ("A", False), "a refused post never reached anyone")
    ck(standing(ask() + quiet()) == ("", False), "a thread with no post has no reply")
    ck(standing(post("A", "m1") + card()) == ("A", True), "a decision card is in front of the operator")
    ck(standing(card("refused") + post("A", "m1"))[1] is False and standing(post("A", "m1") + card("refused"))[1] is False, "a refused card is not")
    ck(standing(card() + post("A", "m1")) == ("A", False), "a later post replaces the card")
    ck(standing(card() + edit("x", "m0"))[1] is True, "an edit does not take the card away")
    ck(standing(card() + ask('<wake reason="decision-chosen">'))[1] is False, "an answered card no longer waits")
    ck(standing(card() + ask("<wake>other</wake>"))[1] is True, "another wake leaves the card waiting")
    ck(standing(card() + call(P + "close_decision", {}, "ok"))[1] is False, "a closed card no longer waits")
    ck(_flat([{"text": "a"}, "junk", {"text": None}, {"text": "b"}]) == "a\n\nb" and _flat(None) == "", "result text")

    # --- session_prs
    ck(session_prs(sub("o/r#1") + sub("o/r#2") + sub("o/r#1")) == ["pr:o/r#1", "pr:o/r#2"], "subscribed PRs, once each, in order")
    ck(session_prs(sub("o/r#1", "Failed: {} not found") + sub("o/r#2", "Subscribed to activity on {}. Another session is already watching")) == [],
       "a refused or shared subscription is not this session's")
    made = call(gh + "create_pull_request", {}, "https://github.com/o/r/pull/3")
    ck(session_prs(made) == ["pr:o/r#3"] and session_prs(made + sub("o/r#3")) == ["pr:o/r#3"], "connector create, then subscribed")
    ck(session_prs(call(gh + "create_pull_request", {}, "422 failed")) == [], "a failed create")
    ck(session_prs(call("Bash", {"command": "gh api"}, "https://github.com/o/r/pull/3")) == [], "a PR link in other output is not a PR it took on")
    one = sub("o/r#1") + sub("o/r#2")
    ids = {"owner": "o", "repo": "r", "pullNumber": 1}
    ck(session_prs(one + call(gh + "merge_pull_request", ids, "merged")) == ["pr:o/r#2"], "its own merge")
    ck(session_prs(one + call(gh + "merge_pull_request", {**ids, "pull_number": 9}, "not mergeable")) == ["pr:o/r#1", "pr:o/r#2"], "a refused merge")
    ck(session_prs(one + call(gh + "update_pull_request", {**ids, "state": "closed"}, "ok")) == ["pr:o/r#2"], "its own close")
    ck(session_prs(one + call(gh + "update_pull_request", {**ids, "title": "x"}, "ok")) == ["pr:o/r#1", "pr:o/r#2"], "an ordinary update")
    ck(session_prs(one + call("mcp__x__unsubscribe_pr_activity", {"owner": "o", "repo": "r", "pull_number": 1}, "ok")) == ["pr:o/r#2"], "handed off")
    drop = call("mcp__x__unsubscribe_pr_activity", ids, "ok")
    ck(session_prs(one + drop + sub("o/r#1")) == ["pr:o/r#2", "pr:o/r#1"], "subscribed again after a hand-off: taken on again")
    ck(session_prs(one + drop + sub("o/r#1", "Failed: {} not found")) == ["pr:o/r#2"], "a refused re-subscribe takes nothing on")
    ck(session_prs(one + drop + sub("o/r#1") + drop) == ["pr:o/r#2"], "the newest word wins: handed off again")
    done = '{"outcome":"merged","pr":"o/r#2"}'
    ck(session_prs(one + call("ReadNotifications", {}, done)) == ["pr:o/r#1"], "a merge event read as a notification")
    ck(session_prs(one + ask(done.replace("merged", "closed"))) == ["pr:o/r#1"], "a close event that arrives as a prompt")
    shut = ask(done.replace("merged", "closed"))
    ck(session_prs(one + shut + sub("o/r#2")) == ["pr:o/r#1", "pr:o/r#2"], "reopened and subscribed again after a close event")
    ck(session_prs(one + say(done)) == ["pr:o/r#1", "pr:o/r#2"], "the session's own words merge nothing")
    ck(session_prs(one + ask(done, isSidechain=True)) == ["pr:o/r#1", "pr:o/r#2"], "a subagent's prompt merges nothing")
    odd = [{"type": "assistant", "message": {"content": [{"type": "tool_result", "tool_use_id": "zz", "content": done}]}}]
    ck(session_prs(one + odd) == ["pr:o/r#1", "pr:o/r#2"], "a result block on an assistant row is not a result")

    # --- decide
    K, TOP = "pr:o/r#1", ses()
    left = ask() + sub("o/r#1") + say("Done.")
    q = lambda rows, mode="enforce", **k: decide({"transcript_rows": rows, "blocks": 0, **k}, mode)
    ck(q(left, "off")["verdict"] == "OFF" and q(left, None)["reason"] == "owner-rule.json unreadable", "mode off, mode unreadable")
    ck(q([])["reason"] == "no transcript" and q([])["verdict"] == "NOT CHECKED", "no transcript")
    ck(q(ask() + say("hi"))["verdict"] == "PASS", "nothing open")
    v = q(left)
    ck(v["verdict"] == "NOT CHECKED" and v["needs"] == [K] and v["block"] is None, "first question: read these and ask again")
    v = q(left, pr_states={K: "open"}, session=TOP)
    ck(v["verdict"] == "BLOCK" and "- o/r#1" in v["block"] and v["block"].startswith(OWN) and "Re-send" in v["block"], "open, unnamed: refused")
    ck("needs" not in v, "a verdict that stands asks for nothing")
    ck(q(left, pr_states={K: "closed"}, session=TOP)["verdict"] == "PASS", "closed on GitHub: not open")
    for st in ({K: None}, {}):
        v = q(left, pr_states=st, session=TOP)
        ck(v["verdict"] == "NOT CHECKED" and "GitHub did not say" in v["reason"], "live state unreadable: never a refusal")
    two = ask() + sub("o/r#1") + sub("o/r#2") + say("Done.")
    v = q(two, pr_states={K: "open", "pr:o/r#2": None}, session=TOP)
    ck(v["verdict"] == "BLOCK" and "o/r#2" not in v["block"], "only what is known to be open is listed")
    for s in (None, ses(parent_session_id="s0")):
        ck(q(left, pr_states={K: "open"}, session=s)["verdict"] == "NOT CHECKED", "a child or unreadable session is never blocked")
    v = q(left, "shadow", pr_states={K: "open"}, session=TOP)
    ck(v["verdict"] == "NOT CHECKED" and "would block" in v["shadow"] and v["block"] is None, "shadow only says so")
    ck(q(left, pr_states={K: "open"}, session=TOP, blocks=2)["verdict"] == "BLOCK", "third refusal")
    v = q(left, pr_states={K: "open"}, session=TOP, blocks=3)
    ck(v["verdict"] == "NOT CHECKED" and v["released"] is True, "released after three")
    ck(q(left, pr_states={K: "open"}, session=TOP, blocks=True)["verdict"] == "BLOCK" and _blocks({"blocks": True}) == 0 and _blocks({}) == 0, "odd block counts are zero")
    ck("next owner: Ann" in q(left + say("Next owner: Ann"))["reason"], "a named owner passes with no GitHub read")
    v = q(ask() + sub("o/r#1") + say("Done.\nNEEDS YOU: nothing"), pr_states={K: "open"}, session=TOP)
    ck(v["verdict"] == "BLOCK", "health#1287: NEEDS YOU: nothing is refused")
    v = q(ask() + sub("o/r#1") + drop + sub("o/r#1") + say("Done."), pr_states={K: "open"}, session=TOP)
    ck(v["verdict"] == "BLOCK" and "- o/r#1" in v["block"], "health#1287: a PR watched again is refused too")
    ck("abandoned" in q(left + say("ABANDONED BY OPERATOR\n> drop it"))["reason"], "abandoned passes")
    ck("decision card" in q(left + card())["reason"], "a waiting card passes")
    th = ask() + sub("o/r#1")
    ck("edit_message" in q(th + post("A", "m1"), pr_states={K: "open"}, session=TOP)["block"], "a thread with a reply: edit it")
    ck("Post one reply" in q(th + quiet(), pr_states={K: "open"}, session=TOP)["block"], "a thread with no reply yet: post one")

    # --- mode file
    import tempfile
    for body, want in (('{"mode":"shadow"}', "shadow"), ('{"mode":"loud"}', None), ("[1]", None), ("junk", None)):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write(body)
        ck(read_mode(fh.name) == want, f"mode file {body}")
        os.unlink(fh.name)
    ck(read_mode("/nonexistent.json") is None, "missing mode file")
    ck(read_mode() in MODES and "owner-rule.json" not in decide({"transcript_rows": left})["reason"], "the shipped mode file is valid and is the default")

    file_mode, globals()["read_mode"] = read_mode, lambda: "off"
    ck(decide({"transcript_rows": left})["verdict"] == "OFF", "with no mode given the mode file decides")
    globals()["read_mode"] = file_mode

    # --- replay
    past = (ask() + sub("o/r#1") + quiet() + ask("<note>") + ask("next") + post("Next owner: Ann", "m1")
            + ask("sum", isCompactSummary=True) + quiet() + ask() + call("ReadNotifications", {}, '{"outcome":"merged","pr":"o/r#1"}'))
    ck(turn_ends(past) == [5, 12, 15], "turn ends: silent end and transcript end; not a summary, not twice")
    ck(turn_ends(ask() + say("a") + ask() + say("b")) == [2, 4], "a new prompt ends the turn before it")
    ck(turn_ends(ask() + quiet() + say("late")) == [3, 4], "a silent end is an end with no prompt after it")
    out = replay(past)
    ck(len(out) == 2 and "WOULD ASK: pr:o/r#1" in out[0] and "PASS: 1 open; next owner: Ann" in out[1] and out[0].startswith("2026-12-25T10:"), "replay lines")
    ck(replay(ask() + sub("o/r#1")[1:]) == [], "nothing replayed when nothing is open")

    # --- main, started the way the mod starts it
    import subprocess
    me = [sys.executable, "-I", os.path.abspath(__file__)]
    run = lambda *a, **k: subprocess.run([*me, *a], capture_output=True, text=True, timeout=20, **k)
    with tempfile.TemporaryDirectory() as d:
        tp = os.path.join(d, "t.jsonl")
        with open(tp, "w") as fh:
            fh.write("\n".join(json.dumps(r) for r in left))
        r = run(input=json.dumps({"transcript_path": tp, "blocks": 0}))
        ck(r.returncode == 0 and json.loads(r.stdout)["needs"] == [K], "main answers one question on stdin")
        r = run("--replay", tp, input="")
        ck("WOULD ASK: pr:o/r#1" in r.stdout and "turn ends: 1; with an open pull request: 1; " in r.stdout
           and r.stdout.strip().endswith("still open: 1"), "main replays a transcript")
        for args in (["--replay"], ["--other", tp]):
            ck(run(*args, input="").returncode == 1, "anything else on the command line is not a replay")
    for bad in ("", "[1]", "{x", '{"calls": []}', '"blocks"'):
        r = run(input=bad)
        ck(r.returncode == 1 and r.stdout == "" and OWN in r.stderr, f"not a payload, fails open and visible: {bad!r}")

    print(f"idle-backstop-guard selftest: {checks - fails}/{checks} checks passed")
    return 1 if fails else 0


# The two survivors on this line cannot be killed from inside: the selftest itself is started by this line.
if __name__ == "__main__":
    raise SystemExit(main())

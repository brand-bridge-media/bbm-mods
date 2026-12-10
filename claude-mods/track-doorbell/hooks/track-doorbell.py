#!/usr/bin/env python3
"""Doorbell for the cross-track request board (LC-2257).

WHAT IT DOES. The board (public.track_requests, migration 20261119142318) records a
question from one track to another, but a database row cannot wake a Claude session:
only another session's send_message can. So the board's functions return WHO to ring,
and this mod makes sure the session that holds that answer actually rings:

  * PostToolUse on execute_sql. When the result carries a doorbell, either a `ring`
    ({kind: session, session_id, message}, from ask_track / follow_up / rule_on_request)
    or a `ring_back` ({session_id, message}, from respond), it tells the session to send
    that message to that session now, then report it with mark_delivered. A `ring` of
    kind worker needs nothing (track_requests_tick starts the workflow). A
    `tell_operator` (follow_up past the response cap) is passed on as a NEEDS YOU.
  * Stop. Blocks the turn's end ONCE when this turn produced a session doorbell and no
    send_message to that session followed it. A ring nobody sends is the exact failure
    the board exists to remove (LC-1991: the desk answered, the asker never learned it).

WHY A MOD. The rule "message the other session after you ask" lived in a procedure doc
and was followed when remembered. Only the transcript knows whether the message went.

WHY IT CANNOT LOOP. Once this hook has blocked, its own callout (TAG) is in the turn's feedback
row and it passes. `stop_hook_active` is NOT trusted as "I already fired" (LC-1974): Claude Code
sets it after a block from ANY Stop hook, so another mod's block made this check skip itself. A session that cannot reach the other one (it ended) calls
mark_delivered(id, false, why) and the board's overdue clock takes over.

A RING STOPS AT THE PROJECT WALL (LC-2278, measured 2026-11-19). A Claude project thread
can wake sessions in its own project, or in no project, but every wake aimed at a session
in ANOTHER project (send_message, create_trigger, fire_trigger) returns "the requested
resource was not found". The address is not wrong and retrying never helps. So every note
says what to do then: record it with mark_delivered(id, false, CROSS_PROJECT_NOTE) and rely
on the other side's own scheduled board sweep, which is how desks and askers in other
projects find their work. The attempted send still satisfies the Stop check.

A DESK WITH A DOORBELL NEEDS NO RING (LC-2378). Since LC-2326 the board itself rings each desk's
project through that desk's doorbell task, and the asking desk's on an answer. For those desks the
board returns `{kind: doorbell, track, message}` with no session_id: nothing to send, nothing to
mark (the ring log v_track_desk_rings records each doorbell and its HTTP result). This mod then only tells the session
to give the user that one line. Before this, the session tried a send_message that always failed
across projects, and its "inactive, next board sweep" wording reached the operator on request #147
while the doorbell had already rung and the desk had claimed it.

Fails open: unreadable input prints nothing and exits 1 (visible, never blocking).

Self-test: python3 track-doorbell.py --selftest
"""
from __future__ import annotations

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import transcript_reader as tr  # noqa: E402

TAG = "[mod:track-doorbell]"
SQL_TOOL = re.compile(r"__execute_sql$")
SEND_TOOL = re.compile(r"(__send_message|^SendMessage)$")
# The board's doorbell objects are flat JSON (no nested braces), so one brace-to-brace
# match per object is exact. "ring" and "ring_back" are told apart by the key before it.
DOORBELL = re.compile(r'"(ring|ring_back)"\s*:\s*(\{[^{}]*\})')
TELL_OPERATOR = re.compile(r'"tell_operator"\s*:\s*"((?:[^"\\]|\\.)*)"')
REQUEST_NO = re.compile(r"request #(\d+)", re.IGNORECASE)
# LC-2278: the one agreed wording, so the board shows the same note for every cross-project ring.
# No apostrophe in it: it is pasted inside a single-quoted SQL literal.
CROSS_PROJECT_NOTE = "cross-project: send_message not found (platform limit); picked up by the other side on its board sweep"
CROSS_PROJECT_HINT = (
    "If the send fails with \"not found\", that session is in another Claude project: the platform blocks "
    "wakes across projects (LC-2278). Do not retry and do not re-register; run "
    "`select public.mark_delivered({rid}, false, '" + CROSS_PROJECT_NOTE + "');` and tell the user the other "
    "side picks it up on its own scheduled board sweep (a desk's claim clock is 30 minutes).")


def _text(resp) -> str:
    if isinstance(resp, str):
        text = resp
    else:
        try:
            text = json.dumps(resp, default=str)
        except (TypeError, ValueError):
            return ""
    # execute_sql results arrive JSON-in-a-string, sometimes escaped twice.
    for _ in range(3):
        if '\\"' not in text:
            break
        text = text.replace('\\"', '"')
    return text


def doorbells(resp) -> tuple[list[dict], list[str], list[dict]]:
    """(session doorbells, operator notes, board doorbells) found in one execute_sql result.

    A session doorbell is {request_id, session_id, message, kind: ring|ring_back}: the session must send it.
    A board doorbell is {track, message}: the board already rang that desk (LC-2378); only the line is relayed.
    """
    text = _text(resp)
    found, seen, rung = [], set(), []
    for kind, raw in DOORBELL.findall(text):
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if obj.get("kind") == "doorbell":
            item = {"track": str(obj.get("track") or "the other desk"), "message": str(obj.get("message") or "")}
            if item not in rung:
                rung.append(item)
            continue
        sid = obj.get("session_id")
        if not isinstance(sid, str) or not sid.strip():
            continue  # a worker desk: the tick starts its workflow, nobody rings
        msg = str(obj.get("message") or "")
        m = REQUEST_NO.search(msg)
        key = (sid, msg)
        if key in seen:
            continue
        seen.add(key)
        found.append({"kind": kind, "session_id": sid, "message": msg,
                      "request_id": m.group(1) if m else None})
    notes = [n.replace('\\n', ' ') for n in TELL_OPERATOR.findall(text)]
    return found, notes, rung


def post_tool_note(payload: dict) -> str | None:
    if not SQL_TOOL.search(str(payload.get("tool_name") or "")):
        return None
    bells, notes, rung = doorbells(payload.get("tool_response"))
    if not bells and not notes and not rung:
        return None
    lines = []
    for d in rung:
        line = d["message"] or f"the {d['track']} doorbell rings them within minutes."
        lines.append(
            f"{TAG} Delivered by the {d['track']} doorbell: no send_message and no mark_delivered needed "
            "(the board's ring log records the doorbell and its result). Tell the user only this, word for word: "
            f"\"{line}\" Do not say the other side is inactive, unreachable or waiting for a board sweep.")
    for b in bells:
        rid = b["request_id"] or "<request id>"
        lines.append(
            f"{TAG} Ring now: send_message to session `{b['session_id']}` with this message: "
            f"\"{b['message']}\". Then run `select public.mark_delivered({rid}, true);` "
            f"(or `mark_delivered({rid}, false, '<why>')` if that session cannot be reached). "
            "The turn will not end until the message is sent. " + CROSS_PROJECT_HINT.format(rid=rid))
    for n in notes:
        lines.append(f"{TAG} {n} Open the reply with `NEEDS YOU:`.")
    return "\n".join(lines)


def _prompt_text(row: dict) -> str:
    return " ".join(b.get("text") or "" for b in tr._blocks(row) if b.get("type") == "text")


FEEDBACK_PREFIXES = ("Stop hook feedback:", "[mod:")


def _is_feedback(row: dict) -> bool:
    """A prompt-type row that is a Stop hook's block feedback (any mod's), not something a person typed."""
    # Anchored, not a substring (LC-1974 review): a person who quotes a callout or says "Stop hook"
    # mid-sentence typed a real prompt, and that must end the walk rather than extend it.
    return _prompt_text(row).lstrip().startswith(FEEDBACK_PREFIXES)


def own_block_this_turn(rows: list[dict], mark: str) -> bool:
    """True when THIS hook already sent the turn back (LC-1974): its callout `mark` is in a feedback row
    after the last real prompt. Other mods' feedback rows are walked past, so their blocks neither
    suppress nor re-arm this check; a real prompt ends the walk."""
    for r in reversed(rows):
        if not tr._is_prompt(r):
            continue
        if not _is_feedback(r):
            return False  # a real prompt ends the walk, even one that quotes our callout
        if mark in _prompt_text(r):
            return True
    return False


def _turn_rows(rows: list[dict]) -> list[dict]:
    """Rows since the last REAL prompt: a mod's block feedback is not a new turn, or the ring it hid would be forgotten."""
    last = max((i for i, r in enumerate(rows) if tr._is_prompt(r) and not _is_feedback(r)), default=-1)
    return rows[last + 1:]


def unsent(rows: list[dict]) -> list[dict]:
    """Session doorbells raised this turn with no send_message to that session after them."""
    pending: dict[str, dict] = {}
    for name, inp, result in tr.tool_calls_with_results(_turn_rows(rows)):
        if SQL_TOOL.search(name):
            for b in doorbells(result)[0]:
                pending[b["session_id"]] = b
        elif SEND_TOOL.search(name):
            target = inp.get("session_id") or inp.get("to") or ""
            pending.pop(str(target), None)
    return list(pending.values())


def stop_reason(payload: dict) -> str | None:
    rows = tr.rows_for(payload)
    if own_block_this_turn(rows, TAG):
        return None
    missing = unsent(rows)
    if not missing:
        return None
    parts = [f"`{b['session_id']}` (request #{b['request_id'] or '?'})" for b in missing]
    return (f"{TAG} This turn rang the request board but never messaged {', '.join(parts)}. "
            "A row cannot wake a session: send_message the doorbell text to it now, then "
            "mark_delivered. If it cannot be reached, call mark_delivered(<id>, false, '<why>') "
            "and say so in the reply. " + CROSS_PROJECT_HINT.format(rid="<id>"))


def evaluate(payload: dict) -> tuple[str, str] | None:
    event = payload.get("hook_event_name") or ""
    if event == "PostToolUse":
        note = post_tool_note(payload)
        return ("context", note) if note else None
    if event == "Stop" or "stop_hook_active" in payload:
        reason = stop_reason(payload)
        return ("block", reason) if reason else None
    return None


# ---------------------------------------------------------------------------
def _selftest() -> int:
    checks = fails = 0

    def ck(cond, label: str) -> None:
        nonlocal checks, fails
        checks += 1
        if not cond:
            fails += 1
            sys.stderr.write(f"  FAIL: {label}\n")

    ask = [{"ask_track": {"request_id": 7, "status": "open", "ring": {
        "kind": "session", "session_id": "session_DESK",
        "message": "Cross-track request #7 for ci-speed (speed-review, turn 1): read it"}}}]
    worker = [{"ask_track": {"request_id": 8, "ring": {
        "kind": "worker", "workflow": "x.yml", "message": "No message needed"}}}]
    back = [{"respond": {"request_id": 7, "ring_back": {
        "session_id": "session_ASKER", "message": "Cross-track request #7 to ci-speed has response 1 of 3."}}}]
    paused = [{"follow_up": {"request_id": 7, "status": "paused",
                             "tell_operator": "Post a NEEDS YOU: cross-track request #7 reached its limit."}}]
    sql = "mcp__Supabase__execute_sql"

    # -- doorbells() on every shape the MCP returns ----------------------------
    b, n, _ = doorbells(ask)
    ck(len(b) == 1 and b[0]["session_id"] == "session_DESK" and b[0]["request_id"] == "7"
       and b[0]["kind"] == "ring", "ask_track ring found with its request id")
    ck(doorbells(json.dumps(ask))[0] == b, "string result read")
    wrapped = ("Below is the result <untrusted-data>" + json.dumps(json.dumps(ask)) + "</untrusted-data>")
    ck(doorbells(wrapped)[0] == b, "escaped, wrapped result read")
    ck(doorbells(worker) == ([], [], []), "a worker ring needs no message")
    ck(doorbells(back)[0][0]["kind"] == "ring_back" and doorbells(back)[0][0]["session_id"] == "session_ASKER",
       "respond ring_back found")
    ck(doorbells(paused)[1] and "NEEDS YOU" in doorbells(paused)[1][0], "tell_operator found")
    ck(doorbells([{"ring": {"kind": "session", "session_id": ""}}]) == ([], [], []), "empty session id ignored")
    ck(doorbells("[]") == ([], [], []) and doorbells({"o": object()}) == ([], [], []), "nothing / unserialisable -> silent")
    ck(len(doorbells(ask + ask)[0]) == 1, "the same doorbell twice is one")

    # -- LC-2378: a desk with a doorbell --------------------------------------
    line = "Posted as request #147 for tools-services; their doorbell rings them within minutes."
    door = [{"ask_track": {"request_id": 147, "status": "open", "ring": {
        "kind": "doorbell", "track": "tools-services", "message": line}}}]
    door_back = [{"respond": {"request_id": 147, "ring_back": {
        "kind": "doorbell", "track": "incidents",
        "message": "Request #147 is answered; the incidents doorbell rings them within minutes."}}}]
    b, n, rung = doorbells(door)
    ck(b == [] and n == [] and rung == [{"track": "tools-services", "message": line}],
       "doorbell ring: nothing to send, one line to relay (LC-2378)")
    ck(doorbells(json.dumps(json.dumps(door)))[2] == rung, "doorbell ring read from an escaped result")
    ck(doorbells(door_back)[0] == [] and doorbells(door_back)[2][0]["track"] == "incidents",
       "doorbell ring_back: nothing to send (LC-2378)")
    # -- PostToolUse ------------------------------------------------------------
    r = evaluate({"hook_event_name": "PostToolUse", "tool_name": sql, "tool_response": ask})
    ck(r and r[0] == "context" and "session_DESK" in r[1] and "mark_delivered(7, true)" in r[1]
       and r[1].startswith(TAG), "ring -> send + mark_delivered instruction")
    ck(r and "another Claude project" in r[1] and "mark_delivered(7, false, '" + CROSS_PROJECT_NOTE + "')" in r[1],
       "ring note carries the cross-project fallback with this request's id (LC-2278)")
    ck("'" not in CROSS_PROJECT_NOTE, "the note is safe inside a single-quoted SQL literal (LC-2278)")
    r = evaluate({"hook_event_name": "PostToolUse", "tool_name": sql, "tool_response": door})
    ck(r and r[0] == "context" and r[1].startswith(TAG) and f'"{line}"' in r[1],
       "doorbell -> relay the one line word for word (LC-2378)")
    ck(r and "Ring now" not in r[1] and "send_message to session" not in r[1]
       and "mark_delivered(" not in r[1] and CROSS_PROJECT_NOTE not in r[1],
       "doorbell -> no ring demand, no failed-delivery note (LC-2378)")
    ck(r and "Do not say the other side is inactive, unreachable or waiting for a board sweep." in r[1],
       "doorbell -> forbids the inactive / board-sweep wording that confused the operator (LC-2378)")
    r = evaluate({"hook_event_name": "PostToolUse", "tool_name": sql, "tool_response": ask})
    ck(r and "Ring now" in r[1] and "Delivered by" not in r[1],
       "a desk with no doorbell still gets the ring demand (LC-2378 valid case)")
    r = evaluate({"hook_event_name": "PostToolUse", "tool_name": sql, "tool_response": paused})
    ck(r and "NEEDS YOU" in r[1], "pause -> NEEDS YOU note")
    ck(evaluate({"hook_event_name": "PostToolUse", "tool_name": "mcp__x__list_tables",
                 "tool_response": ask}) is None, "other tools untouched")
    ck(evaluate({"hook_event_name": "PostToolUse", "tool_name": sql, "tool_response": worker}) is None,
       "worker ring silent")

    # -- Stop ---------------------------------------------------------------------
    def a(i, name, inp):
        return {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": i, "name": name, "input": inp}]}}

    def u(i, res):
        return {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": i, "content": json.dumps(res)}]}}

    prompt = {"type": "user", "message": {"content": "do the thing"}}
    send = "mcp__claude-code-remote__send_message"
    rang = [prompt, a("1", sql, {"query": "select ask_track(...)"}), u("1", ask)]
    r = evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_rows": rang})
    ck(r and r[0] == "block" and "session_DESK" in r[1] and "#7" in r[1], "unsent ring blocks")
    ck(r and CROSS_PROJECT_NOTE in r[1], "block reason carries the cross-project fallback (LC-2278)")
    failed = rang + [a("2", send, {"session_id": "session_DESK", "message": "..."}),
                     u("2", "failed to send message: the requested resource was not found")]
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_rows": failed}) is None,
       "a send that failed across projects still counts as rung (LC-2278)")
    sent = rang + [a("2", send, {"session_id": "session_DESK", "message": "..."}), u("2", "ok")]
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_rows": sent}) is None,
       "sent ring passes")
    other = rang + [a("2", send, {"session_id": "session_OTHER", "message": "..."}), u("2", "ok")]
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_rows": other}),
       "a message to the wrong session still blocks")
    # LC-1974: only the hook's OWN callout in the turn suppresses it, never stop_hook_active.
    other = {"type": "user", "message": {"content": "Stop hook feedback: [mod:where-we-stand] states a status with no card"}}
    own = {"type": "user", "message": {"content": f"Stop hook feedback: {TAG} This turn rang the request board"}}
    r = evaluate({"hook_event_name": "Stop", "stop_hook_active": True, "transcript_rows": rang + [other]})
    ck(r and r[0] == "block" and "session_DESK" in r[1],
       "the bug: stop_hook_active=true after ANOTHER mod's block still checks (ring seen through the feedback row)")
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": True, "transcript_rows": rang + [own]}) is None,
       "the valid case: our own block already in the turn -> no loop")
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": True, "transcript_rows": rang + [own, other]}) is None,
       "another mod's block after ours does not re-arm us")
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": True, "transcript_rows": rang + [own] + [
        {"type": "user", "message": {"content": "next question"}}]}) is None,
       "a fresh real prompt after our old block: that turn rang nothing, so no block")
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_rows": [own] + rang}) is not None,
       "our old block in an earlier turn does not suppress a new ring")
    # Realistic shape: the model answers between feedback rows. Walk past assistant rows and other mods' rows.
    asst = {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}}
    for label, tail, passes in (
        ("assistant rows between feedback rows are walked past (own then other)", [own, asst, other, asst], True),
        ("assistant rows between feedback rows are walked past (other then own)", [other, asst, own, asst], True),
        ("another mod's block alone (with the model's reply after it) still checks", [other, asst], False),
    ):
        r = evaluate({"hook_event_name": "Stop", "stop_hook_active": True, "transcript_rows": rang + tail})
        ck((r is None) == passes, label)
    bare = {"type": "user", "message": {"content": "Stop hook feedback: nothing from a mod, no callout"}}
    modonly = {"type": "user", "message": {"content": "[mod:other] callout without the harness words"}}
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": True, "transcript_rows": rang + [own, bare]}) is None,
       "feedback recognised by the harness words alone")
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": True, "transcript_rows": rang + [own, modonly]}) is None,
       "feedback recognised by a mod callout alone")
    ck(own_block_this_turn([own, bare], TAG) and own_block_this_turn([own, modonly], TAG),
       "own marker found behind a feedback row recognised by either signal")
    _ut = lambda t: {"type": "user", "message": {"content": t}}
    # LC-1974 review: feedback is recognised only by an anchored prefix, so a person who mentions a hook
    # or quotes a callout typed a real prompt; it ends the walk and never counts as this hook's own block.
    ck(not own_block_this_turn([own, _ut("Why did Stop hook feedback appear?")], TAG),
       "a real prompt that mentions 'Stop hook' mid-sentence ends the walk")
    ck(not own_block_this_turn([_ut(f"what does {TAG} mean?")], TAG),
       "a real prompt quoting this hook's callout is not its block")
    ck(not own_block_this_turn([own, _ut("see the [mod:x] note above")], TAG),
       "a real prompt with a mid-sentence callout ends the walk")
    ck(_is_feedback(bare) and _is_feedback(modonly) and not _is_feedback(prompt), "feedback signals are each sufficient; a real prompt is not feedback")
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": True, "transcript_rows": rang[1:] + [other]}) is not None,
       "no real prompt anywhere and no own marker: still checks")
    old = rang + [prompt]
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_rows": old}) is None,
       "a ring from an earlier turn is not this turn's")
    w = [prompt, a("1", sql, {}), u("1", worker)]
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_rows": w}) is None,
       "a worker ring never blocks")
    back_rows = [prompt, a("1", sql, {}), u("1", back),
                 a("2", "SendMessage", {"to": "session_ASKER", "message": "..."}), u("2", "ok")]
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_rows": back_rows}) is None,
       "ring_back sent via SendMessage passes")
    dr = [prompt, a("1", sql, {}), u("1", door), a("2", sql, {}), u("2", door_back)]
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_rows": dr}) is None,
       "doorbell rings never block the stop (LC-2378)")
    mixed = [prompt, a("1", sql, {}), u("1", door + ask)]
    r = evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_rows": mixed})
    ck(r and "session_DESK" in r[1] and "tools-services" not in r[1],
       "a session ring beside a doorbell ring still blocks, for the session one only (LC-2378)")
    ck(evaluate({"hook_event_name": "Stop", "stop_hook_active": False}) is None, "no transcript -> pass")
    ck(evaluate({}) is None, "unknown event silent")

    # -- main() -------------------------------------------------------------------
    import subprocess
    run = lambda s: subprocess.run([sys.executable, os.path.abspath(__file__)], input=s,  # noqa: E731
                                   capture_output=True, text=True)
    p = run(json.dumps({"hook_event_name": "PostToolUse", "tool_name": sql, "tool_response": ask}))
    out = json.loads(p.stdout)["hookSpecificOutput"]
    ck(p.returncode == 0 and out["hookEventName"] == "PostToolUse" and TAG in out["additionalContext"],
       "main(): PostToolUse emits additionalContext")
    p = run(json.dumps({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_rows": rang}))
    ck(p.returncode == 0 and json.loads(p.stdout)["decision"] == "block", "main(): Stop emits decision=block")
    p = run("{x")
    ck(p.returncode == 1 and p.stdout == "", "main(): junk fails open and visible")

    print(f"track-doorbell selftest: {checks - fails}/{checks} checks passed")
    return 1 if fails else 0


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        r = evaluate(payload if isinstance(payload, dict) else {})
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"track-doorbell: could not evaluate ({e}).\n")
        return 1
    if r and r[0] == "context":
        json.dump({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": r[1]}}, sys.stdout)
        sys.stdout.write("\n")
    elif r and r[0] == "block":
        json.dump({"decision": "block", "reason": r[1]}, sys.stdout)
        sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

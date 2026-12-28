#!/usr/bin/env python3
"""thread-reminder-guard: a thread that sleeps until a later day must show it (bbm-work #3154).

WHY. The operator's rule: when a thread's work waits on a future date, it schedules its own wake-up
(send_later) AND sets the visible thread reminder (set_thread_reminder), because a scheduled wake-up
does not show anywhere in the thread. Sessions did the first and skipped the second: on 2026-12-25
eight threads of one project had a wake-up and no reminder, with the written rule in context each time.

WHAT IT DECIDES. A MISS when all hold:
  1. this session is a project thread (the project's thread list names it) and the thread is not resolved;
  2. it has a pending one-shot wake-up of its own more than LONG_MS (12 h) away, and none sooner: a
     sooner one means the thread is still at work, and the turn that one wakes is judged again;
  3. no thread reminder for this thread is still ahead;
  4. the thread is not waiting on the operator (an open decision card, or a last reply that asks):
     "Reminder set" would hide the ask.

WHERE THE STATE COMES FROM. The server, not this session's memory: list_triggers returns both the
session's wake-ups and the reminders (a reminder is stored as a scheduled task bound to the COORDINATOR,
whose prompt starts "Thread <id> was set aside"; read live 2026-12-25). So a compaction, a container
restart, a cancelled reminder (days: 0) and a reminder the coordinator set from outside all read right.

WHAT IT SAYS. On the scheduling call (event "advise"): advice, in every mode. At the end of a turn
(event "stop"): shadow logs one would-block row per wake-up and the turn ends; enforce refuses once per
wake-up, and the next try goes through, so a wrong verdict can never trap a session.

WHERE THE TURN ENDS. A project thread ends a silent turn with hearthbot's no_reply_needed, and after that call
a Stop hook's block is ignored (measured live 2026-12-25, twice). So the mod asks this check at that call too,
and in enforce refuses the call itself; a turn ended by a posted reply is judged at Stop.

Verdicts: PASS | MISS | NOT CHECKED (a source could not be read; never a block, never a pass).
Input (stdin JSON): event, now_ms, session, threads, triggers (list of page texts), triggers_more (bool),
seen (keys already judged), transcript_path. Output: {verdict, reason, key, block, advice}.
Fails open. Self-test: python3 thread-reminder-guard.py --selftest
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)  # ratchet-ok: WORK-3154 `python3 -I` does not add the script directory
import guard_log as gl  # noqa: E402
import transcript_reader as tr  # noqa: E402

SHIP = gl.send  # the selftest swaps in a recorder

MOD = "thread-reminder-guard"
TAG = f"[mod:{MOD}]"
HOUR = 3_600_000
LONG_MS = 12 * HOUR
MAX_DAYS = 30  # set_thread_reminder's own limit
PROJECT_ORIGIN = "claude-in-hearth"
MODES = ("off", "shadow", "enforce")


def read_cfg(path: str = os.path.join(HERE, "mode.json")) -> dict:
    """{mode, review_by}; an unreadable or unknown mode is shadow, never enforce."""
    try:
        with open(path, encoding="utf-8") as fh:
            v = json.load(fh)
        mode, review = v.get("mode"), v.get("review_by")
    except (OSError, ValueError, AttributeError):
        mode, review = None, None
    return {"mode": mode if mode in MODES else "shadow", "review_by": str(review or "")}


def json_in(text: object) -> dict | None:
    """The JSON object inside a tool reply that may carry a wrapper or a trailing note."""
    if not isinstance(text, str):
        return None
    try:
        v = json.loads(text[text.find("{"):text.rfind("}") + 1])
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def bare(sid: object) -> str:
    """One session has two spellings: session_X (scheduled tasks) and cse_X (thread list)."""
    return re.sub(r"^(session|cse)_", "", sid) if isinstance(sid, str) else ""


def parse_ts(s: object) -> int | None:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return int(d.timestamp() * 1000) if d.tzinfo else None
    except (ValueError, OverflowError):
        return None


def me(session: object) -> tuple[str, str]:
    """(bare session id, origin) from get_session, or ('', '')."""
    ccr = (json_in(session) or {}).get("ccr")
    return (bare(ccr.get("id")), str(ccr.get("origin") or "")) if isinstance(ccr, dict) else ("", "")


def my_thread(threads: object, sid: str) -> dict | None:
    """This session's row in the project's thread list; {} when the list has no such row; None if unreadable."""
    rows = (json_in(threads) or {}).get("sessions")
    if not isinstance(rows, list):
        return None
    return next((r for r in rows if isinstance(r, dict) and bare(r.get("session_id")) == sid and r.get("thread_id")), {})


def pending(triggers: object, now_ms: int) -> list[tuple[int, dict]] | None:
    """(fire time, task) for every enabled one-shot still ahead; None when a page cannot be read."""
    if not isinstance(triggers, list) or not triggers:
        return None
    out = []
    for page in triggers:
        rows = (json_in(page) or {}).get("data")
        if not isinstance(rows, list):
            return None
        for t in rows:
            if not isinstance(t, dict) or t.get("enabled") is not True or t.get("cron_expression"):
                continue
            fire = parse_ts(t.get("next_run_at") or t.get("run_once_at"))
            if fire is not None and fire > now_ms:
                out.append((fire, t))
    return out


def reminder_for(tasks: list[tuple[int, dict]], thread_id: str, sid: str) -> int | None:
    """When this thread's visible reminder is due, or None. It is bound to the coordinator, never to this session."""
    due = []
    for fire, t in tasks:
        if bare(t.get("persistent_session_id")) == sid:
            continue  # a wake-up of its own, whatever its text says
        state = t.get("derived_state")
        prompt = str(state.get("prompt") or "") if isinstance(state, dict) else ""
        # Either mark is enough, so a reworded prompt or a renamed task does not turn into a false miss.
        if prompt.startswith(f"Thread {thread_id} ") or (t.get("name") == "Thread reminder" and thread_id in prompt):
            due.append(fire)
    return min(due, default=None)


def rows_here(p: dict) -> list[dict]:
    """This session's transcript. A tool call's event carries no path, so then it is the newest top-level
    transcript of the container: this session's own, written a moment ago (as decision-owner-check does)."""
    if p.get("transcript_path") or "transcript_rows" in p:
        return tr.rows_for(p)
    found = glob.glob(os.path.expanduser("~/.claude/projects/*/*.jsonl"))
    return tr.load(max(found, key=os.path.getmtime)) if found else []


CARD, CARD_CLOSED, POST = "__request_decision", "__close_decision", "__post_message"
ASKING = ("needs_you", "ready")
HUMAN = re.compile(r'from="human"')
ANSWERED = re.compile(r'reason="[^"]*decision[^"]*"')


def waiting_on_operator(rows: list[dict]) -> bool:
    """An open ask: a decision card not answered or closed, or a last reply that asks for something.
    Unsure reads as waiting: a missed reminder costs less than a hidden ask."""
    card = post = False
    for r in rows:
        if tr._is_prompt(r):
            text = " ".join(b.get("text") or "" for b in tr._blocks(r))
            if HUMAN.search(text):
                card = post = False
            elif ANSWERED.search(text):
                card = False
            continue
        for name, inp, _ in tr.tool_uses([r]):
            if name.endswith(CARD):
                card = True
            elif name.endswith(CARD_CLOSED):
                card = False
            elif name.endswith(POST):
                post = inp.get("update_type") in ASKING or "NEEDS YOU:" in str(inp.get("text") or "")
    return card or post


def days_until(fire_ms: int, now_ms: int) -> int:
    """The reminder is set in whole days from now: the count that lands nearest the wake-up."""
    return min(MAX_DAYS, max(1, round((fire_ms - now_ms) / (24 * HOUR))))


def judge(p: dict) -> dict:
    """{verdict, reason, key, days}: the one question, with no side effects."""
    def out(verdict: str, reason: str, key: str = "", days: int = 0) -> dict:
        return {"verdict": verdict, "reason": reason, "key": key, "days": days}

    now = p["now_ms"]
    sid, origin = me(p.get("session"))
    if not sid:
        return out("NOT CHECKED", "could not read this session's id")
    thread = my_thread(p.get("threads"), sid)
    if thread is None:
        if origin != PROJECT_ORIGIN:
            return out("PASS", "not a project session")
        return out("NOT CHECKED", "could not read the project's thread list")
    if not thread:
        return out("PASS", "not a project thread")
    if thread.get("resolved") is True:
        return out("PASS", "the thread is resolved")
    tasks = pending(p.get("triggers"), now)
    if tasks is None:
        return out("NOT CHECKED", "could not read the scheduled tasks")
    # A wake-up of its own is bound to this session; one that opens a fresh session does not wake the thread.
    wakes = [f for f, t in tasks if bare(t.get("persistent_session_id")) == sid and t.get("persist_session") is not False]
    if not wakes:
        return out("PASS", "no wake-up of its own is pending")
    nearest = min(wakes)
    if nearest <= now + LONG_MS:
        return out("PASS", "the next wake-up is within 12 hours")
    if reminder_for(tasks, thread["thread_id"], sid) is not None:
        return out("PASS", "the thread reminder is set")
    if p.get("triggers_more"):
        return out("NOT CHECKED", "too many scheduled tasks to read them all")
    rows = rows_here(p)
    if not rows:
        return out("NOT CHECKED", "could not read the transcript, so an open ask may be missed")
    if waiting_on_operator(rows):
        return out("PASS", "the thread is waiting on the operator")
    return out("MISS", f"a wake-up is {round((nearest - now) / HOUR)} h away and no thread reminder is set",
               f"{thread['thread_id']}@{nearest // 60_000}", days_until(nearest, now))


def fix(days: int) -> str:
    return (f"call mcp__hearthbot__set_thread_reminder with days: {days}, so the thread shows under \"Reminder set\" "
            "until its next wake-up. It holds one reminder at a time: match the nearest date, and set it again after each check.")


def run(p: dict) -> dict:
    cfg = read_cfg()
    mode = cfg["mode"]
    if mode == "off":
        return {"verdict": "PASS", "reason": "off", "key": "", "block": None, "advice": None}
    v = judge(p)
    stop = p.get("event") == "stop"
    res = {"verdict": v["verdict"], "reason": v["reason"], "key": "", "block": None, "advice": None}
    if v["verdict"] == "MISS" and not stop:
        res["advice"] = (f"{TAG} This thread now sleeps until a later day and nothing shows that to the operator. Before you "
                         f"end the turn, {fix(v['days'])} Skip it only if the thread is waiting on the operator's answer.")
        return res
    if not stop or v["verdict"] == "PASS":
        return res
    # One row (and in enforce one refusal) per wake-up; NOT CHECKED one row per reason.
    key = v["key"] or f"unread:{v['reason']}"
    if key in (p.get("seen") or []):
        return res
    res["key"] = key
    refuse = v["verdict"] == "MISS" and mode == "enforce"
    verdict = "note" if v["verdict"] != "MISS" else "block" if refuse else "would-block"
    SHIP(gl.row(MOD, verdict, mode, "no-reminder" if v["key"] else "not-checked", "Stop", None, v["reason"]))
    if refuse:
        res["block"] = (f"{TAG} This thread has a wake-up scheduled for a later day and no visible reminder, so the operator "
                        f"cannot see that it is waiting. {fix(v['days'])[0].upper()}{fix(v['days'])[1:]} "
                        "This is asked once per wake-up; ending the turn again goes through.")
    return res


# ---------------------------------------------------------------- selftest
def _selftest() -> int:
    import tempfile
    checks = fails = 0

    def ck(cond: bool, label: str) -> None:
        nonlocal checks, fails
        checks += 1
        if not cond:
            fails += 1
            print(f"  FAIL {label}")

    NOW = parse_ts("2026-12-25T20:00:00Z") or 0
    TH, OTHER = "cmsg_01AAAthread", "cmsg_01BBBother"

    def iso(h: float) -> str:
        from datetime import timezone
        return datetime.fromtimestamp((NOW + h * HOUR) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def wake(h: float, sid: str = "session_01ME", **kw) -> dict:
        return {"name": "check", "enabled": True, "cron_expression": "", "next_run_at": iso(h), "persist_session": True,
                "persistent_session_id": sid, "derived_state": {"prompt": "look again"}, **kw}

    def reminder(h: float, thread: str = TH, **kw) -> dict:
        prompt = f"Thread {thread} was set aside with a reminder that is due now. Remind the person."
        return wake(h, "session_01COORD", **{"name": "Thread reminder", "derived_state": {"prompt": prompt}, **kw})

    def page(*tasks) -> str:
        return json.dumps({"data": list(tasks), "has_more": False}) + "\nnote: only this Project's Routines are listed."

    def threads(**kw) -> str:
        rows = [{"session_id": "cse_01X", "thread_id": OTHER}, {"session_id": "cse_01ME", "thread_id": TH, **kw}]
        return "Untrusted content follows.\n<x nonce=1>\n" + json.dumps({"sessions": rows, "total": 2}) + "\n</x>"

    def user(t: str) -> dict:
        return {"type": "user", "message": {"content": t}}

    def pay(*tasks, **kw) -> dict:
        ses = {"ccr": {"id": "session_01ME", "origin": PROJECT_ORIGIN}, "lineage": {"depth": 1}}
        return {"event": "stop", "now_ms": NOW, "session": json.dumps(ses), "threads": threads(),
                "triggers": [page(*tasks)], "transcript_rows": [user("go")], **kw}

    def verdict(*tasks, **kw) -> str:
        return judge(pay(*tasks, **kw))["verdict"]

    # --- the bad case
    v = judge(pay(wake(21)))
    ck(v["verdict"] == "MISS" and v["days"] == 1 and v["key"] == f"{TH}@{(NOW + 21 * HOUR) // 60_000}",
       "a wake-up tomorrow and no reminder is a miss, keyed by thread and time")
    ck("21 h" in v["reason"], "the reason says how far away the wake-up is")
    ck(verdict(wake(21), reminder(48, OTHER)) == "MISS", "another thread's reminder does not count")
    ck(verdict(wake(21), reminder(-1)) == "MISS", "a reminder already due does not count: it must be moved on")
    ck(verdict(wake(21), reminder(48, enabled=False)) == "MISS", "a disabled reminder does not count")
    ck(verdict(wake(21), wake(30, "session_01COORD", derived_state={"prompt": f"look at {TH}"})) == "MISS",
       "another task that mentions the thread is not its reminder")
    ck(verdict(reminder(21, persistent_session_id="session_01ME")) == "MISS", "its own wake-up worded like a reminder is not one")
    ck(verdict(wake(21, next_run_at=None, run_once_at=iso(21))) == "MISS", "run_once_at is read when next_run_at is absent")

    # --- valid cases
    ck(verdict(wake(21), reminder(24)) == "PASS", "with the reminder set the turn may end")
    ck(verdict(wake(21), reminder(24, name="Renamed")) == "PASS", "the reminder is known by its prompt")
    ck(verdict(wake(21), wake(24, "session_01COORD", name="Thread reminder", derived_state={
        "prompt": f"Reminder due for {TH}"})) == "PASS", "or by its name and the thread id")
    ck(verdict() == "PASS" and verdict(reminder(24)) == "PASS", "no wake-up of its own: nothing to show")
    ck(verdict(wake(0.75)) == "PASS", "a 45-minute check-in never triggers it")
    ck(verdict(wake(12)) == "PASS" and verdict(wake(12.1)) == "MISS", "the line is 12 hours")
    ck(verdict(wake(21), wake(0.5)) == "PASS", "a short check-in beside the long one: still at work")
    ck(verdict(wake(21, "session_01X")) == "PASS", "another session's wake-up is not this thread's")
    ck(verdict(wake(21, persist_session=False)) == "PASS", "a task that opens a fresh session is not a wake-up")
    ck(verdict(wake(21, cron_expression="0 9 * * *")) == "PASS", "a recurring task is not a postponement")
    ck(verdict(wake(21), threads=threads(resolved=True)) == "PASS", "a resolved thread is left alone")
    ck(verdict(wake(21), threads=json.dumps({"sessions": [{"session_id": "cse_01X", "thread_id": OTHER}, "junk"]})) == "PASS",
       "a coordinator (no thread row) is never blocked")
    ck(verdict(wake(21), threads=json.dumps({"sessions": [{"session_id": "cse_01ME"}]})) == "PASS",
       "a row with no thread id is not a thread")
    plain = json.dumps({"ccr": {"id": "session_01ME", "origin": "web"}})
    ck(verdict(wake(21), threads=None, session=plain) == "PASS", "a session outside a project is never blocked")

    # --- several dated checks
    v = judge(pay(wake(24 * 9), wake(24 * 3), wake(24 * 20)))
    ck(v["days"] == 3, "several checks: the reminder matches the nearest")
    ck([days_until(NOW + int(h * HOUR), NOW) for h in (13, 35, 37, 24 * 45)] == [1, 1, 2, MAX_DAYS],
       "days: at least 1, nearest whole day, at most 30")

    # --- sources that cannot be read
    ck(verdict(wake(21), session=None) == "NOT CHECKED", "no session id")
    ck(verdict(wake(21), session='{"ccr": 3}') == "NOT CHECKED", "a malformed session reply")
    ck(verdict(wake(21), threads="no json") == "NOT CHECKED", "a project session whose thread list is unreadable")
    ck(verdict(triggers=None) == "NOT CHECKED" and verdict(triggers=[]) == "NOT CHECKED", "no task list")
    ck(verdict(triggers=[page(wake(21)), "cut"]) == "NOT CHECKED", "one unreadable page")
    ck(verdict(wake(21), triggers_more=True) == "NOT CHECKED", "unread pages may hold the reminder: never a miss")
    ck(verdict(wake(21), reminder(24), triggers_more=True) == "PASS", "a reminder found is enough")
    ck(verdict(triggers=[page("junk", wake(21, next_run_at="soon"), wake(21, next_run_at="2026-12-27T00:00:00"))]) == "PASS",
       "junk rows, unreadable times and times with no zone are skipped")
    ck(verdict(wake(21, derived_state=None)) == "MISS", "a task with no prompt is still a wake-up")
    ck(json_in("[1]") is None and json_in(7) is None and json_in("x {bad} y") is None, "json_in refuses what is not an object")
    ck(bare(None) == "" and bare("cse_1") == bare("session_1") == "1", "both spellings of a session id match")

    # --- waiting on the operator
    def use(name: str, **inp) -> dict:
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "name": f"mcp__hearthbot__{name}", "input": inp}]}}

    human, ci = user('<message trigger="true" from="human" trust="principal">ok</message>'), user('<wake reason="external-event">')
    card, ask, tell = use("request_decision", question="?"), use("post_message", text="x", update_type="needs_you"), use("post_message", text="done", update_type="result")
    for rows, want, label in (
            ([], False, "nothing asked"),
            ([human, card], True, "an open decision card"),
            ([human, card, tell], True, "a later status reply does not answer the card"),
            ([human, card, ci], True, "a CI event does not answer the card"),
            ([human, card, human], False, "the operator wrote after the card"),
            ([human, card, use("close_decision")], False, "the card was closed"),
            ([human, card, user('<wake reason="decision-answered">')], False, "the card was tapped"),
            ([human, ask], True, "the last reply asks"),
            ([human, use("post_message", text="x", update_type="ready")], True, "the last reply waits for a go-ahead"),
            ([human, use("post_message", text="> **NEEDS YOU:** approve", update_type="result")], True, "a NEEDS YOU banner"),
            ([human, ask, user('<wake reason="decision-answered">')], True, "a tapped card does not answer a written ask"),
            ([human, ask, human, tell], False, "answered, then a result"),
            ([human, ask, tell], False, "a later reply replaced the ask"),
            ([human, tell], False, "a plain result")):
        ck(waiting_on_operator(rows) is want, label)
    ck(verdict(wake(21), transcript_rows=[human, card]) == "PASS", "an open card is never pushed into Reminder set")

    ck(verdict(wake(21), transcript_rows=[]) == "NOT CHECKED", "an unreadable transcript: an open ask may be missed, never a miss")
    old_home = os.environ.get("HOME")
    with tempfile.TemporaryDirectory() as d:
        os.environ["HOME"] = d
        p = pay(wake(21))
        del p["transcript_rows"]
        ck(judge(p)["verdict"] == "NOT CHECKED", "no path and no transcript on disk")
        os.makedirs(os.path.join(d, ".claude", "projects", "x"))
        for i, (name, row) in enumerate((("old", human), ("new", card))):
            fp = os.path.join(d, ".claude", "projects", "x", f"{name}.jsonl")
            with open(fp, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
            os.utime(fp, (1000 + i, 1000 + i))
        ck(judge(p)["reason"] == "the thread is waiting on the operator", "no path: the newest transcript is read")
        ck(judge({**p, "transcript_path": os.path.join(d, ".claude", "projects", "x", "old.jsonl")})["verdict"] == "MISS",
           "a given path wins over the newest")
    os.environ["HOME"] = old_home or ""

    # --- modes, and what is said
    global SHIP, read_cfg
    real_ship, real_cfg, sent = SHIP, read_cfg, []
    SHIP = lambda a: sent.append(a) or True  # noqa: E731

    def as_mode(m: str) -> None:
        global read_cfg
        read_cfg = lambda: {"mode": m, "review_by": ""}  # noqa: E731
    as_mode("shadow")
    r = run(pay(wake(21)))
    ck(r["block"] is None and r["advice"] is None and r["key"].startswith(TH), "shadow: the turn ends")
    ck(len(sent) == 1 and sent[0]["p_verdict"] == "would-block" and sent[0]["p_mode"] == "shadow"
       and sent[0]["p_rule_id"] == "no-reminder" and sent[0]["p_mod"] == MOD, "shadow: one would-block row")
    ck(run(pay(wake(21), seen=[r["key"]]))["key"] == "" and len(sent) == 1, "the same wake-up is logged once")
    ck(run(pay(wake(21), wake(20), seen=[r["key"]]))["key"] != "" and len(sent) == 2, "a nearer wake-up is judged afresh")
    r = run(pay(wake(21), session=None))
    ck(r["block"] is None and sent[-1]["p_verdict"] == "note" and sent[-1]["p_rule_id"] == "not-checked", "NOT CHECKED is logged as a note")
    n = len(sent)
    ck(run(pay(wake(21), session=None, seen=[r["key"]]))["key"] == "" and len(sent) == n, "and only once")
    r = run(pay(wake(21), reminder(24)))
    ck(r["verdict"] == "PASS" and r["key"] == "" and len(sent) == n, "a pass logs nothing")
    r = run(pay(wake(21), event="advise"))
    ck(r["block"] is None and str(r["advice"]).startswith(TAG) and "days: 1" in str(r["advice"]) and len(sent) == n,
       "scheduling the wake-up gets advice naming the tool and the days, and no row")
    ck(run(pay(wake(0.75), event="advise"))["advice"] is None, "a short check-in gets no advice")
    ck(run(pay(wake(21), session=None, event="advise"))["key"] == "" and len(sent) == n, "advice that cannot be checked is silent")
    as_mode("enforce")
    r = run(pay(wake(21)))
    ck(str(r["block"]).startswith(TAG) and "Call mcp__hearthbot__set_thread_reminder with days: 1" in str(r["block"])
       and sent[-1]["p_verdict"] == "block", "enforce: refused, naming the tool")
    ck(run(pay(wake(21), seen=[r["key"]]))["block"] is None, "enforce: the second try goes through")
    ck(run(pay(wake(21), reminder(24)))["block"] is None, "enforce: passes once the reminder is set")
    ck(run(pay(wake(21), triggers=None))["block"] is None and sent[-1]["p_verdict"] == "note", "enforce: NOT CHECKED never blocks")
    as_mode("off")
    n = len(sent)
    ck(run(pay(wake(21)))["verdict"] == "PASS" and len(sent) == n, "off does nothing")
    SHIP, read_cfg = real_ship, real_cfg

    cfg = read_cfg()
    ck(cfg["mode"] in MODES and parse_ts(cfg["review_by"] + "T00:00:00Z") is not None, "mode.json names a mode and a review date")
    with tempfile.TemporaryDirectory() as d:
        fp = os.path.join(d, "m.json")
        for body, want in (('{"mode": "enforce"}', "enforce"), ('{"mode": "loud"}', "shadow"), ("[]", "shadow"), ("{", "shadow")):
            with open(fp, "w", encoding="utf-8") as fh:
                fh.write(body)
            ck(read_cfg(fp)["mode"] == want, f"mode file {body} reads {want}")
        ck(read_cfg(os.path.join(d, "none")) == {"mode": "shadow", "review_by": ""}, "a missing mode file is shadow")

    import subprocess
    me = os.path.abspath(__file__)
    for args, rc in ((["--other"], 2), ([], 0)):
        got = subprocess.run([sys.executable, "-I", me, *args], input="{not json", capture_output=True, text=True, timeout=30)
        ck(got.returncode == rc and ('"verdict"' in got.stdout) == (rc == 0), f"main with arguments {args} exits {rc}")

    print(f"thread-reminder-guard selftest: {checks - fails}/{checks} checks passed")
    return 1 if fails else 0


def main() -> int:
    if sys.argv[1:]:   # WORK-3222: the hook is called with no arguments; without this a broken --selftest switch exits 0 having tested nothing
        return 2
    try:
        print(json.dumps(run(json.load(sys.stdin))))
    except Exception as exc:  # noqa: BLE001 -- fail open: a guard bug must never trap a session
        print(json.dumps({"verdict": "NOT CHECKED", "reason": f"crashed: {type(exc).__name__}", "key": "", "block": None, "advice": None}))
    return 0


if __name__ == "__main__":
    raise SystemExit(_selftest() if "--selftest" in sys.argv[1:] else main())

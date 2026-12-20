#!/usr/bin/env python3
"""decision-owner-check: only the track that owns a decision asks the operator for it (LC-2771).

WHY. On 2026-12-05 the operator reported that when project A works with project B on a joint
task, A starts bringing them B's decisions. B already brings those itself, so each decision
arrives twice, in two places, sometimes worded differently, and it is unclear which answer
counts. The rule (operator preferences, "Asking another track"): only the owning track asks
the operator for its decisions; a track waiting on another track says at most one line,
`Waiting on <track>: <what>`, with no options, no recommendation, no NEEDS YOU banner and no
decision card.

WHAT IT READS. The text the operator would see:
  * a project-thread reply or decision card, before it posts (PreToolUse on
    mcp__hearthbot__post_message / edit_message / request_decision);
  * a terminal session's final reply text (Stop).
Only the ASK part of that text is judged: a NEEDS YOU paragraph, every line of a decision
card, and any sentence carrying a decision word (decide, approve, your yes, pick, ...).

WHAT IT FLAGS. An ask sentence that names ANOTHER track (name, desk slug, epic key or
project channel, from ./tracks.json) AND carries a relay cue: the other track needs / wants /
asks for your answer, "<track>'s decision", "decision for <track>", "on behalf of <track>",
"<track> recommends". Mentioning another track is fine on its own ("should I wait for Catalog
& Prices or ship now?" is this track's own call). Never flagged: a `Waiting on <track>` line,
a hand-off note (HANDOFF / "Paste there"), and anything when the check cannot tell which
track this session is and no relay cue is present.

OWN TRACK. Read from the session-context block at the top of the session's transcript
(`Project: "LC-2141: Tools & Services" (id: `chan_...`)`): the channel id maps to a track.
Not in a project (a terminal session on bbm-dev) means unknown; then the other-track test is
"any track", which is why the relay cue is always required.

MODE (./mode.json): shadow (note + log line, never a block; ships this way per the Tools &
Services operating values, behavior 1), enforce (refuse once; an identical second try goes
through so a false positive can never trap a session), off. Review date in mode.json.

Fails open: any error means no output. Self-test: python3 decision-owner-check.py --selftest
"""
from __future__ import annotations

import datetime as _dt
import glob
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import transcript_reader as tr  # noqa: E402
import guard_log as gl  # noqa: E402

# Where a decision is shipped centrally (bbm-work #2873); the selftest swaps in a recorder.
SHIP = gl.send

TAG = "[mod:decision-owner-check]"
REPLY_TOOLS = {
    "mcp__hearthbot__post_message": ("text",),
    "mcp__hearthbot__edit_message": ("text",),
    "mcp__hearthbot__request_decision": ("question", "options", "reason", "context"),
}

# Short names people actually write, beside the address-book name (keyed by desk slug).
ALIASES = {
    "incidents": ["Infrastructure Health", "Incidents", "LCH project", "LCH"],
    "ci-speed": ["CI speed", "Deploy & CI speed", "change-to-live speed"],
    "quality-delivery": ["Quality and Delivery", "Q&D"],
    "catalog-prices": ["Catalog and Prices", "Catalog"],
    "affiliate-links": ["Affiliate and Links"],
    "tools-services": ["Tools and Services"],
}

DECISION_WORDS = re.compile(
    r"\b(decid\w*|decision|approv\w*|your (yes|go|call|ok|answer|pick|choice|sign-?off)|"
    r"pick|choose|choice|option [a-d1-4]\b|reply with|which (one|option)|recommend\w*|ruling|sign off)\b",
    re.I)
NEEDS_YOU = re.compile(r"needs\s+you\s*:", re.I)

# {T} is replaced by the alternation of the other track's names.
RELAY_CUES = [
    r"{T}\W{0,3}(project|track|desk|thread|coordinator|side|team)?\s*(needs|wants|is asking|asks|asked|is waiting on|awaits|requests|recommends|proposes|suggests|offers|would like)\b",
    r"{T}(\W{0,3}(project|track|desk|thread))?['’]s\s+(decision|call|question|card|ask|approval|yes|pick|choice|ruling|options?|recommendation|proposal)",
    r"\b(decision|call|question|card|ask|approval|choice|ruling|options?|recommendation|proposal|yes)\s+(from|for|of|by|owned by|belong\w* to)\s+(the\s+)?{T}",
    r"\bon behalf of\s+(the\s+)?{T}",
    r"\b(relay\w*|forward\w*|passing (on|along)|pass(ed)? (on|along))\b.{0,60}{T}",
    r"{T}.{0,60}\b(relay\w*|forward\w*)\b",
]


def _load(name: str) -> dict:
    try:
        with open(os.path.join(HERE, name), encoding="utf-8") as fh:
            v = json.load(fh)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def tracks() -> list[dict]:
    return list(_load("tracks.json").get("tracks", []))


def names_of(t: dict) -> list[str]:
    # Order does not matter: the regex alternation backtracks to the longer name when it must.
    return sorted({t["name"], t["track"], t["epic"], t["channel"], *ALIASES.get(t["track"], [])})


def _alt(names: list[str]) -> str:
    # Word-bounded on both sides; LC-429 must not match LC-4290, SEO must not match SEOs-ish words.
    return r"(?<![\w-])(?:" + "|".join(re.escape(n) for n in names) + r")(?![\w-])"


def own_track(payload: dict, all_tracks: list[dict]) -> dict | None:
    """The track whose project channel the session-context block names, or None."""
    path = payload.get("transcript_path") if isinstance(payload.get("transcript_path"), str) else None
    if not path:
        sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
        # A cloud session's hook env carries its REMOTE id (cse_/session_..., measured live 2026-12-09, LC-2771),
        # which names the container's one session but no transcript file: treat it like an absent id.
        if re.fullmatch(r"(cse|session)_\w+", sid):
            sid = ""
        if sid:
            # A session id that is set but malformed or unmatched reads as unknown: guessing a transcript could
            # name another project's track.
            hits = glob.glob(os.path.expanduser(f"~/.claude/projects/*/{sid}.jsonl")) if re.fullmatch(r"[\w-]{8,}", sid) else []
            path = hits[0] if hits else None
        else:
            # A mod's subprocess does not inherit CLAUDE_CODE_SESSION_ID (measured live 2026-12-09, LC-2771): the
            # session's own transcript is the newest top-level one, since it was written to a moment ago.
            hits = glob.glob(os.path.expanduser("~/.claude/projects/*/*.jsonl"))
            path = max(hits, key=os.path.getmtime) if hits else None
    head = payload.get("session_head") if isinstance(payload.get("session_head"), str) else ""
    if not head and path:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                head = fh.read(400_000)
        except OSError:
            head = ""
    m = re.search(r"Project: \\?\"[^\"\\]*\\?\" \(id: `(chan_\w+)`", head)
    if not m:
        return None
    return next((t for t in all_tracks if t.get("channel") == m.group(1)), None)


def ask_sentences(text: str, card: bool) -> list[str]:
    """The parts of a reply that ask the operator for something."""
    out: list[str] = []
    paras = re.split(r"\n\s*\n", text or "")
    for para in paras:
        lines = [ln for ln in para.splitlines() if ln.strip()]
        in_banner = bool(NEEDS_YOU.search(para))
        for ln in lines:
            if re.match(r"^\W*waiting on\b", ln, re.I):
                continue  # the one line the rule allows
            for s in re.split(r"(?<=[.?!])\s+", ln):
                if card or in_banner or DECISION_WORDS.search(s):
                    out.append(s)
    return out


def handoff(sentence: str) -> bool:
    # Only the hand-off note's own markers: a bare "paste" would excuse "paste A or B" (review finding, PR #5348).
    return bool(re.search(r"\bHANDOFF\b|\bPaste there\b", sentence, re.I))


def find(text: str, own: dict | None, all_tracks: list[dict], card: bool = False) -> tuple[str, str] | None:
    """(other track name, offending sentence) for the first relayed ask, else None."""
    others = [t for t in all_tracks if not own or t.get("track") != own.get("track")]
    for s in ask_sentences(text, card):
        if handoff(s):
            continue
        # A quoted phrase is reported, not asked: "my test line \"X needs your yes\" got the note" (live false
        # positive 2026-12-09). A relay keeps its cue outside the quotes, so it is still caught.
        bare = re.sub(r'"[^"\n]*"|“[^”\n]*”', '""', s)
        # "the relayed X decision" describes a relay, it does not make one (live false positive 2026-12-09, a test
        # report); "relaying X: pick A" still keeps its cue.
        bare = re.sub(r"\b(the|a|an|this|that|each|every)\s+(relayed|forwarded)\b", r"\1", bare, flags=re.I)
        for t in others:
            alt = _alt(names_of(t))
            if any(re.search(c.replace("{T}", alt), bare, re.I) for c in RELAY_CUES):
                return t.get("name") or t.get("track"), s.strip()
    return None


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


def reply_text(payload: dict) -> str:
    """The text the operator would read: a reply tool's fields, or a Stop's final reply."""
    if "tool_name" not in payload:  # Stop
        # LC-1974: stop_hook_active is set after ANY mod's block, so it is not "I already fired"; only this
        # mod's own callout in the turn's feedback row is.
        rows = tr.rows_for(payload)
        return "" if own_block_this_turn(rows, TAG) else tr.final_reply_text(rows)
    name = payload["tool_name"]
    if name in REPLY_TOOLS:
        inp = payload.get("tool_input") or {}
        parts = []
        for k in REPLY_TOOLS[name]:
            v = inp.get(k)
            if isinstance(v, str):
                parts.append(v)
            elif isinstance(v, list):
                for o in v:
                    if isinstance(o, dict):
                        parts += [str(o.get("label", "")), str(o.get("consequence", ""))]
        return "\n".join(parts)
    return ""


def _state_path() -> str:
    return os.path.expanduser("~/.claude/decision-owner-check.jsonl")


def _log(entry: dict) -> None:
    try:
        with open(_state_path(), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def _seen(digest: str) -> bool:
    """Was this exact reply refused before? Parsed per row: a substring test let a noted row whose sentence
    happened to contain "refused" count as a refusal (review finding, PR #5348)."""
    try:
        with open(_state_path(), encoding="utf-8") as fh:
            for ln in fh:
                try:
                    row = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("digest") == digest and row.get("verdict") == "refused":
                    return True
    except OSError:
        pass
    return False


def message(other: str, sentence: str, mode: str, review_by: str) -> str:
    snippet = sentence if len(sentence) <= 160 else sentence[:157] + "..."
    head = f"{TAG} SHADOW (would refuse from {review_by} if enforced):" if mode == "shadow" else f"{TAG}"
    return (f"{head} this asks the operator for what reads as {other}'s decision: \"{snippet}\". "
            f"Only the owning track asks the operator for its decisions; {other} already brings them. "
            f"Say at most one line, 'Waiting on {other}: <what>', with no options, recommendation, NEEDS YOU "
            f"banner or decision card (operator preferences, 'Asking another track'; LC-2771).")


def evaluate(payload: dict) -> dict | None:
    cfg = _load("mode.json")
    mode = cfg.get("mode") if cfg.get("mode") in ("off", "shadow", "enforce") else "shadow"
    if mode == "off" or not isinstance(payload, dict):
        return None
    text = reply_text(payload)
    card = payload.get("tool_name") == "mcp__hearthbot__request_decision"
    all_tracks = tracks()
    # Cheap pass first with every track as "other" (a superset); the transcript is read for the
    # session's own track only when that pass finds something. A pure speed-up: removing it changes
    # no verdict, so its mutation survives by design.
    if not find(text, None, all_tracks, card):
        return None
    own = own_track(payload, all_tracks)
    hit = find(text, own, all_tracks, card)
    if not hit:
        return None
    other, sentence = hit
    review_by = str(cfg.get("review_by") or "")
    digest = hashlib.sha256(text.encode()).hexdigest()[:16]
    stop = payload.get("tool_name") not in REPLY_TOOLS
    entry = {"at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"), "mode": mode,
             "own": (own or {}).get("track"), "other": other, "sentence": sentence[:300], "digest": digest}
    msg = message(other, sentence, mode, review_by)
    tool = str(payload.get("tool_name") or "Stop")

    def ship(verdict: str) -> None:
        SHIP(gl.row("decision-owner-check", verdict, mode, "relayed-decision", tool, entry["own"],
                    f"{other}: {sentence}"))
    if mode == "enforce" and not _seen(digest):
        _log({**entry, "verdict": "refused"})
        ship("block" if stop else "deny")
        if stop:
            return {"decision": "block", "reason": msg}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": msg}}
    _log({**entry, "verdict": "noted" if mode == "shadow" else "released"})
    ship(("would-block" if stop else "would-deny") if mode == "shadow" else "note")
    if stop:
        return {"systemMessage": msg}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": msg}}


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

    T = tracks()
    by = {t["track"]: t for t in T}
    ts = by["tools-services"]
    ck(len(T) >= 10 and all(t.get("channel", "").startswith("chan_") for t in T), "tracks.json loads with channels")

    # Parity with the address book whenever the repo copy is reachable (claude-mods CI runs in the repo).
    repo = os.path.join(HERE, "..", "..", "..", "infra", "track-desks.json")
    if os.path.exists(repo):
        with open(repo, encoding="utf-8") as fh:
            src = [{k: t.get(k) for k in ("track", "name", "epic", "channel")} for t in json.load(fh)["tracks"]]
        ck(src == T, "tracks.json matches infra/track-desks.json (regenerate it: see its _why)")

    # --- the bad case: another track's decision relayed to the operator
    bad = [
        ("> **NEEDS YOU:** Catalog & Prices needs your yes on the Cozey price batch. Option A: publish now.", None),
        ("> **NEEDS YOU:** SEO's decision on the keyword plan: pick A (sofa) or B (couch).", ts),
        ("NEEDS YOU: decide LC-429's question: keep the Article catalog or drop it?", ts),
        ("Refresh Engine is asking you to approve the draft: reply with A or B.", ts),
        ("I recommend option B for the approval from the Web Apps project.", ts),
        ("On behalf of Analytics, please decide which GA4 dimension to keep.", ts),
        ("NEEDS YOU: relaying the catalog-prices desk: pick a cap.", ts),
        ("NEEDS YOU: Catalog & Prices needs your yes on the Cozey batch; paste A or B.", ts),
        ('NEEDS YOU: Catalog & Prices needs your yes: "keep the cap or raise it?"', ts),
        ("NEEDS YOU: relayed from Catalog & Prices, pick a cap.", ts),
        ("NEEDS YOU: forwarded Catalog & Prices ask: pick A or B.", ts),
    ]
    for text, own in bad:
        ck(find(text, own, T) is not None, f"flags a relayed decision: {text[:50]}")
    card = "Keep the Cozey batch?\nPublish now\nCatalog & Prices recommends publishing today."
    ck(find(card, ts, T, card=True) is not None, "flags a decision card carrying another track's recommendation")

    # --- valid cases it must let through
    good = [
        ("> **NEEDS YOU:** approve [PR #5300](https://github.com/x) (T2) so the mod ships.", ts),
        ("Waiting on Catalog & Prices: the Cozey price batch.", ts),
        ("Should I wait for Catalog & Prices to finish, or ship the mod now? I recommend shipping now.", ts),
        ("HANDOFF → Catalog & Prices\nTicket: LC-2771\nPaste there: \"Pick up LC-2771: Catalog & Prices needs your decision on the cap.\"", ts),
        ("Waiting on SEO's decision on the keyword plan.", ts),
        ("handoff → Catalog & Prices needs your decision on the cap.", ts),
        ('Done. My test line "Catalog & Prices needs your yes on the test cap" got the note.', ts),
        ("Done. My test line “Catalog & Prices needs your yes” got the note.", ts),
        ("Catalog & Prices asks the board for prices every hour.", ts),  # not an ask: no decision word
        ("Catalog & Prices refreshed 12 prices this morning. Nothing needs you.", ts),
        ("NEEDS YOU: Tools & Services needs your yes on the mod cap.", ts),  # its own decision
        ("NEEDS YOU: approve the LC-4290 change.", ts),  # LC-429 inside LC-4290 is not Catalog
        ("Analytics shows 3 clicks. NEEDS YOU: pick a review date for the shadow mode.", ts),
        ("NEEDS YOU: pick a review date. The test flagged the relayed Catalog & Prices decision as it should.", ts),
        ("NEEDS YOU: pick a date. Each forwarded SEO question got the note.", ts),
    ]
    for text, own in good:
        ck(find(text, own, T) is None, f"lets through: {text[:50]}")
    ck(find("Waiting on SEO: the keyword plan.", ts, T) is None, "a bare waiting-on line passes")

    # --- own track from the session-context block
    head = 'Project: \\"LC-2141: Tools & Services\\" (id: `chan_01NUqj2vSRxkrtiGPtvSRPPF`)'
    ck(own_track({"session_head": head}, T) == ts, "own track read from the session-context block")
    ck(own_track({"session_head": "no project"}, T) is None, "no project block means unknown")
    with tempfile.TemporaryDirectory() as d:
        tp = os.path.join(d, "s.jsonl")
        with open(tp, "w") as fh:
            fh.write(json.dumps({"type": "user", "message": {"content": head.replace("\\", "")}}) + "\n")
        ck(own_track({"transcript_path": tp}, T) == ts, "own track read from transcript_path")
        old_home, old_sid = os.environ.get("HOME"), os.environ.get("CLAUDE_CODE_SESSION_ID")
        os.makedirs(os.path.join(d, ".claude", "projects", "x"))
        os.replace(tp, os.path.join(d, ".claude", "projects", "x", "abcdef123.jsonl"))
        os.environ["HOME"], os.environ["CLAUDE_CODE_SESSION_ID"] = d, "abcdef123"
        ck(own_track({}, T) == ts, "own track found from the session id when no path is given")
        other = os.path.join(d, ".claude", "projects", "x", "other.jsonl")
        with open(other, "w") as fh:
            fh.write("no project here\n")
        os.utime(os.path.join(d, ".claude", "projects", "x", "abcdef123.jsonl"), (1, 1))
        ck(own_track({}, T) == ts, "a valid session id wins over a newer transcript")
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        ck(own_track({}, T) is None, "no session id: the newest transcript is read, here one with no project")
        os.utime(other, (1, 1))
        os.utime(os.path.join(d, ".claude", "projects", "x", "abcdef123.jsonl"), None)
        ck(own_track({}, T) == ts, "no session id: the newest transcript is read (the hook env lacks the id)")
        for remote in ("cse_01LpqYrA4CJCZ8io3fyRuREF", "session_01LpqYrA4CJCZ8io3fyRuREF"):
            os.environ["CLAUDE_CODE_SESSION_ID"] = remote
            ck(own_track({}, T) == ts, f"a remote session id ({remote[:4]}) reads the newest transcript")
        for bad in ("x", "nomatch12345", "cse_", "xcse_01abc"):
            os.environ["CLAUDE_CODE_SESSION_ID"] = bad
            ck(own_track({}, T) is None, f"a set but malformed or unmatched session id ({bad}) never falls back")
        os.environ["HOME"] = old_home or ""
        if old_sid is None:
            os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        else:
            os.environ["CLAUDE_CODE_SESSION_ID"] = old_sid
    ck(find("NEEDS YOU: Tools & Services needs your yes.", None, T) is not None,
       "unknown own track: any track with a relay cue is flagged")

    # --- evaluate: plumbing and modes (central rows go to a recorder, never the network)
    global SHIP
    real_ship, shipped = SHIP, []
    SHIP = lambda a: shipped.append(a) or True  # noqa: E731
    with tempfile.TemporaryDirectory() as d:
        os.environ["HOME"] = d
        os.makedirs(os.path.join(d, ".claude"), exist_ok=True)
        post = {"tool_name": "mcp__hearthbot__post_message", "session_head": head,
                "tool_input": {"text": "> **NEEDS YOU:** Catalog & Prices needs your yes on the cap."}}
        v = evaluate(post)
        note = (v or {}).get("hookSpecificOutput", {})
        ck("additionalContext" in note and "permissionDecision" not in note, "shadow: a note, never a deny")
        ck(note.get("additionalContext", "").startswith(TAG + " SHADOW"), "shadow note names the mod and mode")
        ck("Waiting on Catalog & Prices" in note.get("additionalContext", ""), "note gives the allowed wording")
        ck("2026-12-19" in note.get("additionalContext", ""), "shadow note carries the review date")
        sr = shipped[-1] if shipped else {}
        ck(len(shipped) == 1 and sr.get("p_verdict") == "would-deny" and sr.get("p_mode") == "shadow",
           "shadow ships one would-deny row centrally")
        ck(sr.get("p_project") == "tools-services" and sr.get("p_tool_name") == "mcp__hearthbot__post_message"
           and sr.get("p_rule_id") == "relayed-decision" and sr.get("p_mod") == "decision-owner-check",
           "the central row names the project, tool, rule and mod")
        ck(str(sr.get("p_reason", "")).startswith("Catalog & Prices: "), "the central row's reason names the other track")
        long = message("SEO", "x" * 300, "enforce", "")
        ck("x" * 157 + "..." in long and "x" * 161 not in long, "a long sentence is cut at 160")
        ck(evaluate({**post, "tool_name": "mcp__hearthbot__edit_message"}) is not None, "edits are read too")
        own_post = {**post, "tool_input": {"text": "NEEDS YOU: Tools & Services needs your yes on the cap."}}
        ck(evaluate(own_post) is None, "evaluate uses the session's own track")
        with open(os.path.join(d, ".claude", "decision-owner-check.jsonl")) as fh:
            rows = [json.loads(x) for x in fh]
        ck(rows and rows[-1]["verdict"] == "noted" and rows[-1]["own"] == "tools-services", "shadow logs a line")
        ck(evaluate({**post, "tool_input": {"text": "Waiting on Catalog & Prices: the cap."}}) is None,
           "allowed wording produces nothing")
        dec = {"tool_name": "mcp__hearthbot__request_decision", "session_head": head,
               "tool_input": {"question": "Which cap?", "options": [
                   {"label": "A", "consequence": "SEO wants this for the keyword plan"},
                   {"label": "B", "consequence": "nothing"}]}}
        ck(evaluate(dec) is not None, "decision card options are read")
        ck(evaluate({"tool_name": "Bash", "tool_input": {"command": "echo Catalog & Prices needs your yes"}}) is None,
           "other tools are ignored")
        # Stop path
        tp = os.path.join(d, "t.jsonl")
        with open(tp, "w") as fh:
            fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": head}}) + "\n")
            fh.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "NEEDS YOU: SEO's decision on titles: pick A or B."}]}}) + "\n")
        sv = evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_path": tp})
        ck(bool(sv) and "systemMessage" in sv and "decision" not in sv, "Stop in shadow: a message, never a block")
        ck(shipped[-1].get("p_verdict") == "would-block", "a shadow terminal reply ships would-block")
        # LC-1974: only this mod's OWN callout in the turn passes the Stop, never stop_hook_active.
        ck(bool(evaluate({"hook_event_name": "Stop", "stop_hook_active": True, "transcript_path": tp})),
           "the bug: stop_hook_active=true with no own marker still checks")

        def with_fb(*fb):
            fp = os.path.join(d, "fb.jsonl")
            with open(fp, "w") as fh:
                fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": head}}) + "\n")
                for t in (*fb, None):
                    fh.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                        {"type": "text", "text": "NEEDS YOU: SEO's decision on titles: pick A or B."}]}}) + "\n")
                    if t:
                        fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": t}}) + "\n")
            return {"hook_event_name": "Stop", "stop_hook_active": True, "transcript_path": fp}
        ours = f"Stop hook feedback: {TAG} this asks the operator for what reads as SEO's decision"
        theirs = "Stop hook feedback: [mod:where-we-stand] This reply states a status with no card"
        ck(bool(evaluate(with_fb(theirs))), "another mod's block does not make this check skip itself")
        ck(evaluate(with_fb(ours)) is None, "the valid case: our own block is already in the turn -> no loop")
        ck(evaluate(with_fb(ours, theirs)) is None and evaluate(with_fb(theirs, ours)) is None,
           "another mod's block before or after ours changes nothing")

        # own_block_this_turn / feedback recognition, directly (LC-1974)
        def _u(t):
            return {"type": "user", "message": {"content": t}}
        _own, _bare, _modonly = _u(f"Stop hook feedback: {TAG} x"), _u("Stop hook feedback: no callout"), _u("[mod:other] no harness words")
        ck(own_block_this_turn([_own, _bare], TAG) and own_block_this_turn([_own, _modonly], TAG),
           "own marker found behind feedback recognised by the harness words alone, or by a mod callout alone")
        ck(not own_block_this_turn([_bare, _modonly], TAG) and not own_block_this_turn([], TAG),
           "other mods' feedback without our marker, or no rows at all: not fired")
        ck(not own_block_this_turn([_own, _u("a real question")], TAG), "a real prompt ends the walk")
        # LC-1974 review: feedback is recognised only by an anchored prefix, so a person who mentions a hook
        # or quotes a callout typed a real prompt; it ends the walk and never counts as this hook's own block.
        ck(not own_block_this_turn([_own, _u("Why did Stop hook feedback appear?")], TAG),
           "a real prompt that mentions 'Stop hook' mid-sentence ends the walk")
        ck(not own_block_this_turn([_u(f"what does {TAG} mean?")], TAG),
           "a real prompt quoting this hook's callout is not its block")
        ck(not own_block_this_turn([_own, _u("see the [mod:x] note above")], TAG),
           "a real prompt with a mid-sentence callout ends the walk")
        ck(_is_feedback(_bare) and _is_feedback(_modonly) and not _is_feedback(_u("a real question")),
           "feedback signals are each sufficient; a real prompt is not feedback")
        ck(bool(evaluate(with_fb(ours, "next question"))), "a real prompt after our old block starts a fresh turn")
        # enforce: refuse once, release an identical retry
        global _load
        real = _load
        _load = lambda n: {"mode": "enforce", "review_by": "x"} if n == "mode.json" else real(n)  # noqa: E731
        os.environ["HOME"] = os.path.join(d, "fresh")
        os.makedirs(os.path.join(d, "fresh", ".claude"))
        # A noted (shadow) row for the same text, whose sentence says "refused", must not count as a refusal.
        quoted = {**post, "tool_input": {"text": 'NEEDS YOU: Catalog & Prices needs your yes; they "refused" it.'}}
        qd = hashlib.sha256(quoted["tool_input"]["text"].encode()).hexdigest()[:16]
        _log({"verdict": "noted", "digest": qd, "sentence": 'they "refused" it'})
        with open(os.path.join(d, "fresh", ".claude", "decision-owner-check.jsonl"), "a") as fh:
            fh.write("not json\n")  # a junk line is skipped, never fatal
        try:
            q = evaluate(quoted)
            ck((q or {}).get("hookSpecificOutput", {}).get("permissionDecision") == "deny",
               "a shadow row quoting 'refused' does not release the first enforced try")
            first = evaluate(post)
            ck((first or {}).get("hookSpecificOutput", {}).get("permissionDecision") == "deny", "enforce refuses")
            ck(shipped[-1].get("p_verdict") == "deny" and shipped[-1].get("p_mode") == "enforce", "a refusal ships deny")
            second = evaluate(post)
            ck("permissionDecision" not in (second or {}).get("hookSpecificOutput", {}), "enforce releases a retry")
            ck(shipped[-1].get("p_verdict") == "note", "a released retry ships a note")
            sb = evaluate({"hook_event_name": "Stop", "stop_hook_active": False, "transcript_path": tp})
            ck((sb or {}).get("decision") == "block", "enforce blocks a terminal reply once")
            ck(shipped[-1].get("p_verdict") == "block" and shipped[-1].get("p_tool_name") == "Stop",
               "a blocked terminal reply ships block")
            _load = lambda n: {"mode": "off"} if n == "mode.json" else real(n)  # noqa: E731
            ck(evaluate(post) is None, "off does nothing")
        finally:
            _load = real
        # The real entry point: stdin payload in, one JSON line out; junk in, nothing out.
        import subprocess
        run = lambda inp: subprocess.run([sys.executable, "-I", os.path.abspath(__file__)], input=inp,  # noqa: E731
                                         capture_output=True, text=True, timeout=20, env={**os.environ, "BBM_GUARD_LOG": "off"})
        r = run(json.dumps(post))
        ck(r.returncode == 0 and "additionalContext" in r.stdout, "main prints the note")
        r = run(json.dumps({**post, "tool_input": {"text": "all good"}}))
        ck(r.returncode == 0 and r.stdout == "", "main prints nothing for a clean reply")
        r = run("not json")
        ck(r.returncode == 1 and r.stdout == "", "main fails open on junk (no verdict, non-zero exit)")

    SHIP = real_ship
    print(f"decision-owner-check selftest: {checks - fails}/{checks} checks passed")
    return 1 if fails else 0


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    try:
        payload = json.load(sys.stdin)
        out = evaluate(payload)
    except Exception:  # fail open: the mod reads a non-zero exit as "no verdict" and lets the reply through
        return 1
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())

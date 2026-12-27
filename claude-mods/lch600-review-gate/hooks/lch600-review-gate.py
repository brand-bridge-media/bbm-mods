#!/usr/bin/env python3
"""PreToolUse gate: a PR that changes how code is tested, merged or deployed needs an LC-2484 review (LC-2207).

WHAT IT DOES. On a GitHub `create_pull_request`, or an `update_pull_request` that takes a PR out of draft,
it reads what the PR changes (the session's local clone: `git diff --name-status` plus `-U0` hunks; for an
update, the PR's own file list and patches from the connector). A change counts when it matches the repo's
`gate` patterns in hooks/paths.json and is not a pure addition the repo allows (`new_ok`: a brand-new file
such as a new `test-*.yml`; `append_ok`: a file that only gains lines, such as a new row in
`risk_tiers.json`). If anything counts, the PR body must carry a review line:

    LCH-600-Review: request <id> closed          (one per board request)
    LCH-600-Review: skipped <reason>             (urgent; the reason is the record, 10 characters or more)

THE REVIEW RUNS ON THE CROSS-TRACK REQUEST BOARD (LC-2257; LC-2265 moved it off Jira comments). The session
asks the `ci-speed` desk with `ask_track`, rings it, and closes the request once it agrees with the answer.
The board keeps the conversation, the clocks and the 3-response cap, and pauses the request for the operator
past the cap, so this gate no longer counts rounds. For a `request <id>` line this session must have READ that
`track_requests` row (an `execute_sql` result) showing track `ci-speed`, status `closed`, and at least one desk
response, or an operator close. A request the asker closed with no answer is a skip, not a review.

WHY. Operator decision (2026-11-17): every change to how code is tested, merged or deployed is reviewed by
the LCH-600 program (Deploy and CI speed) before a session acts on it. The trigger is the files, not the
project. Operator decision (2026-11-19): the review goes through the request board, because Jira comments
lost state (LC-1991: an accepted answer closed the request and the requester never learned it arrived).

MODE. paths.json `mode`: `shadow` (the default while it beds in) only warns, with a note that starts
`[mod:lch600-review-gate] SHADOW would-deny`, which register.ts toasts so session-close counts it;
`enforce` denies. The CI step that makes this authoritative is LC-2209; the mod is the early warning.

EXEMPT. A PR title that STARTS with an exempt key, or a branch named `<key without the dash>-...` (incidents, LC-2484's
work). Exempt keys come from hooks/exempt.json (`prefixes`: whole projects, `keys`: single tickets; LCH-794); an
unreadable file means LCH only, as before.
WHICH LIST. Before a PR is held, main's current copy of paths.json is fetched and decides; the bundled copy is the
fallback (rules_source.py, bbm-work#2874).
Pushing a branch is never gated: sessions push to save work in an ephemeral container.

WHAT IT CANNOT SEE. A PreToolUse hook gets no transcript, so register.ts records the Supabase reads this gate
needs and hands them over as `transcript_rows`. After a container restart, re-read the row: one query is enough.

FAIL OPEN. Unreadable input, no clone, a failed diff, a bad paths.json or any exception allows the call
and writes one line to stderr (exit 1). A diff it could not read adds a NOT CHECKED note.
Kill switch: `claude plugin disable lch600-review-gate`.

Self-test: python3 lch600-review-gate.py --selftest
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import transcript_reader  # noqa: E402

TAG = "[mod:lch600-review-gate]"
PATHS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "paths.json")
EXEMPT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "exempt.json")
EXEMPT_DEFAULT = (frozenset(), frozenset({"LCH"}))  # (keys, prefixes) when exempt.json cannot be read
EXEMPT_TITLE = re.compile(r"^\s*([A-Z][A-Z0-9]*)-(\d+)\b", re.I)
EXEMPT_BRANCH = re.compile(r"^([a-z][a-z0-9]*?)-?(\d+)(?!\d)", re.I)
EXEMPT_KEY = re.compile(r"^[A-Z][A-Z0-9]*-\d+$", re.I)
# LC-2265: the review is a row on the cross-track request board (LC-2257), so the PR line names that row.
LINE_RE = re.compile(r"^\s*LCH-600-Review:\s*request\s+#?(\d+)\s+closed\b", re.I | re.M)
# A skip carries its reason in the PR body, where anyone reading the PR sees it (it was a Jira comment before).
SKIP_RE = re.compile(r"^\s*LCH-600-Review:\s*skipped\b[\s:,-]*(\S.{9,})$", re.I | re.M)
DESK, REQUEST_TYPE = "ci-speed", "speed-review"  # track_desks.track and its request type
SQL_TOOL = re.compile(r"^mcp__Supabase\w*__execute_sql$")
# One list defines "approved", shared with plan_stage.py (LC-2265 desk item 1).
APPROVED = ("accepted", "ship_after_fixes")
# bbm-work#2874: the desk's one-line answer when main gates none of the files it was asked about ("No review needed: ...",
# with or without the desk's verdict line in front). Its verdict is `accepted` so older mod copies unblock, but nobody
# reviewed anything: it is neither a permit (plan_stage.py) nor a review (missing_evidence). One rule for both; it reads
# the text as stored and as JSON inside JSON, where a line break is backslashes and an n.
_GAP = r"(?:[\s.,;:*_-]|\\+[nrt])*"
NO_REVIEW = _GAP + r"(?:LCH-600-Review:" + _GAP + r"\w+" + _GAP + r")?No review needed\b"
TICKET = re.compile(r"\b([A-Z][A-Z0-9]+)-(\d+)\b")
BRANCH_TICKET = re.compile(r"^([a-z][a-z0-9]*?)-?(\d+)-", re.I)
BOARD_DOC = "scripts/track-requests/README.md (LCH-600 review: .github/MERGE-QUEUE.md)"
STEP_TIMEOUT = 8


# ---- rules data -----------------------------------------------------------------------------------------------------

RULE_KEYS = ("new_ok", "append_ok", "derived")
DISPATCH_TRIGGERS = {"workflow_dispatch", "workflow_call"}
# dispatch_leaf (LC-2209, ci-speed board request 602): the any-workflow widening of dispatch_only. Only a manual
# trigger counts, so a reusable workflow other workflows call (workflow_call, e.g. worker-canary-deploy.yml under 13
# deploy-* callers) never passes, and file names in the rule's `refuse` list (deploy, migration, rotation) stay gated.
LEAF_TRIGGERS = {"workflow_dispatch"}
# dispatch_retire (LC-2209, operator decision 2026-12-20 "fix it, then switch it on"; ci-speed board request 957):
# DELETING a workflow that only a person starts, and that nothing left in the repo names, removes runner load and never
# changes how another PR is tested, merged or deployed (#5846 retired run-jira-archive.yml this way). Not covered, so
# still gated: a schedule (a watchdog or breaker could vanish unseen; it also needs supabase/github_schedules.json,
# which has no pass rule), workflow_call (callers break), any push/PR trigger (#5377), and a file still named anywhere
# on the PR's head (a pg_cron dispatch, a `gh workflow run`, a `uses:`, a lane entry).
RETIRE_TRIGGERS = {"workflow_dispatch"}


def load_rules(path: str = PATHS_FILE) -> dict:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if data.get("mode") not in ("shadow", "enforce"):
        raise ValueError("paths.json: mode must be shadow or enforce")
    _when(str(data.get("shadow_until")) + "T00:00:00+00:00") or _bad("shadow_until must be YYYY-MM-DD")
    if data.get("bash_mode", "shadow") not in ("shadow", "enforce"):
        raise ValueError("paths.json: bash_mode must be shadow or enforce")
    if "bash_shadow_until" in data:
        _when(str(data["bash_shadow_until"]) + "T00:00:00+00:00") or _bad("bash_shadow_until must be YYYY-MM-DD")
    for name, r in [("default", data.get("default"))] + list((data.get("repos") or {}).items()):
        r = r or {}
        for k in ("gate", "ask_seconds"):
            v = r.get(k)
            if not isinstance(v, list) or not all(isinstance(p, str) and p for p in v):
                raise ValueError(f"paths.json: {name}.{k} must be a list of non-empty strings")
        if "not_gated" in r:
            v = r["not_gated"]
            if not isinstance(v, list) or not all(isinstance(p, str) and p for p in v):
                raise ValueError(f"paths.json: {name}.not_gated must be a list of non-empty strings")
        for k in RULE_KEYS:
            if not isinstance(r.get(k), dict):
                raise ValueError(f"paths.json: {name}.{k} must be an object")
        for pat, cfg in list(r["new_ok"].items()) + list(r["append_ok"].items()):
            if not isinstance(cfg, dict) or cfg.get("rule") not in ("dispatch_only", "dispatch_leaf", "lines", "selftest_block", "json_grow"):
                raise ValueError(f"paths.json: {name} {pat}: unknown rule")
        # retire_ok (LC-2209) is optional, so repos without retirements need no empty object.
        if not isinstance(r.get("retire_ok", {}), dict):
            raise ValueError(f"paths.json: {name}.retire_ok must be an object")
        for pat, cfg in (r.get("retire_ok") or {}).items():
            if not isinstance(cfg, dict) or cfg.get("rule") != "dispatch_retire":
                raise ValueError(f"paths.json: {name} retire_ok {pat}: unknown rule")
    return data


def today_ok_for_shadow(rules: dict, today: str | None = None) -> bool:
    """False once shadow mode outlives shadow_until: the selftest then fails, so the enforce decision is not forgotten."""
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return rules["mode"] != "shadow" or today <= str(rules["shadow_until"])


def _bad(msg: str):
    raise ValueError("paths.json: " + msg)


def repo_rules(rules: dict, owner: str, repo: str) -> dict:
    want = f"{owner}/{repo}".lower()
    for name, r in (rules.get("repos") or {}).items():
        if name.lower() == want:
            return r
    return rules["default"]


def _match(path: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def _gated(path: str, r: dict) -> bool:
    """On the gate list and not carved out by `not_gated` (LC-2209: operator mail, report and monitor scripts that
    never change how a PR is tested, merged or deployed; the 2026-12-04 read counted ~23 such false alarms in 55)."""
    return _match(path, r["gate"]) and not _match(path, r.get("not_gated") or [])


def _rule_cfg(path: str, status: str, r: dict) -> dict | None:
    """The pass rule for this change, if any. A dispatch_leaf rule whose `refuse` names this file is no rule at all."""
    cfg = (_rule_for(path, r["new_ok"]) if status == "A" else _rule_for(path, r["append_ok"]) if status == "M"
           else _rule_for(path, r.get("retire_ok") or {}) if status == "D" else None)
    if cfg and cfg.get("rule") in ("dispatch_leaf", "dispatch_retire") and _match(os.path.basename(path), cfg.get("refuse") or []):
        return None
    return cfg


def _rule_for(path: str, mapping: dict) -> dict | None:
    for pat, cfg in mapping.items():
        if fnmatch.fnmatchcase(path, pat):
            return cfg
    return None


def _is_append(removed: list[str], added: list[str]) -> bool:
    """True when every removed line reappears with a trailing comma (a JSON row appended after it)."""
    pool = [a.rstrip() for a in added]
    for r in removed:
        want = r.rstrip() + ","
        if want in pool:
            pool.remove(want)
        else:
            return False
    return True


def workflow_triggers(lines: list[str]) -> set[str] | None:
    """The event names under a workflow's top-level `on:`, or None when there is no readable `on:`."""
    for i, ln in enumerate(lines):
        m = re.match(r"""^(?:on|"on"|'on'|true)\s*:\s*(.*?)\s*(?:#.*)?$""", ln)
        if not m:
            continue
        if m.group(1):  # inline: `on: push`, `on: [push, pull_request]`, `on: {push: ...}`
            return set(re.findall(r"[A-Za-z_]+", m.group(1)))
        body = []
        for nxt in lines[i + 1:]:
            if nxt.strip() == "" or nxt.lstrip().startswith("#"):
                continue
            if not nxt[:1].isspace():
                break
            body.append(nxt)
        if not body:
            return None
        indent = min(len(b) - len(b.lstrip()) for b in body)
        names = set()
        for b in body:
            if len(b) - len(b.lstrip()) == indent:
                k = re.match(r"^\s*-?\s*([A-Za-z_]+)", b)
                if k:
                    names.add(k.group(1))
        return names
    return None


def selftest_block(hunks: list[list[str]]) -> bool:
    """Every added line is a comment, a blank, or part of a `run_one <name> \\` block (the registration shape)."""
    for hunk in hunks:
        cont = False
        for ln in hunk:
            if ln.strip() == "" or ln.lstrip().startswith("#"):
                cont = False
            elif re.match(r"^run_one [\w.-]+ \\$", ln.rstrip()):
                cont = True
            elif ln[:1].isspace() and cont:
                cont = ln.rstrip().endswith("\\")
            else:
                return False
    return True


def json_grow(base_text, head_text, cfg: dict) -> bool:
    """Every `grow` list or map (dotted path, e.g. label_tiers.t1_strict) kept every old entry and only gained;
    every other non-`_` key is unchanged. Growing a strict tier tightens review; shrinking one loosens it."""
    try:
        base, head = json.loads(base_text), json.loads(head_text)
    except (TypeError, ValueError):
        return False
    return (isinstance(base, dict) and isinstance(head, dict)
            and _grow_ok(base, head, set(cfg.get("grow") or []), "", set(cfg.get("shrink") or [])))


def _only_gained(b, h) -> bool:
    """A list kept every old entry; a dict kept every old key and each old value only gained (new keys allowed)."""
    if isinstance(b, list) and isinstance(h, list):
        return all(e in h for e in b)
    if isinstance(b, dict) and isinstance(h, dict):
        return all(k in h and (b[k] == h[k] or _only_gained(b[k], h[k])) for k in b)
    return False


def _only_lost(b, h) -> bool:
    """A list kept no new entry: everything in the head was already in the base (LC-2209 `shrink`)."""
    return isinstance(b, list) and isinstance(h, list) and all(e in b for e in h)


def _grow_ok(base: dict, head: dict, grow: set, prefix: str, shrink: set = frozenset()) -> bool:
    """`shrink` lists may only lose entries (a retired job leaving infra/ops-lane.json; ops_lane_lint still fails a
    live schedule that is missing from the lane). A list in both may gain or lose, one direction per list."""
    for k in set(base) | set(head):
        if k.startswith("_"):
            continue
        path, b, h = prefix + k, base.get(k), head.get(k)
        if path in grow or path in shrink:
            if not ((path in grow and _only_gained(b, h)) or (path in shrink and _only_lost(b, h))):
                return False
        elif any(g.startswith(path + ".") for g in grow | shrink) and isinstance(b, dict) and isinstance(h, dict):
            if not _grow_ok(b, h, grow, path + ".", shrink):
                return False
        elif b != h:
            return False
    return True


def _append_passes(cfg: dict, c: dict) -> bool:
    if not (c.get("removed") or c.get("added")):
        return False  # a modified file with no readable hunks (GitHub omits large patches) is never an append
    rule = cfg["rule"]
    if rule == "lines":
        return _is_append(c.get("removed") or [], c.get("added") or [])
    if rule == "selftest_block":
        return not c.get("removed") and selftest_block(c.get("hunks") or [])
    if rule == "json_grow":
        return json_grow(c.get("base_text"), c.get("head_text"), cfg)
    if rule == "dispatch_only":
        return dispatch_edit(c.get("base_text"), c.get("head_text"))
    if rule == "dispatch_leaf":
        return dispatch_edit(c.get("base_text"), c.get("head_text"), LEAF_TRIGGERS)
    return False


def runs_on(lines: list[str]) -> list[str]:
    """Every `runs-on:` value in a workflow, in order; a block value (list or map on the next lines) is kept as text."""
    out = []
    for i, ln in enumerate(lines):
        m = re.match(r"^(\s*)runs-on\s*:\s*(.*?)\s*(?:#.*)?$", ln)
        if not m:
            continue
        val, ind = m.group(2), len(m.group(1))
        if not val:
            block = []
            for nxt in lines[i + 1:]:
                if nxt.strip() == "" or nxt.lstrip().startswith("#"):
                    continue
                if len(nxt) - len(nxt.lstrip()) <= ind:
                    break
                block.append(nxt.strip())
            val = "\n".join(block)
        out.append(val)
    return sorted(out)


def dispatch_edit(base_text, head_text, allowed=DISPATCH_TRIGGERS) -> bool:
    """An edit to a dispatch-only workflow that keeps it dispatch-only and keeps its runners (LC-2207 replay
    2026-11-24: 20 of 71 would-denies were a feature's own test-*/run-* job edited in place). New triggers or a
    changed `runs-on` (runner capacity) stay gated; production-write risk is T2 and independent review, not this gate.
    A side that cannot be read (connector path) is never an edit we can judge, so it stays gated."""
    if not base_text or not head_text:
        return False
    base, head = base_text.splitlines(), head_text.splitlines()
    tb, th = workflow_triggers(base), workflow_triggers(head)
    rb = runs_on(base)
    # No runs-on line on either side proves nothing about runners (a reusable-workflow call, or no jobs at all), so it
    # fails closed rather than counting "none == none" as unchanged (independent review on PR #4626).
    return bool(tb) and bool(th) and tb <= allowed and th <= allowed and bool(rb) and rb == runs_on(head)


def retire_passes(c: dict) -> bool:
    """A deleted workflow that only a person could start (RETIRE_TRIGGERS) and that the head no longer names
    (`referenced` is False only when a search ran and found nothing). Unreadable base or no search: gated."""
    t = workflow_triggers((c.get("base_text") or "").splitlines())
    return bool(t) and t <= RETIRE_TRIGGERS and c.get("referenced") is False


def head_names(run, ref: str, name: str, top: str | None = None) -> bool | None:
    """Does any file on `ref` still name `name`? None when the search could not run (counts as named)."""
    argv = (["git", "-C", top] if top else ["git"]) + ["grep", "-l", "-F", name, ref]
    rc, out = run(argv)
    return bool(out.strip()) if rc in (0, 1) else None


def _shrink_ok_names(c: dict, deleted: set) -> bool:
    """`shrink` entries may only leave a lane together with their deleted workflow file (board request 957 item 1c)."""
    try:
        b, h = json.loads(c.get("base_text") or ""), json.loads(c.get("head_text") or "")
    except ValueError:
        return False
    if not isinstance(b, dict) or not isinstance(h, dict):
        return False
    gone = set()
    for k in c.get("shrink_keys") or ():
        bl, hl = b.get(k), h.get(k)
        if isinstance(bl, list) and isinstance(hl, list):
            gone |= {str(e) for e in bl if e not in hl}
    return gone <= deleted


def _new_passes(cfg: dict, c: dict) -> bool:
    if cfg["rule"] in ("dispatch_only", "dispatch_leaf"):
        t = workflow_triggers(c.get("added") or [])
        return bool(t) and t <= (DISPATCH_TRIGGERS if cfg["rule"] == "dispatch_only" else LEAF_TRIGGERS)
    return False


def gated_changes(changes: list[dict], r: dict) -> list[str]:
    """Paths among `changes` that need a review. A change: {path, status A/M/D/R, removed, added, hunks,
    base_text, head_text}; the text fields are read only for files whose rule needs them."""
    paths = {c["path"] for c in changes}
    deleted = {os.path.basename(c["path"]) for c in changes
               if c["status"] == "D" and c["path"].startswith(".github/workflows/")}
    out = []
    for c in changes:
        path, status = c["path"], c["status"]
        if not _gated(path, r):
            continue
        gen = (r["derived"].get(path) or {}).get("generator")
        if gen and gen not in paths:
            continue  # generated output: its inputs are judged on their own, and `quick` refuses a hand edit
        cfg = _rule_cfg(path, status, r)
        if cfg and cfg.get("shrink") and not _shrink_ok_names(dict(c, shrink_keys=cfg["shrink"]), deleted):
            out.append(path)
            continue
        if cfg and (_new_passes(cfg, c) if status == "A" else retire_passes(c) if status == "D"
                    else _append_passes(cfg, c)):
            continue
        out.append(path)
    return out


def needs_content(path: str, status: str, r: dict) -> tuple[bool, bool]:
    """(read the hunks, read the base and head text) for this file under these rules."""
    if not _gated(path, r):
        return False, False
    cfg = _rule_cfg(path, status, r)
    return (bool(cfg) and status != "D",
            bool(cfg and (cfg["rule"] in ("json_grow", "dispatch_retire")
                          or (status == "M" and cfg["rule"] in ("dispatch_only", "dispatch_leaf")))))


def payload_rules(payload: dict, rules: dict) -> dict:
    """The rules of the repo a create/update PR call names."""
    inp = payload.get("tool_input") or {}
    return repo_rules(rules, str(inp.get("owner") or ""), str(inp.get("repo") or ""))


def load_exempt(path: str = EXEMPT_FILE) -> tuple[frozenset, frozenset]:
    """(exact ticket keys, project prefixes), upper-case. Any problem with the file gives the old LCH-only default."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        keys, prefixes = data["keys"], data["prefixes"]
        if not (isinstance(keys, list) and isinstance(prefixes, list)):
            return EXEMPT_DEFAULT
        if not all(isinstance(k, str) and EXEMPT_KEY.match(k.strip()) for k in keys):
            return EXEMPT_DEFAULT
        if not all(isinstance(p, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", p.strip()) for p in prefixes):
            return EXEMPT_DEFAULT
        return frozenset(k.strip().upper() for k in keys), frozenset(p.strip().upper() for p in prefixes)
    except Exception:  # noqa: BLE001 - fail safe: never break the hook over this file
        return EXEMPT_DEFAULT


def is_exempt(title, head, exempt: tuple[frozenset, frozenset] | None = None) -> bool:
    keys, prefixes = exempt if exempt is not None else load_exempt()
    branch = str(head or "").split(":", 1)[-1].strip()
    for m in (EXEMPT_TITLE.match(str(title or "")), EXEMPT_BRANCH.match(branch)):
        if m and (m.group(1).upper() in prefixes or f"{m.group(1)}-{m.group(2)}".upper() in keys):
            return True
    return False


def review_lines(body: str) -> list[tuple[str, str]]:
    """("request", "<id>") per `LCH-600-Review: request <id> closed`, ("skipped", "<reason>") per skip line."""
    body = body or ""
    return ([("request", n) for n in LINE_RE.findall(body)]
            + [("skipped", why.strip()) for why in SKIP_RE.findall(body)])


# ---- board evidence -------------------------------------------------------------------------------------------------

def board_rows(text: str) -> list[dict]:
    """Every JSON object that looks like a track_requests row (has `id` and `status`) in an execute_sql result.

    The Supabase connector wraps the rows as a JSON array inside a `result` string, between untrusted-data tags, so
    this scans for arrays rather than trusting one shape. A result it cannot read gives nothing, never a pass."""
    outer = _json(text)
    if isinstance(outer, dict) and isinstance(outer.get("result"), str):
        text = outer["result"]
    found, dec, i = [], json.JSONDecoder(), 0
    while True:
        i = text.find("[", i)
        if i < 0:
            return found
        try:
            val, end = dec.raw_decode(text, i)
        except ValueError:
            i += 1
            continue
        if isinstance(val, list):
            found += [r for r in val if isinstance(r, dict) and "id" in r and "status" in r]
        i = end


def _when(s) -> datetime | None:
    try:
        return datetime.fromisoformat(str(s))
    except (TypeError, ValueError):
        return None


def _json(text: str):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def evidence(rows: list[dict]) -> dict[str, dict]:
    """Request id -> the LAST board row this session read for it (later reads win: a request moves on)."""
    seen: dict[str, dict] = {}
    for name, inp, text in transcript_reader.tool_calls_with_results(rows):
        rid = read_id(str((inp if isinstance(inp, dict) else {}).get("query") or ""))
        if not SQL_TOOL.match(name or "") or rid is None:
            continue
        for r in board_rows(text):
            if str(r["id"]) != rid:  # the row must be the one the query asked for (desk item 2a)
                continue
            seen[str(r["id"])] = r
    return seen


def _count(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


READ_ROW = ("select r.id, r.track, r.ticket_key, r.status, r.responses, r.closed_by, r.asked_by_session, "
            "m.author_session as answered_by, m.payload->>'verdict' as verdict, left(m.body, 200) as answer "
            "from public.track_requests r left join lateral (select author_session, payload, body from public.track_request_messages where request_id = "
            "r.id and kind = 'response' order by seq desc limit 1) m on true where r.id = {id};")


def _norm(q: str) -> str:
    return re.sub(r"\s+", " ", q).strip().rstrip(";").strip()


READ_ROW_EXACT = re.compile("^" + re.escape(_norm(READ_ROW)).replace(re.escape("{id}"), r"(\d+)") + "$")


def read_id(query: str) -> str | None:
    """The request id when `query` is exactly READ_ROW (whitespace and a trailing `;` aside), else None.

    An allowlist of one text, not a denylist: aliases, casts, functions, comments or a second statement can each make
    a hand-written SELECT print a good-looking row, so any other query is no board read (LC-2265 desk round 2)."""
    m = READ_ROW_EXACT.match(_norm(query))
    return m.group(1) if m else None


def pr_tickets(title, head) -> set[str]:
    """Jira keys the PR names: any KEY-N in its title, and the key a `lc2265-...` branch starts with."""
    keys = {f"{a}-{n}" for a, n in TICKET.findall(str(title or ""))}
    m = BRANCH_TICKET.match(str(head or "").split(":", 1)[-1].strip())
    if m:
        keys.add(f"{m.group(1).upper()}-{m.group(2)}")
    return keys


def missing_evidence(lines: list[tuple[str, str]], rows: list[dict], tickets: set[str] | None = None) -> list[str]:
    seen = evidence(rows)
    gaps = []
    for kind, val in lines:
        if kind == "skipped":
            continue  # the reason in the PR body is the record; review_lines already required one
        row = seen.get(val)
        read = "`" + READ_ROW.format(id=val) + "`"
        if row is None:
            gaps.append(f"request {val}: this session has not read it from the board. Run {read}")
            continue
        if row.get("track") != DESK:
            gaps.append(f"request {val}: it went to the `{row.get('track')}` desk, not `{DESK}` (read it with {read}, "
                        "which returns the track)")
            continue
        status = row.get("status")
        if status == "open":
            gaps.append(f"request {val}: still open, waiting on the desk. Wait for its ring back (the board marks a "
                        "late desk overdue), then re-read the row")
        elif status == "responded":
            gaps.append(f"request {val}: the desk has answered. Read it (`select seq, kind, body, link from "
                        f"public.track_request_messages where request_id = {val} order by seq;`), then "
                        f"`select public.close_request({val}, '<your session id>', '<one-line resolution>');` or "
                        "follow_up, and re-read the row")
        elif status == "paused":
            gaps.append(f"request {val}: paused after the desk's last allowed response, so the operator decides. Post "
                        "the follow_up's tell_operator text as NEEDS YOU; their ruling (rule_on_request) closes or "
                        "re-opens it")
        elif status != "closed":
            gaps.append(f"request {val}: status `{status}` is not closed")
        elif row.get("closed_by") == "operator":
            pass  # the operator's ruling closes it whatever the desk said
        elif _count(row.get("responses")) < 1:
            gaps.append(f"request {val}: closed with no answer from the desk. That is a skip, not a review: use "
                        "`LCH-600-Review: skipped <reason>`")
        elif not {"verdict", "answered_by", "answer"} <= set(row):
            gaps.append(f"request {val}: the read does not show the desk's verdict and who gave it. Re-read it with {read}")
        elif row.get("verdict") not in APPROVED:
            gaps.append(f"request {val}: the desk's last answer is `{row.get('verdict')}`, not accepted or "
                        "ship_after_fixes. Closing it does not turn that into an approval: fix what it asked, then "
                        f"`follow_up({val}, ...)` for a re-check")
        elif re.match(NO_REVIEW, str(row.get("answer") or ""), re.I):
            gaps.append(f"request {val}: the desk answered `No review needed` for the files it was asked about, so nobody "
                        f"reviewed this PR, and main's list gates files it changes. `follow_up({val}, ...)` naming those "
                        "files and the branch for a real review")
        elif not row.get("answered_by") or row.get("answered_by") == row.get("asked_by_session"):
            gaps.append(f"request {val}: the answer was written by the session that asked. The desk answers, not "
                        "the asker")
        elif tickets is not None and row.get("ticket_key") not in tickets:
            gaps.append(f"request {val}: it was asked for `{row.get('ticket_key')}`, but this PR names "
                        f"{', '.join(sorted(tickets)) or 'no ticket'} in its title or branch. Cite this PR's own "
                        "request, or put its ticket key in the title")
    return gaps


# ---- the decision ---------------------------------------------------------------------------------------------------

def flow_text(files: list[str], ask_seconds: bool = False) -> str:
    shown = ", ".join(files[:6]) + (f" and {len(files) - 6} more" if len(files) > 6 else "")
    return (
        f"This PR changes how code is tested, merged or deployed ({shown}), so the Deploy and CI speed desk "
        f"(LC-2484) reviews it first (operator decision 2026-11-17, LC-2207). Pushing the branch is fine. The review "
        f"runs on the cross-track request board: {BOARD_DOC}.\n"
        f"1. Ask: `select public.ask_track('{DESK}', '{REQUEST_TYPE}', '<what changes and why, the files, the "
        "expected effect on PR wait time, links to the stories and the branch>', '<your session id>', "
        "'<ticket key>', p_asker_track => '<your project desk, e.g. tools-services>');` Your session id: get_session "
        "with no arguments. The project desk is required (LC-2321).\n"
        "2. Ring the desk: send the result's `ring.message` to `ring.session_id` with send_message, then "
        "`select public.mark_delivered(<request_id>, true);` (the track-doorbell mod holds the turn until you do). "
        "Never ask the operator to relay it.\n"
        "3. Wait for the desk's ring back. Set one send_later check-in at the result's `answer_due_at`; no polling.\n"
        "4. Read the answer (`select seq, kind, body, link from public.track_request_messages where request_id = <id> "
        "order by seq;`). Agree: `select public.close_request(<id>, '<your session id>', '<one-line resolution>');`. "
        "Disagree: `select public.follow_up(<id>, '<your session id>', '<your evidence>');` and wait again. The desk "
        "answers at most 3 times; a follow-up after that pauses the request and the board emails the operator: post "
        "its `tell_operator` text as NEEDS YOU.\n"
        f"5. Read the closed row (`{READ_ROW.format(id='<id>')}`), add `LCH-600-Review: request <id> closed` to the "
        "PR body, and repeat this call.\n"
        "A T2 PR: finish this review before the approval request goes out, so the operator approves once. Urgent: "
        "`LCH-600-Review: skipped <reason, 10 characters or more>`. A PR titled with an LCH or HEALTH-<issue#> key is exempt."
        + ("\nThis PR adds or changes a check that runs on every PR: the question must state the seconds it adds "
           "per PR and which existing check it folds into or retires (LCH-620)." if ask_seconds else "")
    )


def decide(payload: dict, changes: list[dict] | None, rules: dict) -> dict | None:
    """The hook answer, or None to allow silently. `changes` None = what the PR changes could not be read."""
    inp = payload.get("tool_input") or {}
    if is_exempt(inp.get("title"), inp.get("head")):
        return None
    if changes is None:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext":
                f"{TAG} NOT CHECKED: could not read what this PR changes. If it touches CI, CD, deploy or "
                f"test-runner files it still needs an LC-2484 review (LC-2207). Protocol: {BOARD_DOC}."}}
    # LC-2207 waived: a missing owner/repo falls to the default rules either way ("" or "None"), an equivalent mutant.
    r = payload_rules(payload, rules)
    hit = gated_changes(changes, r)
    if not hit:
        return None
    lines = review_lines(str(inp.get("body") or ""))
    if not lines:
        reason = flow_text(hit, any(_match(h, r["ask_seconds"]) for h in hit))
    else:
        gaps = missing_evidence(lines, transcript_reader.rows_for(payload), pr_tickets(inp.get("title"), inp.get("head")))
        if not gaps:
            return None
        reason = ("The PR body names an LC-2484 review, but this session's board reads do not show it closed. "
                  "Missing:\n- " + "\n- ".join(gaps) + "\nThen repeat the call. Procedure: " + BOARD_DOC)
    if rules.get("mode") == "enforce":
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": f"{TAG} {reason}\nNothing was sent."}}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext":
            f"{TAG} SHADOW would-deny (the gate is in shadow mode, so the call goes through; follow the "
            f"protocol anyway): {reason}"}}


# ---- reading what a PR changes --------------------------------------------------------------------------------------

def _run(argv: list) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=STEP_TIMEOUT)
        return r.returncode, r.stdout
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def same_repo(url: str, owner: str, repo: str) -> bool:
    u = (url or "").strip().lower().rstrip("/")
    u = u[:-4] if u.endswith(".git") else u
    want = f"{owner}/{repo}".lower()
    return bool(owner and repo) and (u.endswith("/" + want) or u.endswith(":" + want))


def find_checkout(owner: str, repo: str, run=_run) -> str | None:
    cands = []
    rc, out = run(["git", "-C", os.getcwd(), "rev-parse", "--show-toplevel"])
    if rc == 0 and out.strip():
        cands.append(out.strip())
    home = os.environ.get("HOME") or ""
    # LC-2207 waived: `and repo` is belt and braces; same_repo() already refuses an empty repo, an equivalent mutant.
    cands += [os.path.join(p, repo) for p in (os.getcwd(), home, "/home/user", "/home/claude") if p and repo]
    for top in dict.fromkeys(cands):
        rc, url = run(["git", "-C", top, "remote", "get-url", "origin"])
        if rc == 0 and same_repo(url, owner, repo):
            return top
    return None


def parse_hunks(patch: str) -> tuple[list[str], list[str], list[list[str]]]:
    """(removed, added, added lines per hunk) of a unified diff, headers skipped."""
    removed, added, hunks = [], [], []
    for ln in (patch or "").splitlines():
        if ln.startswith(("+++", "---")):
            continue
        if ln.startswith("@@") or not hunks:
            hunks.append([])  # the @@ line itself starts with neither - nor +, so it is skipped below
        if ln.startswith("-"):
            removed.append(ln[1:])
        elif ln.startswith("+"):
            added.append(ln[1:])
            hunks[-1].append(ln[1:])
    return removed, added, [h for h in hunks if h]


def _change(path: str, status: str, patch: str = "") -> dict:
    removed, added, hunks = parse_hunks(patch)
    return {"path": path, "status": status, "removed": removed, "added": added, "hunks": hunks,
            "base_text": None, "head_text": None}


def changes_from_git(top: str, base: str, ref: str, r: dict, run=_run) -> list[dict] | None:
    rng = f"origin/{base}...{ref}"
    rc, out = run(["git", "-C", top, "diff", "--name-status", "--no-renames", rng])
    if rc != 0:
        return None
    # The "before" text comes from where the branch left main, the same point the file list is measured from. The newest
    # main also holds entries other PRs added since, so an add-only branch looked as if it removed them (HEALTH-1152).
    rc, mb = run(["git", "-C", top, "merge-base", f"origin/{base}", ref])
    fork = mb.strip() if rc == 0 else ""
    changes = []
    for ln in out.splitlines():
        parts = ln.split("\t")
        if len(parts) < 2:
            continue
        c = _change(parts[-1], parts[0][:1])
        hunks, texts = needs_content(c["path"], c["status"], r)
        if hunks:
            rc, patch = run(["git", "-C", top, "diff", "-U0", rng, "--", c["path"]])
            if rc != 0:
                return None
            c = _change(c["path"], c["status"], patch)
        if texts:
            # An unreadable side comes back as empty text, which json_grow refuses, so the file stays gated. No fork
            # point: never ask git, because `git show :<path>` reads the staged copy (the branch's own) and would pass.
            c["base_text"] = run(["git", "-C", top, "show", f"{fork}:{c['path']}"])[1] if fork else ""
            c["head_text"] = run(["git", "-C", top, "show", f"{ref}:{c['path']}"])[1]
        if c["status"] == "D" and texts:
            c["referenced"] = head_names(run, ref, os.path.basename(c["path"]), top)
        changes.append(c)
    return changes


def changed_files(payload: dict, r: dict, run=_run) -> list[dict] | None:
    """What the PR changes: the connector's file list when register.ts supplied one, else the local clone."""
    supplied = payload.get("pr_files")
    if isinstance(supplied, list):
        status = {"added": "A", "removed": "D", "modified": "M", "renamed": "R", "changed": "M", "copied": "A"}
        out = []
        for f in supplied:
            if not isinstance(f, dict) or not f.get("filename"):
                return None
            out.append(_change(str(f["filename"]), status.get(str(f.get("status")), "M"), str(f.get("patch") or "")))
        return out  # base/head text is not read here, so a json_grow file stays gated on this path
    inp = payload.get("tool_input") or {}
    top = find_checkout(str(inp.get("owner") or ""), str(inp.get("repo") or ""), run)
    branch = str(inp.get("head") or "").split(":", 1)[-1].strip()
    base = str(inp.get("base") or "main").strip() or "main"
    if not top or not branch:
        return None
    # Diff what the PR will contain: the PUSHED branch against the CURRENT base, both fetched now. A local branch
    # of the same name can be stale (project threads reuse branch names) and a stale origin/<base> widens the
    # three-dot diff to other people's merges; both misfired in shadow (LC-2207 comment 194233). No fetch, no guess.
    rc, _ = run(["git", "-C", top, "fetch", "-q", "origin", base, branch])
    if rc != 0:
        return None
    return changes_from_git(top, base, f"origin/{branch}", r, run)


def replay(since: str, rules: dict, owner: str = "brand-bridge-media", repo: str = "bbm-infrastructure",
           run=_run) -> list[tuple[str, list[str]]]:
    """The merges to origin/main since `since` that these rules would gate: the shadow-mode count (LC-2207).

    Run from a clone of the repo: python3 lch600-review-gate.py --replay --since 2026-11-17"""
    r = repo_rules(rules, owner, repo)
    rc, log = run(["git", "log", "origin/main", f"--since={since}", "--format=%H%x09%s"])
    out = []
    for ln in log.splitlines() if rc == 0 else []:
        sha, _, subject = ln.partition("\t")
        rc, ns = run(["git", "diff", "--name-status", "--no-renames", f"{sha}^", sha])
        changes = []
        for row in ns.splitlines() if rc == 0 else []:
            parts = row.split("\t")  # a junk row becomes an ungated path, so it needs no guard here
            c = _change(parts[-1], parts[0][:1])
            hunks, texts = needs_content(c["path"], c["status"], r)
            if hunks:
                c = _change(c["path"], c["status"], run(["git", "diff", "-U0", f"{sha}^", sha, "--", c["path"]])[1])
            if texts:
                c["base_text"] = run(["git", "show", f"{sha}^:{c['path']}"])[1]
                c["head_text"] = run(["git", "show", f"{sha}:{c['path']}"])[1]
            if c["status"] == "D" and texts:
                c["referenced"] = head_names(run, sha, os.path.basename(c["path"]))
            changes.append(c)
        hit = gated_changes(changes, r)
        if hit and not is_exempt(subject, ""):
            out.append((subject, hit))
    return out


# ---- the same gate on `gh api` (LC-2209) ------------------------------------------------------------------------------
# The org retired the GitHub MCP server (2026-12), so sessions open PRs with `gh api repos/O/R/pulls` and leave draft
# with `gh api -X POST repos/O/R/pulls/N/ccr/ready_for_review` through Bash. A gate that watched only the MCP tools
# stopped seeing them: 58 of the 74 would-denies in the 2026-12-18 read had no review line, and nothing had warned.

GH_HINT = re.compile(r"\bgh\b[^\n]*\bapi\b[^\n]*pulls")
GH_PR_HINT = re.compile(r"\bgh\b[^\n]*\bapi\b[^\n]*(?:-X\s*POST|--method[ =]POST|ready_for_review|\s-[fF]\s|--input)")
# `gh api` as words of a command (`FOO=1 sudo timeout 5 gh api ...`), not inside quoted text or a heredoc
GH_CMD = re.compile(r"(?:^|[;&|(\n])\s*(?!(?:echo|printf|grep|rg|git)\b)[^;&|\n'\"]*?(?:^|\s|/)gh\s+api\b")  # `gh api` where a command starts, not inside text
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2[ \t]*(?=\n|$)", re.S)
GH_PULLS = re.compile(r"^(?:/?repos/)([^/\s]+)/([^/\s]+)/pulls(?:/(\d+)((?:/ccr)?/ready_for_review)?)?/?$")


def _segments(command: str) -> list[list[str]]:
    """The commands of a shell line, split on ;, &&, ||, | and newlines (an unparseable line gives none)."""
    import shlex
    try:
        lex = shlex.shlex(command.replace("\\\n", " "), posix=True, punctuation_chars=";&|\n")
        lex.whitespace, lex.whitespace_split = " \t\r", True
        toks = list(lex)
    except ValueError:
        return []
    out, cur = [], []
    for t in toks + [";"]:
        if t and set(t) <= set(";&|\n"):
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(t)
    return out


PRINTERS = ("echo", "printf", "grep", "rg", "git")  # commands that take `gh api` as text, never run it


def _launched(seg: list[str]) -> list[str]:
    """The segment from its `gh api` words on, whatever launches it (VAR=value, sudo, env, nice, timeout 5, ...);
    the segment unchanged when it has none. Any launcher counts, so an unlisted one cannot hide a call (review 7169)."""
    if seg and os.path.basename(seg[0]) in PRINTERS:
        return seg
    for i in range(len(seg) - 1):
        if os.path.basename(seg[i]) == "gh" and seg[i + 1] == "api":
            return seg[i:]
    return seg


def _is_gh_api(seg: list[str]) -> bool:
    seg = _launched(seg)
    return len(seg) >= 2 and os.path.basename(seg[0]) == "gh" and seg[1] == "api"


def _gh_api_args(command: str) -> list[list[str]]:
    """The argument lists of every `gh api ...` in a shell command line."""
    return [_launched(seg)[2:] for seg in _segments(command) if _is_gh_api(seg)]


def _before(command: str, args: list[str], cwd: str | None) -> tuple[str | None, list[list[str]]]:
    """(the directory a `gh api` call runs in, the other commands that run before it in the same line).
    LC-2209 board 1596: a body file written earlier in the same line, or a PR edited or pushed just before
    ready_for_review, is not on disk or on GitHub yet when the hook runs, so those calls are NOT CHECKED, never denied."""
    earlier = []
    for seg in _segments(command):
        if _is_gh_api(seg) and _launched(seg)[2:] == args:
            break
        if seg[0] == "cd" and len(seg) == 2 and cwd is not None and not re.search(r"[$`~*?]", seg[1]):
            cwd = os.path.normpath(os.path.join(cwd, seg[1]))
        elif seg[0] == "cd":
            cwd = None  # cd to somewhere the hook cannot know (a variable, ~, a bare cd)
        else:
            earlier.append(seg)
    return cwd, earlier


def _written_before(name: str, earlier: list[list[str]]) -> bool:
    """A file an earlier command in the line may write (it names the file): its text is not there yet."""
    base = os.path.basename(name)  # a whole file name (`> nl.md`, `>sub/nl.md`), never a part of one (`other_nl.md`)
    return any(os.path.basename(tok.lstrip("0123456789<>&")) == base for seg in earlier for tok in seg)


def _changes_pr_before(earlier: list[list[str]]) -> bool:
    """An earlier `gh` or `git` command (a body PATCH, a push) changes what the ready PR holds before it runs."""
    return any(os.path.basename(tok) in ("gh", "git") for seg in earlier for tok in seg)


SHELL_EXPANSION = re.compile(r"[$`]")  # "$BODY", "$(cat f)", `cat f`: the text only exists once the shell runs


def _field_value(v: str, cwd: str | None) -> str | None:
    """A -F/-f value; `@file` is read from disk (None when unreadable, `@-` is stdin and cannot be seen)."""
    if v.startswith("@"):
        if v == "@-" or cwd is None:
            return None
        try:
            with open(os.path.join(cwd, v[1:]), encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return None
    return v


def parse_gh_pr(command: str, cwd: str) -> dict | None:
    """{kind: create|ready, owner, repo, number, fields} for a `gh api` PR create or ready_for_review, else None.
    A body that cannot be read (stdin, missing file) comes back as fields['body'] = None."""
    for args in _gh_api_args(command):
        here, earlier = _before(command, args, cwd)
        method, path, fields, i = None, None, {}, 0
        while i < len(args):
            a = args[i]
            if a in ("-X", "--method") and i + 1 < len(args):
                method, i = args[i + 1].upper(), i + 2
                continue
            if a.startswith("--method="):
                method = a.split("=", 1)[1].upper()
            elif a == "--input" and i + 1 < len(args):
                fields["body"], i = None, i + 2  # a JSON body file or stdin: the gate does not parse it (CI judges it)
                continue
            elif a in ("-f", "-F", "--field", "--raw-field") and i + 1 < len(args):
                k, _, v = args[i + 1].partition("=")
                if SHELL_EXPANSION.search(v):
                    fields[k] = None
                elif a in ("-F", "--field"):
                    seen = not (v.startswith("@") and _written_before(v[1:], earlier))
                    fields[k] = _field_value(v, here if seen else None)
                else:
                    fields[k] = v
                i += 2
                continue
            elif not a.startswith("-") and path is None:
                path = a
            i += 1
        m = GH_PULLS.match(path or "")
        if not m:
            continue
        owner, repo, number, ready = m.groups()
        if ready and (method or "GET") in ("POST", "PUT"):  # the ccr route takes POST; PUT kept for a direct form
            return {"kind": "ready", "owner": owner, "repo": repo, "number": number, "fields": fields,
                    "unseen": _changes_pr_before(earlier)}
        if not number and (method or ("POST" if fields else "GET")) == "POST":
            kind = "draft" if fields.get("draft") == "true" else "create"
            if "draft" in fields and fields["draft"] is None:  # draft="$DRAFT": may be a draft, cannot know (review 7169)
                fields["body"] = None
            return {"kind": kind, "owner": owner, "repo": repo, "number": None, "fields": fields}
    return None


def _resolve_placeholders(owner: str, repo: str, cwd: str, run=_run) -> tuple[str, str]:
    """gh fills {owner}/{repo} from the current checkout's origin; do the same."""
    if owner != "{owner}" and repo != "{repo}":
        return owner, repo
    rc, url = run(["git", "-C", cwd, "remote", "get-url", "origin"])
    m = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?/?$", url.strip()) if rc == 0 else None
    return (m.group(1), m.group(2)) if m else (owner, repo)


def gh_payload(payload: dict, run=_run) -> dict | None:
    """Turn a Bash `gh api` PR call into the payload the MCP path already judges, or None when it is not one.
    create: tool_input from the fields; ready: the PR's head, title, body and files read with `gh api` now."""
    cmd = str((payload.get("tool_input") or {}).get("command") or "")
    cwd = str(payload.get("cwd") or os.getcwd())
    g = parse_gh_pr(cmd, cwd)
    if not g:
        return None
    if g["kind"] == "draft":
        return {"draft": True}  # a draft is still being worked on; leaving draft is the gated move
    owner, repo = _resolve_placeholders(g["owner"], g["repo"], cwd, run)
    base = {k: v for k, v in payload.items() if k not in ("tool_name", "tool_input")}
    if g["kind"] == "create":
        f = g["fields"]
        inp = {"owner": owner, "repo": repo, "head": f.get("head") or "", "base": f.get("base") or "main",
               "title": f.get("title") or "", "body": f.get("body")}
        return {**base, "tool_name": "Bash:gh-create-pr", "tool_input": inp, "body_unreadable": f.get("body") is None}
    if g.get("unseen"):  # something earlier in the line (a PATCH of the body, a push) changes what GitHub holds
        return {**base, "tool_name": "Bash:gh-ready-pr", "tool_input": {"owner": owner, "repo": repo}, "unreadable": True}
    rc, pr = run(["gh", "api", f"repos/{owner}/{repo}/pulls/{g['number']}"])
    try:
        pr = json.loads(pr) if rc == 0 else None
    except ValueError:
        pr = None
    if not isinstance(pr, dict):
        return {**base, "tool_name": "Bash:gh-ready-pr", "tool_input": {"owner": owner, "repo": repo}, "unreadable": True}
    # The files come from the local clone like a create (changed_files), not GitHub's list, so the before and after
    # text of a file whose rule reads it (json_grow, dispatch_retire) is judged as CI judges it (board 1596, #7156).
    inp = {"owner": owner, "repo": repo, "head": str((pr.get("head") or {}).get("ref") or ""),
           "base": str((pr.get("base") or {}).get("ref") or "main"),
           "title": str(pr.get("title") or ""), "body": str(pr.get("body") or "")}
    return {**base, "tool_name": "Bash:gh-ready-pr", "tool_input": inp}


def bash_rules(rules: dict) -> dict:
    """The `gh api` path runs in its own mode (board request 957: new matching runs in shadow for 7 days first)."""
    return dict(rules, mode=rules.get("bash_mode", "shadow"), shadow_until=rules.get("bash_shadow_until", "1970-01-01"))


def bash_decide(payload: dict, rules: dict, run=_run) -> dict | None:
    """The answer for a Bash call: None for anything that is not a `gh api` PR create or ready_for_review.
    A PR call whose body or files cannot be read is NOT CHECKED (a note, never a pass); the CI step still judges it."""
    # A heredoc body is text (a script, a PR body), not commands: a `gh api` named inside it is not a call (live, 12-27).
    cmd = HEREDOC.sub("<<heredoc", str((payload.get("tool_input") or {}).get("command") or ""))
    # LC-2209 waived: a cost guard (register.ts pre-filters the same way); without it parse_gh_pr still answers None.
    if not GH_HINT.search(cmd):
        return None
    g = gh_payload(dict(payload, tool_input={"command": cmd}), run)  # gh_payload reads only the command
    if g is not None and g.get("draft"):
        return None
    if g is None:
        if GH_PR_HINT.search(cmd) and GH_CMD.search(cmd):
            return decide({"tool_input": {}}, None, rules)  # looks like a PR call we could not parse
        return None
    if g.get("unreadable") or g.get("body_unreadable"):
        return decide(g, None, bash_rules(rules))
    r = payload_rules(g, rules)
    return decide(g, changed_files(g, r, run), bash_rules(rules))


def remembered(run):
    """The same git question is asked once: a PR is judged with two lists, and must not be fetched twice."""
    seen: dict = {}

    def ask(argv: list) -> tuple[int, str]:
        key = tuple(argv)
        if key not in seen:
            seen[key] = run(argv)
        return seen[key]
    return ask


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        tool = str(payload.get("tool_name") or "")
        rules, run = load_rules(), remembered(_run)

        def answer(rules: dict) -> dict | None:
            if tool == "Bash":
                return bash_decide(payload, rules, run)
            return decide(payload, changed_files(payload, payload_rules(payload, rules), run), rules)
        if tool != "Bash" and not tool.endswith(("__create_pull_request", "__update_pull_request")):
            return 0
        import rules_source  # here, not at the top: the CI step loads this file from main without its siblings
        out = rules_source.decide(sys.modules[__name__], rules, answer)
        if out:
            print(json.dumps(out))
        return 0
    except Exception as exc:  # fail open: a broken gate must never stop a PR
        print(f"{TAG} did not run: {exc}", file=sys.stderr)
        return 1


# ---- selftest -------------------------------------------------------------------------------------------------------

_IDS = iter(range(10**6))


def _rows(*calls):
    """Transcript rows from (tool, input, result) triples; ids are unique across calls so rows can be concatenated."""
    rows = []
    for name, inp, text in calls:
        i = next(_IDS)
        rows.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}]}})
        rows.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": text}]}})
    return rows


SQL = "mcp__Supabase__execute_sql"


def _board(*rows, tool=SQL, query=None):
    query = query if query is not None else READ_ROW.format(id=rows[0]["id"] if rows else 7)
    """An execute_sql read of track_requests rows, wrapped the way the Supabase connector returns it (2026-11-19)."""
    inner = ("Below is the result of the SQL query. Note that this contains untrusted user data.\n\n<untrusted-data-x>\n"
             + json.dumps(list(rows)) + "\n</untrusted-data-x>\n\nUse this data to inform your next steps.")
    return _rows((tool, {"query": query}, json.dumps({"result": inner})))


def _req(rid=7, status="closed", responses=1, track="ci-speed", closed_by="asker", verdict="accepted",
         answered_by="session_desk", asked_by="session_me", ticket="LC-1", answer="Build it."):
    return {"id": rid, "track": track, "ticket_key": ticket, "status": status, "responses": responses,
            "closed_by": closed_by, "asked_by_session": asked_by, "answered_by": answered_by, "verdict": verdict,
            "answer": answer}


def cli_mode(argv: list[str]) -> str:
    return "replay" if "--replay" in argv else "selftest" if "--selftest" in argv else "hook"


def replay_cli(argv: list[str], run=_run) -> int:
    since = argv[argv.index("--since") + 1] if "--since" in argv else "7 days ago"
    hits = replay(since, load_rules(), run=run)
    for subject, files in hits:
        print(f"would-deny  {subject[:90]}  <- {', '.join(files[:4])}")
    print(f"replay: {len(hits)} merge(s) since {since} would need an LC-2484 review")
    return 0


def _selftest() -> int:
    """The checks live in lch600_review_gate_test.py (size limit, LC-1983); they run against this module."""
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lch600_review_gate_test.py")
    spec = importlib.util.spec_from_file_location("lch600_review_gate_test", path)
    tests = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tests)
    return tests.run(sys.modules[__name__])


# LC-2207 waived: the mutation harness imports the module, so this guard cannot be mutated observably.
if __name__ == "__main__":
    sys.exit({"replay": lambda: replay_cli(sys.argv), "selftest": _selftest, "hook": main}[cli_mode(sys.argv)]())

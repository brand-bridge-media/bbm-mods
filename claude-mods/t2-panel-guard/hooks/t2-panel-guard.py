#!/usr/bin/env python3
"""t2-panel-guard: no approval card and no signing without the seven-row panel (bbm-work #3271).

WHY. Since 2026-12-28 Claude signs a sensitive (T2) change once the operator says yes in chat, always after one
fixed panel that explains it (.github/T2-CHAT-APPROVAL.md). That format was only prose: a chat that skipped the page
could ask in plain text and the yes still counted, so a money or secrets change could be approved unexplained.

THE TWO MOMENTS.
  1. A decision card whose question asks to approve a PR ("Approve PR #N: ...").
  2. The signing: a dispatch of t2-claude-review.yml with action=yes, by gh or curl in Bash or by a connector tool.
     `stop` and `watch` are never touched: the kill switch must always work.

WHAT COUNTS AS THE PANEL. A posted widget, or the same seven lines in a posted message (or in a terminal session's
own reply), that names the PR and has all seven rows filled in, posted after the PR's current commit was pushed.

WHERE THE STATE COMES FROM. The session's transcript file, which a compaction does not shorten; when the panel is not
there, the thread's messages on the server, which also survive a new container. The commit's push time is GitHub's.

Verdicts: PASS | MISS | NOT CHECKED (a source or the command could not be read: a note, never a refusal).
MODE (./mode.json): shadow | enforce | off. Unlike decision-owner-check, a retry is not let through: the way out of a
refusal is to post the panel. Known limit, accepted: it sees that the panel is there, not that it explains well.

Input (stdin JSON): tool_name, tool_input, thread {pages, more} once the mod has read it.
Output: a classic PreToolUse answer, or {need_thread, since} to ask the mod for the thread.
Fails open. Self-test: python3 t2-panel-guard.py --selftest
"""
from __future__ import annotations

import glob
import html
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)  # ratchet-ok: WORK-3271 `python3 -I` does not add the script directory
import guard_log as gl  # noqa: E402
import transcript_reader as tr  # noqa: E402

SHIP = gl.send  # the selftest swaps in a recorder

MOD = "t2-panel-guard"
TAG = f"[mod:{MOD}]"
PAGE = "https://github.com/brand-bridge-media/bbm-infrastructure/blob/main/.github/T2-CHAT-APPROVAL.md"
HOME_REPO = "brand-bridge-media/bbm-infrastructure"
WORKFLOW = "t2-claude-review"
MODES = ("off", "shadow", "enforce")
CARD = "__request_decision"
SKEW_S = 60  # this container's clock against GitHub's

# The operator's seven rows, in the page's order.
ROWS = ("What changes", "Why now", "What could go wrong", "Can it be undone?", "Money", "What was checked", "My advice")
ROW_RE = {r: re.compile(rf"{re.escape(r.rstrip('?'))}\??\s*(?:$|[:\-\u2013\u2014]\s*(.*)$)", re.I) for r in ROWS}


def read_cfg(path: str = os.path.join(HERE, "mode.json")) -> dict:
    """{mode, review_by}; an unreadable or unknown mode is shadow, never enforce."""
    try:
        with open(path, encoding="utf-8") as fh:
            v = json.load(fh)
        mode, review = v.get("mode"), v.get("review_by")
    except (OSError, ValueError, AttributeError):
        mode, review = None, None
    return {"mode": mode if mode in MODES else "shadow", "review_by": str(review or "")}


def ts(s: object) -> float | None:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d.timestamp() if d.tzinfo else None
    except (ValueError, OverflowError):
        return None


# ---------------------------------------------------------------- the panel
def lines_of(text: str) -> list[str]:
    """Panel HTML, markdown or plain lines as clean text lines: a tag, a bold mark and a table bar each end a line."""
    t = re.sub(r"<!--.*?-->|<(script|style)\b.*?</\1>", "\n", text, flags=re.S | re.I)
    t = html.unescape(re.sub(r"</?[a-zA-Z][^<>]*>|\*\*|__|\|", "\n", t))
    out = (re.sub(r"\s+", " ", re.sub(r"^\s*(?:[-*#>\u2022]+|\d+[.)])\s+", "", ln)).strip(" *_`") for ln in t.split("\n"))
    return [ln for ln in out if ln]


def missing_rows(text: str) -> list[str]:
    """The rows with no label of their own, nothing after the label, or the template's TEXT left in."""
    found: dict[str, list[str]] = {}
    now = None
    for ln in lines_of(text):
        hit = next(((r, m) for r in ROWS if (m := ROW_RE[r].match(ln))), None)
        if hit:
            now = hit[0]
            found.setdefault(now, []).append(hit[1].group(1) or "")
        elif now:
            found[now].append(ln)
    return [r for r in ROWS if not re.search(r"\w", " ".join(found.get(r, []))) or re.search(r"\bTEXT\b", " ".join(found[r]))]


def names_pr(text: str, pr: str) -> bool:
    return re.search(rf"(?:\bPRs?\s*#?\s*|\bpull request\s*#?\s*|/pull/){pr}(?!\d)", text, re.I) is not None


def repo_of(text: str, pr: str) -> str | None:
    m = re.search(rf"github\.com/([\w.-]+/[\w.-]+)/pull/{pr}(?!\d)", text)
    return m.group(1) if m else None


def strings(v: object) -> list[str]:
    if isinstance(v, str):
        return [v]
    kids = v.values() if isinstance(v, dict) else v if isinstance(v, list) else []
    return [s for k in kids for s in strings(k)]


def posts_in_transcript(rows: list[dict]) -> list[dict]:
    """Every post that could be a panel: {at, texts}. A post that came back as an error was never seen."""
    failed = {b.get("tool_use_id") for r in rows if r.get("type") == "user" for b in tr._blocks(r) if b.get("is_error")}
    out, plain, threaded = [], [], False
    for r in rows:
        if r.get("type") != "assistant" or r.get("isSidechain"):
            continue
        for b in tr._blocks(r):
            post = {"at": ts(r.get("timestamp")), "texts": strings(b.get("input"))}
            name = str(b.get("name") or "")
            threaded = threaded or name.startswith("mcp__hearthbot__")
            if b.get("type") == "text":
                plain.append({**post, "texts": [b.get("text") or ""]})
            elif name.endswith(("__post_widget", "__post_message", "__edit_message")) and b.get("id") not in failed:
                out.append(post)
    # In a project thread the operator never sees plain reply text; in a terminal session it is all there is.
    return out if threaded else out + plain


def json_in(text: object) -> dict | None:
    """The JSON object inside a tool reply that carries a wrapper."""
    if not isinstance(text, str):
        return None
    try:
        v = json.loads(text[text.find("{"):text.rfind("}") + 1])
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def posts_in_thread(pages: object) -> tuple[list[dict], bool]:
    """(posts, readable) from read_thread pages. A widget the server returns without its content is unreadable."""
    if not isinstance(pages, list) or not pages:
        return [], False
    out, readable = [], True
    for page in pages:
        msgs = (json_in(page) or {}).get("messages")
        if not isinstance(msgs, list):
            return [], False
        for m in msgs:
            if not isinstance(m, dict) or m.get("author") != "agent":
                continue
            body = str(m.get("body") or "")
            inner = json_in(body) if body.startswith("{") else None
            if inner is None:
                out.append({"at": ts(m.get("created_at")), "texts": [body]})
            elif inner.get("kind") not in ("status", "activity"):
                out.append({"at": ts(m.get("created_at")), "texts": strings(inner)})
                readable = readable and any("<" in t for t in strings(inner))
    return out, readable


# ---------------------------------------------------------------- the two moments
def prs_asked(question: str) -> list[str]:
    """The PR numbers a card asks to approve; [] for every other card."""
    if not re.search(r"\bapprove\b", question, re.I):
        return []
    refs = re.findall(r"(?:\bPRs?|\bpull requests?)\s*#?\s*\d+(?:\s*(?:,|&|\band\b)+\s*(?:PR\s*)?#\d+)*|/pull/\d+", question, re.I)
    return list(dict.fromkeys(n for ref in refs for n in re.findall(r"\d+", ref)))


HEREDOC = re.compile(r"(<<-?\s*(['\"]?)(\w+)\2[^\n]*)\n(.*?)\n[ \t]*\3(?=\n|$)", re.S)
BODY_FLAGS = {"--input", "--json", "-d", "--data", "--data-raw", "--data-binary"}
SKIP_WORDS = {"do", "then", "else", "if", "while", "until", "!", "{", "time", "env", "sudo", "command", "nohup", "exec"}


def commands(cmd: str) -> list[list[str]]:
    """The simple commands a shell line runs, as words; raises ValueError when it cannot be split."""
    lex = shlex.shlex(HEREDOC.sub(r"\1", cmd).replace("\\\n", " "), posix=True, punctuation_chars=";&|()\n")
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    out: list[list[str]] = [[]]
    known: dict[str, str] = {}
    for w in lex:
        if w and set(w) <= set(";&|()\n"):
            out.append([])
            continue
        w = re.sub(r"\$\{?(\w+)\}?", lambda m: known.get(m.group(1), m.group(0)), w)
        if "$(" in w:
            out[-1:-1] = commands(w[w.index("$(") + 2:w.rfind(")")])
        seg = out[-1]
        assign = re.fullmatch(r"(\w+)=(.*)", w, re.S)
        if not seg and assign:
            known[assign.group(1)] = assign.group(2)
        elif seg or w not in SKIP_WORDS:
            seg.append(w)
    for seg in list(out):
        if os.path.basename((seg or [""])[0]) in ("bash", "sh", "eval"):
            out += [c for w in seg[1:] if " " in w for c in commands(w)]
    return [s[2:] if s and s[0] == "timeout" else s for s in out if s]


def signings(cmd: str) -> list[dict]:
    """Each dispatch of the signing workflow with action=yes: {pr, head, repo}, or {unreadable}."""
    if WORKFLOW not in cmd and "/dispatches" not in cmd:
        return []
    try:
        segs = commands(cmd)
    except ValueError:
        yes = re.search(r"""action\]?["']?\s*[=:]\s*["']?yes\b""", cmd)
        return [{"unreadable": "the command could not be split into words"}] if yes and WORKFLOW in cmd else []
    out = []
    for seg in segs:
        line = " ".join(seg)
        if os.path.basename(seg[0]) not in ("gh", "curl") or not ("/dispatches" in line or seg[1:3] == ["workflow", "run"]):
            continue
        fields = dict(m.groups() for w in seg if (m := re.fullmatch(r"(?:-[fF]|--(?:raw-)?field=)?(?:inputs\[)?(\w+)\]?=(.*)", w, re.S)))
        has_body = any(w.split("=")[0] in BODY_FLAGS for w in seg)
        for k, v in re.findall(r'"(action|pr|head)\\?"\s*:\s*\\?"?([\w$-]+)', cmd if has_body else ""):
            fields.setdefault(k, v)
        repo = re.search(r"repos/([\w.-]+/[\w.-]+)/actions", line)
        out += signing(WORKFLOW in line, fields, repo.group(1) if repo else None, has_body)
    return out


def signing(ours: bool, fields: dict, repo: str | None, has_body: bool) -> list[dict]:
    action = str(fields.get("action") or "")
    # A numeric workflow id hides the name; this workflow is the one that takes a yes for a PR's commit.
    if not ours and not (action == "yes" and fields.get("pr") and fields.get("head")):
        return []
    if action != "yes":
        hidden = "$" in action or (not action and has_body)
        return [{"unreadable": "its action could not be read"}] if hidden else []
    pr = str(fields.get("pr") or "")
    if not pr.isdigit():
        return [{"unreadable": "its PR number could not be read"}]
    head = str(fields.get("head") or "")
    return [{"pr": pr, "head": head if re.fullmatch(r"[0-9a-f]{7,40}", head) else "", "repo": repo or HOME_REPO}]


def asks(payload: dict) -> list[dict]:
    """What this call asks for, one entry per PR; [] means the call is none of this mod's business."""
    name, inp = str(payload.get("tool_name") or ""), payload.get("tool_input")
    if not isinstance(inp, dict):
        return []
    if name.endswith(CARD):
        q = str(inp.get("question") or "")
        return [{"pr": n, "head": "", "repo": repo_of(q, n), "card": True} for n in prs_asked(q)]
    if name == "Bash":
        return signings(str(inp.get("command") or ""))
    fields = json_in(inp.get("inputs")) if isinstance(inp.get("inputs"), str) else inp.get("inputs")
    if not isinstance(fields, dict):
        return []
    repo = f"{inp['owner']}/{inp['repo']}" if inp.get("owner") and inp.get("repo") else None
    return signing(any(WORKFLOW in s for s in strings({k: v for k, v in inp.items() if k != "inputs"})), fields, repo, False)


# ---------------------------------------------------------------- the version
def _gh(path: str) -> object:
    try:
        r = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=5)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


GH = _gh  # the selftest swaps in a table


def pushed_at(repo: str, pr: str, head: str) -> float | None:
    """When the PR's commit (`head`, or its current one) reached GitHub; None when it cannot be read."""
    p = GH(f"repos/{repo}/pulls/{pr}")
    h = p.get("head") if isinstance(p, dict) else None
    if not isinstance(h, dict) or not h.get("sha"):
        return None
    sha = head or h["sha"]
    acts = GH(f"repos/{repo}/activity?ref=refs/heads/{h.get('ref')}&per_page=100")
    times = [ts(a.get("timestamp")) for a in acts if str(a.get("after") or "").startswith(sha)] if isinstance(acts, list) else []
    if any(times):
        return min(t for t in times if t)
    c = GH(f"repos/{repo}/commits/{sha}")  # a commit is written before it is pushed, so this can only be too early
    return ts(c["commit"]["committer"]["date"]) if isinstance(c, dict) else None


# ---------------------------------------------------------------- the verdict
def rows_here(p: dict) -> list[dict]:
    """This session's transcript. A tool call's event carries no path, so then it is the newest top-level
    transcript of the container: this session's own, written a moment ago (as decision-owner-check does)."""
    if p.get("transcript_path") or "transcript_rows" in p:
        return tr.rows_for(p)
    found = glob.glob(os.path.expanduser("~/.claude/projects/*/*.jsonl"))
    return tr.load(max(found, key=os.path.getmtime)) if found else []


def judge(ask: dict, rows: list[dict], thread: dict | None) -> dict:
    """{verdict, rule, reason, since} for one PR."""
    def out(verdict: str, rule: str, reason: str) -> dict:
        return {"verdict": verdict, "rule": rule, "reason": reason, "since": since}

    since = None
    if "unreadable" in ask:
        return out("NOT CHECKED", "unreadable-command", f"a signing command was seen but {ask['unreadable']}")
    pr = ask["pr"]
    on_server, readable = posts_in_thread((thread or {}).get("pages"))
    # A panel names its PR in a link; with no link the PR is this repository's, where the T2 rule applies.
    mine = [p for p in [*posts_in_transcript(rows), *on_server] if names_pr("\n".join(p["texts"]), pr)]
    since = pushed_at(ask["repo"] or next((r for p in reversed(mine) if (r := repo_of("\n".join(p["texts"]), pr))), HOME_REPO), pr, ask["head"])
    gaps = [missing_rows(t) for p in mine for t in p["texts"]]
    full = [p for p in mine if any(not missing_rows(t) for t in p["texts"])]
    if full:
        if since is None:
            return out("PASS", "version-unread", f"the panel for PR #{pr} is there; when its commit was pushed could not be read")
        if any(p["at"] is None or p["at"] + SKEW_S >= since for p in full):
            return out("PASS", "panel-ok", f"the panel for PR #{pr} is there")
    # A refusal needs a view that reaches back to the commit: this transcript, or the thread. A card comes right after its
    # panel, so for a card the thread's latest messages are enough.
    here = [t for r in rows if (t := ts(r.get("timestamp")))]
    there = [p["at"] for p in on_server if p["at"]]
    spans = [bool(since and seen and min(seen) <= since) for seen in (here, there)]
    if not (spans[0] or readable and (spans[1] or ask.get("card") or not (thread or {}).get("more"))):
        if not readable:
            return out("NOT CHECKED", "thread-unread", f"no panel for PR #{pr} in this session, and the thread could not be read")
        return out("NOT CHECKED", "history-short", f"no panel for PR #{pr} in the thread's latest messages; older ones were not read")
    if full:
        return out("MISS", "panel-old", f"PR #{pr} has a newer commit than its panel")
    partial = min(gaps, key=len, default=list(ROWS))
    if len(partial) < len(ROWS):
        return out("MISS", "row-missing", f"the panel for PR #{pr} has no filled row: {', '.join(partial)}")
    return out("MISS", "no-panel", f"no panel for PR #{pr} was posted; it needs the rows: {', '.join(ROWS)}")


def channel(rows: list[dict]) -> str | None:
    """The project this session belongs to, for the shared log."""
    for r in rows[:20]:
        for b in tr._blocks(r):
            m = re.search(r'Project: "[^"]*" \(id: `(chan_\w+)`', b.get("text") or "")
            if m:
                return m.group(1)
    return None


def evaluate(payload: dict) -> dict | None:
    cfg = read_cfg()
    mode = cfg["mode"]
    todo = asks(payload) if mode != "off" else []
    if not todo:
        return None
    rows = rows_here(payload)
    thread = payload.get("thread")
    seen = [judge(a, rows, thread) for a in todo]
    worst = min(seen, key=lambda v: ("MISS", "NOT CHECKED", "PASS").index(v["verdict"]))
    if worst["verdict"] != "PASS" and "thread" not in payload and "unreadable" not in todo[seen.index(worst)]:
        return {"need_thread": True, "since": worst["since"]}
    miss = worst["verdict"] == "MISS"
    refuse = miss and mode == "enforce"
    SHIP(gl.row(MOD, "deny" if refuse else "would-deny" if miss else "note", mode, worst["rule"], payload.get("tool_name"),
                channel(rows), worst["reason"]))
    if worst["rule"] == "panel-ok":
        return None
    if not miss:
        text = f"{TAG} {'NOT CHECKED' if worst['verdict'] != 'PASS' else 'Note'}: {worst['reason']}. The call goes through. The format: {PAGE}"
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}
    fix = (f"{worst['reason']}. The operator approves a change only after the seven-row panel that explains this version: "
           f"post it (post_widget, template on the page), then the card, then sign. {PAGE}")
    if refuse:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": f"{TAG} {fix}"}}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "additionalContext": f"{TAG} SHADOW (refused once enforced, review {cfg['review_by']}): {fix}"}}


# ---------------------------------------------------------------- selftest
def _selftest() -> int:
    global GH, SHIP, read_cfg
    checks = fails = 0

    def ck(cond: object, label: str) -> None:
        nonlocal checks, fails
        checks += 1
        if not cond:
            fails += 1
            print(f"  FAIL {label}")

    REPO, SHA, OLD = HOME_REPO, "a" * 40, "b" * 40
    CHAN = "chan_01ABC"

    def panel(pr: str = "7", drop: str = "", blank: str = "", repo: str = REPO) -> str:
        """The page's own template, filled in."""
        body = "".join(f'<div style="padding:9px 0"><div style="font-size:12px">{r}</div>{"" if r == blank else "Plain &amp; short."}</div>\n'
                       for r in ROWS if r != drop)
        return f'<div><a href="https://github.com/{repo}/pull/{pr}">PR #{pr}</a></div><div>{body}</div>'

    def head(at: str = "2026-12-28T09:00:00Z") -> dict:
        return {"type": "user", "timestamp": at, "message": {"content": f'Project: "X: Y" (id: `{CHAN}`)'}}

    def post(html_: str, at: str = "2026-12-28T12:00:00Z", tool: str = "mcp__hearthbot__post_widget", tid: str = "w1", **row) -> dict:
        inp = {"widget": "show_widget", "input": {"title": "t", "widget_code": html_}, "text": "x"} if tool.endswith("widget") else {"text": html_}
        return {"type": "assistant", "timestamp": at, "message": {"content": [{"type": "tool_use", "id": tid, "name": tool, "input": inp}]}, **row}

    def card(q: str = "Approve PR #7: Raise the cap?", *rows, **kw) -> dict:
        return {"tool_name": "mcp__hearthbot__request_decision", "tool_input": {"question": q, "options": []},
                "transcript_rows": [head(), *rows], **kw}

    def sign(action: str = "yes", pr: str = "7", sha: str = SHA) -> str:
        return ("gh api -X POST repos/brand-bridge-media/bbm-infrastructure/actions/workflows/t2-claude-review.yml/dispatches \\\n"
                f"  -f ref=main -f 'inputs[action]={action}' -f 'inputs[pr]={pr}' -f 'inputs[head]={sha}' \\\n"
                "  -f 'inputs[message]=cmsg_1' -f 'inputs[words]=yes; do it'")

    def bash(cmd: str, *rows, **kw) -> dict:
        return {"tool_name": "Bash", "tool_input": {"command": cmd}, "transcript_rows": [head(), *rows], **kw}

    def page(*msgs) -> str:
        return "Untrusted content follows.\n<x nonce=1>\n" + json.dumps({"messages": list(msgs), "has_more": False}) + "\n</x>"

    def msg(body: object, at: str = "2026-12-28T12:00:00Z", author: str = "agent") -> dict:
        return {"created_at": at, "author": author, "body": body if isinstance(body, str) else json.dumps(body)}

    def widget(html_: str) -> dict:
        return {"kind": "widget", "text": "x", "widget": "show_widget", "input": {"widget_code": html_}}

    def table(push: str = "2026-12-28T10:00:00Z", **over):
        t = {f"repos/{REPO}/pulls/7": {"head": {"sha": SHA, "ref": "topic"}},
             f"repos/{REPO}/activity?ref=refs/heads/topic&per_page=100": [
                 {"after": SHA, "timestamp": push}, {"after": OLD, "timestamp": "2026-12-28T08:00:00Z"}], **over}
        return lambda path: t.get(path)

    EMPTY = {"pages": [page()], "more": False}
    shipped: list = []
    real = GH, SHIP, read_cfg
    GH, SHIP = table(), lambda a: shipped.append(a) or True

    def rule(p: dict) -> str:
        """The verdict's rule after both looks, as the mod runs them; '' when the call is not this mod's business."""
        n = len(shipped)
        v = evaluate(p)
        if v and v.get("need_thread"):
            evaluate({**p, "thread": p.get("later", EMPTY)})
        return shipped[-1]["p_rule_id"] if len(shipped) > n else ""

    try:
        # --- the card
        ck(rule(card()) == "no-panel", "a card with no panel is a miss")
        ck(rule(card("Approve PR #7: Raise the cap?", post(panel("8")))) == "no-panel", "a panel for another PR does not count")
        ck(rule(card("Approve PR #7: Raise the cap?", post(panel("77")))) == "no-panel", "PR 77 is not PR 7")
        for r in ROWS:
            ck(rule(card("Approve PR #7?", post(panel(drop=r)))) == "row-missing", f"a panel without '{r}' is a miss")
            ck(rule(card("Approve PR #7?", post(panel(blank=r)))) == "row-missing", f"a panel with '{r}' left empty is a miss")
        ck(shipped[-1]["p_reason"].endswith("no filled row: My advice"), "the reason names the missing row only")
        ck(rule(card("Approve PR #7?", post(panel()))) == "panel-ok", "the right panel passes")
        ck(evaluate(card("Approve PR #7?", post(panel()))) is None, "a pass says nothing to the session")
        ck(rule(card("Approve PR #7?", post(panel().replace("Plain &amp; short.", "TEXT")))) == "no-panel", "the unfilled template is a miss")
        ck(rule(card("Approve PR #7 and #9?", post(panel()))) == "no-panel", "every PR a card names needs its panel")
        ck(rule(card("Approve PR #7?", post(panel()), {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "w1", "is_error": True, "content": "refused"}]}})) == "no-panel",
           "a panel whose post failed was never seen")
        ck(rule(card("Approve PR #7?", post(panel(), isSidechain=True))) == "no-panel", "a subagent's post does not count")
        ck(rule(card("Approve PR #7?", {**post(panel()), "type": "user"})) == "no-panel", "only this session's own post counts")
        ck(rule(card("Approve PR #7?", post(panel(), tool="mcp__x__create_draft"))) == "no-panel", "only a posting tool counts")
        for q in ("Which cap should the job use?", "Keep PR #7 open?", "Approve the new price list?", "Which name for PR #7?"):
            ck(rule(card(q)) == "", f"an unrelated card is never touched: {q}")
        ck(prs_asked("Approve PRs #3, #4 and #5 (bbm-work #99)?") == ["3", "4", "5"], "an issue number is not a PR")
        ck(prs_asked("Approve https://github.com/o/r/pull/12?") == ["12"] and prs_asked("Do you approve pull request 12?") == ["12"],
           "a link and the long form name a PR")

        # --- seven lines in plain words
        plain = "PR #7\n" + "\n".join(f"{i}. **{r}** {'' if r.endswith('?') else ':'} fine" for i, r in enumerate(ROWS, 1))
        ck(rule(card("Approve PR #7?", post(plain, tool="mcp__hearthbot__post_message"))) == "panel-ok", "seven bold lines count")
        ck(rule(card("Approve PR #7?", post("PR #7\n" + "\n".join(f"- {r}: fine" for r in ROWS), tool="mcp__hearthbot__edit_message"))) == "panel-ok",
           "seven list lines count")
        ck(rule(card("Approve PR #7?", post("PR #7\n" + "\n".join(f"| {r} | fine |" for r in ROWS), tool="mcp__hearthbot__post_message"))) == "panel-ok",
           "a table counts")
        prose = "PR #7: what changes, why now, what could go wrong, can it be undone? money, what was checked, my advice."
        ck(rule(card("Approve PR #7?", post(prose, tool="mcp__hearthbot__post_message"))) == "no-panel", "the labels inside one sentence are not rows")
        said = {"type": "assistant", "timestamp": "2026-12-28T12:00:00Z", "message": {"content": [{"type": "text", "text": plain}]}}
        ck(rule(bash(sign(), said)) == "panel-ok", "a terminal session's own reply counts")
        ck(rule(bash(sign(), said, post("hi", tool="mcp__hearthbot__post_message"))) == "no-panel",
           "in a project thread plain reply text is invisible, so it does not count")

        # --- the version
        GH = table("2026-12-28T13:00:00Z")
        ck(rule(card("Approve PR #7?", post(panel()))) == "panel-old", "a commit pushed after the panel needs a new panel")
        ck(rule(card("Approve PR #7?", post(panel()), post(panel(), "2026-12-28T13:05:00Z", tid="w2"))) == "panel-ok", "the new panel passes")
        ck(rule(bash(sign(sha=OLD), post(panel()))) == "panel-ok", "signing judges the commit it names, not the latest")
        ck(rule(card("Approve PR #7?", post(panel(), "2026-12-28T12:59:30Z"))) == "panel-ok", "half a minute of clock skew is allowed")
        GH = table(**{f"repos/{REPO}/activity?ref=refs/heads/topic&per_page=100": None,
                      f"repos/{REPO}/commits/{SHA}": {"commit": {"committer": {"date": "2026-12-28T13:00:00Z"}}}})
        ck(rule(card("Approve PR #7?", post(panel()))) == "panel-old", "with no push record the commit's own date is used")
        GH = lambda path: None  # noqa: E731
        ck(rule(card("Approve PR #7?", post(panel()))) == "version-unread", "GitHub unreadable: a full panel passes")
        ck("could not be read" in str(evaluate(card("Approve PR #7?", post(panel())))), "and the session is told the version was not checked")
        ck(rule(card()) == "no-panel", "GitHub unreadable: no panel in the whole thread is still a miss")
        GH = table()
        other = {"repos/o/r/pulls/7": {"head": {"sha": OLD, "ref": "t"}},
                 "repos/o/r/activity?ref=refs/heads/t&per_page=100": [{"after": OLD, "timestamp": "2026-12-28T14:00:00Z"}]}
        GH = table(**other)
        ck(rule(card("Approve PR #7?", post(panel(repo="o/r")))) == "panel-old", "the PR's repository is read from the panel's link")
        ck(rule(card("Approve https://github.com/o/r/pull/7?", post(panel()))) == "panel-old", "or from the card's own link")
        GH = table()

        # --- the signing command
        ck(rule(bash(sign())) == "no-panel", "signing with no panel is a miss")
        ck(rule(bash(sign(), post(panel()))) == "panel-ok", "signing after the panel passes")
        for a in ("stop", "watch"):
            ck(rule(bash(sign(a))) == "", f"{a} is never touched")
        one = signings(sign())
        ck(one == [{"pr": "7", "head": SHA, "repo": REPO}], "the PR, the commit and the repository are read from the command")
        ck(signings(f"cd /x && OUT=$({sign()}) ; echo $OUT") == one, "inside a substitution")
        ck(signings(f'OUT="$({sign()})"') == one, "inside a quoted substitution")
        ck(signings(f"PR=7; SHA={SHA}\n" + sign(pr="PR", sha="SHA").replace("'inputs[pr]=PR'", '"inputs[pr]=$PR"')
                    .replace("'inputs[head]=SHA'", '"inputs[head]=${SHA}"')) == one, "with shell variables set in the same command")
        ck(signings(f"if true; then timeout 30 {sign()}; fi") == one, "behind shell keywords and timeout")
        ck(signings("bash -c \"" + sign().replace("\\\n", "") + "\"") == one, "inside bash -c")
        ck(signings(f"gh workflow run t2-claude-review.yml -f action=yes -f pr=7 -f head={SHA}") == one, "by gh workflow run")
        ck(signings(sign().replace("t2-claude-review.yml", "123456")) == one, "by the workflow's number")
        body = json.dumps({"ref": "main", "inputs": {"action": "yes", "pr": "7", "head": SHA}})
        url = f"repos/{REPO}/actions/workflows/t2-claude-review.yml/dispatches"
        ck(signings(f"gh api -X POST {url} --input - <<'EOF'\n{body}\nEOF") == one, "with a JSON body from a heredoc")
        ck(signings(f"curl -X POST https://api.github.com/{url} -d '{body}'") == one, "by curl")
        ck(signings(f"gh api -X POST {url} --input - <<'EOF'\n{body.replace('yes', 'stop')}\nEOF") == [], "a stop in a JSON body is not touched")
        for hidden in (f"gh api -X POST {url} --input body.json", sign("$A"), sign(pr="$N"), sign() + " 'open quote"):
            ck("unreadable" in (signings(hidden) or [{}])[0], f"unreadable, never a miss: {hidden[-40:]}")
        ck(rule(bash(sign(pr="$N"))) == "unreadable-command", "an unreadable command is logged as such")
        for quiet in (f"cat > notes.md <<'EOF'\n{sign()}\nEOF", f"echo \"{sign()}\"", f"gh api {url.replace('/dispatches', '/runs')}",
                      sign().replace("t2-claude-review.yml", "deploy.yml").replace("-f 'inputs[pr]=7'", ""), f"git commit -m 'x; {url} yes'",
                      "gh api -X POST repos/o/r/dispatches -f event_type=yes", f"gh api -X POST {url} -f ref=main", "ls 'open quote",
                      "ls t2-claude-review.yml 'open", "gh api repos/o/r/actions/workflows/deploy.yml/dispatches -f 'inputs[action]=yes' 'open",
                      f"echo {sign()}", sign().replace("/dispatches", "/runs")):
            ck(signings(quiet) == [], f"never touched: {quiet[:60]!r}")
        tool = {"tool_name": "mcp__github__actions_run_trigger", "transcript_rows": [head()], "tool_input": {
            "method": "run_workflow", "owner": "brand-bridge-media", "repo": "bbm-infrastructure", "workflow_id": "t2-claude-review.yml",
            "inputs": {"action": "yes", "pr": "7", "head": SHA}}}
        ck(asks(tool) == one and rule(tool) == "no-panel", "by a connector tool")
        ck(asks({**tool, "tool_input": {**tool["tool_input"], "inputs": json.dumps(tool["tool_input"]["inputs"])}}) == one, "with inputs as text")
        ck(asks({**tool, "tool_input": {**tool["tool_input"], "inputs": {"action": "stop"}}}) == [], "a connector stop is never touched")
        ck(asks({**tool, "tool_input": {**tool["tool_input"], "workflow_id": "deploy.yml", "inputs": {"action": "yes"}}}) == [], "another workflow is never touched")
        ck(asks({**tool, "tool_input": {**tool["tool_input"], "repo": "r"}})[0]["repo"] == "brand-bridge-media/r", "the connector's repository is read")
        ck(asks({**tool, "tool_input": {**tool["tool_input"], "repo": ""}})[0]["repo"] == REPO, "half a repository is none")
        ck(asks({**tool, "tool_input": {**tool["tool_input"], "inputs": {"action": "$A"}}}) == [{"unreadable": "its action could not be read"}]
           and asks({**tool, "tool_input": {**tool["tool_input"], "inputs": {"reason": "x"}}}) == [], "a connector call without an action is the default, stop")
        ck(asks({**tool, "tool_input": {"workflow_id": "t2-claude-review.yml"}}) == [], "a connector call with no inputs is never touched")

        # --- stored state: the thread on the server
        first = evaluate(card())
        ck(first == {"need_thread": True, "since": ts("2026-12-28T10:00:00Z")}, "a miss is never called before the thread was read")
        ck((evaluate(bash(sign())) or {}).get("since") == ts("2026-12-28T10:00:00Z"), "the mod is told how far back to read")
        got = {"pages": [page(msg("hello"), msg(widget(panel())))], "more": False}
        ck(rule(card(later=got)) == "panel-ok", "a panel found only on the server counts (new container)")
        ck(rule(card(later={"pages": [page(msg(plain))], "more": False})) == "panel-ok", "so do seven lines")
        ck(rule(card(later={"pages": [page(msg(widget(panel()), author="user"))], "more": False})) == "no-panel", "a person's message is not a panel")
        for kind in ("status", "activity"):
            ck(rule(card(later={"pages": [page(msg({**widget(panel()), "kind": kind}))], "more": False})) == "no-panel", f"a {kind} row is not a panel")
        late = {"transcript_rows": [head("2026-12-28T11:00:00Z")]}
        blind = {"pages": [page(msg({"kind": "widget", "text": "the panel"}))], "more": False}
        ck(rule({**card(later=blind), **late}) == "thread-unread", "a widget returned without its content is not a miss")
        ck(rule({**card(later=None), **late}) == "thread-unread", "an unreadable thread is not a miss")
        ck(rule({**card(later={"pages": ["junk"], "more": False}), **late}) == "thread-unread", "a junk page is not a miss")
        ck(rule({**card(later={"pages": [None], "more": False}), **late}) == "thread-unread", "a page that is not text is not a miss")
        ck(rule({**card(later={"pages": [], "more": False}), **late}) == "thread-unread", "no page at all is not a miss")
        ck(rule(bash(sign(), later=None)) == "no-panel", "no thread, but this session saw the whole life of the commit: a miss")
        ck(rule({**bash(sign(), later=None), **late}) == "thread-unread", "no thread and a session younger than the commit: not checked")
        near = {"pages": [page(msg("a", "2026-12-28T11:30:00Z"))], "more": True}
        far = {"pages": [page(msg("a", "2026-12-28T09:30:00Z"))], "more": True}
        ck(rule({**bash(sign(), later=near), **late}) == "history-short", "a long thread not read back to the commit: not checked")
        ck(rule({**bash(sign(), later=far), **late}) == "no-panel", "read back past the commit: a miss")
        ck(rule({**card(later=near), **late}) == "no-panel", "a card needs its panel in the latest messages")

        # --- modes and the log
        shadow = evaluate({**card(), "thread": EMPTY}) or {}
        note = shadow.get("hookSpecificOutput", {})
        ck("permissionDecision" not in note and note["additionalContext"].startswith(f"{TAG} SHADOW"), "shadow: a note, never a deny")
        ck(PAGE in note["additionalContext"] and all(r in note["additionalContext"] for r in ROWS), "the note names the rows and the page")
        r = shipped[-1]
        ck((r["p_mod"], r["p_verdict"], r["p_mode"], r["p_project"]) == (MOD, "would-deny", "shadow", CHAN), "shadow ships one would-deny row")
        ck(r["p_tool_name"] == "mcp__hearthbot__request_decision", "the row names the tool")
        evaluate(card("Approve PR #7?", post(panel())))
        ck(shipped[-1]["p_verdict"] == "note", "a pass ships a note, so false alarms have a denominator")
        ck(evaluate({**bash(sign(pr="$N")), "thread": None})["hookSpecificOutput"]["additionalContext"].startswith(f"{TAG} NOT CHECKED"),
           "not checked says so")
        ck(shipped[-1]["p_verdict"] == "note", "not checked ships a note")
        read_cfg = lambda: {"mode": "enforce", "review_by": ""}  # noqa: E731
        deny = evaluate({**bash(sign()), "thread": EMPTY})["hookSpecificOutput"]
        ck(deny["permissionDecision"] == "deny" and deny["permissionDecisionReason"].startswith(TAG), "enforce refuses")
        ck(shipped[-1]["p_verdict"] == "deny", "a refusal ships deny")
        ck("permissionDecision" in evaluate({**bash(sign()), "thread": EMPTY})["hookSpecificOutput"], "a retry without a panel is refused again")
        ck("permissionDecision" not in evaluate({**bash(sign(pr="$N")), "thread": EMPTY})["hookSpecificOutput"], "enforce never blocks on cannot-read")
        read_cfg = lambda: {"mode": "off", "review_by": ""}  # noqa: E731
        ck(evaluate(card()) is None, "off does nothing")
        read_cfg = real[2]

        # --- plumbing
        ck(channel([]) is None and channel([head()]) == CHAN, "the project comes from the session's first message")
        ck(asks({"tool_name": "Bash", "tool_input": None}) == [], "a call without input is not ours")
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            for text, want in (('{"mode": "enforce", "review_by": "x"}', "enforce"), ('{"mode": "loud"}', "shadow"), ("junk", "shadow"), ("[]", "shadow")):
                with open(os.path.join(d, "m.json"), "w", encoding="utf-8") as fh:
                    fh.write(text)
                ck(read_cfg(os.path.join(d, "m.json"))["mode"] == want, f"mode file {text!r} reads as {want}")
            with open(os.path.join(d, "m.json"), "w", encoding="utf-8") as fh:
                fh.write('{"mode": "off", "review_by": "2027-01-04"}')
            ck(read_cfg(os.path.join(d, "m.json")) == {"mode": "off", "review_by": "2027-01-04"}, "the review date is read")
            home = os.environ.get("HOME", "")
            os.makedirs(os.path.join(d, ".claude", "projects", "p"))
            tp = os.path.join(d, ".claude", "projects", "p", "s.jsonl")
            with open(tp, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(head()) + "\n")
            try:
                os.environ["HOME"] = d
                ck(rows_here({}) == [head()], "no path in the event: the newest transcript is read")
                ck(rows_here({"transcript_path": "/none"}) == [], "a path in the event wins")
                os.environ["HOME"] = os.path.join(d, "none")
                ck(rows_here({}) == [], "no transcript at all is empty")
            finally:
                os.environ["HOME"] = home
            fake = os.path.join(d, "gh")
            path = os.environ.get("PATH", "")
            try:
                for script, want in (('echo \'{"a": 1}\'', {"a": 1}), ("echo '{}'; exit 1", None), ("echo junk", None)):
                    with open(fake, "w", encoding="utf-8") as fh:
                        fh.write(f"#!/bin/sh\n{script}\n")
                    os.chmod(fake, 0o755)
                    os.environ["PATH"] = f"{d}{os.pathsep}{path}"
                    ck(_gh("x") == want, f"gh answering {script!r} reads as {want}")
                os.environ["PATH"] = "/nonexistent"
                ck(_gh("x") is None, "no gh reads as unreadable")
            finally:
                os.environ["PATH"] = path
        run = lambda inp: subprocess.run([sys.executable, "-I", os.path.abspath(__file__)], input=inp, capture_output=True, text=True,  # noqa: E731
                                         timeout=30, env={**os.environ, "BBM_GUARD_LOG": "off"})
        r2 = run(json.dumps(bash(sign(pr="$N"))))
        ck(r2.returncode == 0 and TAG in r2.stdout, "main prints the answer")
        r2 = run(json.dumps(card("Which one?")))
        ck(r2.returncode == 0 and r2.stdout == "", "main prints nothing for a call that is not ours")
        r2 = run("not json")
        ck(r2.returncode == 1 and r2.stdout == "", "an error lets the call through: no output, non-zero exit")
    finally:
        GH, SHIP, read_cfg = real
    print(f"{MOD} selftest: {checks - fails}/{checks} checks passed")
    return 1 if fails else 0


def main() -> int:
    if sys.argv[1:]:
        return _selftest() if sys.argv[1] == "--selftest" else 2
    try:
        out = evaluate(json.load(sys.stdin))
    except Exception:  # fail open: the mod reads a non-zero exit as "no verdict" and lets the call through
        return 1
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())

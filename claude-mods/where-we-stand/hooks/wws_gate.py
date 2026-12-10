#!/usr/bin/env python3
"""wws_gate — the enforcement backstop for the where-we-stand card (LC-1893).

ONE JOB: read the reply a session is about to send and say whether it STATES a status it has no card
for. Mechanical, so it does not rely on the model remembering a rule:

  * a ticket key in a sentence with a status word (Done, In Progress, closed, open...);
  * a PR number in a sentence that says merged / open / closed / landed / live;
  * an article or job slug (three hyphenated words) in a sentence that says published / live /
    deployed / merged / shipped

is a CLAIM. A claim is COVERED when a card produced in this session names that ticket, PR or slug.
An uncovered claim blocks the turn's end ONCE: this gate's own callout (MARK) is in the turn's feedback
row after it has blocked, and it passes then, so it cannot loop. stop_hook_active is NOT trusted as
"I already fired" (LC-1974): Claude Code sets it after a block from ANY Stop hook. A sentence that says it did not check
("not checked", "unverified") is not a claim: that is the honest alternative to reading the source.

Why a gate. CLAUDE.md section 1 already says "read the ticket's newest comment before stating its status".
On 2026-09-14 and 2026-10-20 a session stated a status from a title and from its own stale task list.
The rule existed both times; nothing checked the reply.

Self-test: python3 wws_gate.py --selftest
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import transcript_reader as tr  # noqa: E402
import wws_card  # noqa: E402

STATUS = re.compile(r"\b(?:done|closed|resolved|in progress|to do|blocked|cancell?ed|won'?t (?:do|fix)|open|merged|shipped|live|published|deployed)\b", re.IGNORECASE)
PR_STATUS = re.compile(r"\b(?:merged|open|closed|landed|live|shipped|deployed)\b", re.IGNORECASE)
ARTICLE_STATUS = re.compile(r"\b(?:published|live|deployed|merged|shipped)\b", re.IGNORECASE)
SLUG = re.compile(r"\b[a-z0-9]+(?:-[a-z0-9]+){2,}\b")
HEDGE = re.compile(r"\b(?:not checked|unchecked|unverified|not verified|haven'?t (?:checked|verified|read)|have not (?:checked|verified|read)|cannot confirm|can'?t confirm)\b", re.IGNORECASE)
FENCE = re.compile(r"```.*?```", re.DOTALL)
# LCH-794: infrastructure breakage is a GitHub issue in brand-bridge-media/bbm-health-issues, not a Jira ticket. It is a subject
# of its own (`bbm-health-issues#N`), read through the GitHub issue path, and never sent to the Jira lookup.
HEALTH_REPO = "bbm-health-issues"
HEALTH = re.compile(r"(?:\bhttps?://github\.com/brand-bridge-media/bbm-health-issues/issues/|\b(?:brand-bridge-media/)?bbm-health-issues#)(\d{1,6})\b", re.IGNORECASE)
ISSUE_READ = re.compile(r"(?:^|__)issue_read$")
# LC-2067: a pull_request_read of PR N in THIS turn is a read of the source for "#N is merged", whatever repo it is in (a
# non-BBM repo such as ai-city-hall has no card the lookup could build). Only a read that came back with content counts.
PR_READ = re.compile(r"(?:^|__)pull_request_read$")
MAX_SHOWN = 5
# This gate's own callout, in the feedback row of its block (LC-1974). The NEEDS YOU guards share the `[mod:where-we-stand]`
# prefix, so the mark carries this gate's wording: their block must not read as ours.
MARK = "[mod:where-we-stand] This reply states a status"


def claims(reply: str) -> list:
    """Subjects the reply states a status for, in order, as `LC-1`, `#694` or a slug."""
    text = FENCE.sub(" ", str(reply or ""))
    out: list = []
    for line in text.split("\n"):
        if line.lstrip().startswith(">") or "[mod:where-we-stand]" in line or line.startswith("WHERE WE STAND"):
            continue
        for sent in re.split(r"(?<=[.!?])\s+", line):
            if not sent.strip() or HEDGE.search(sent):
                continue
            found: list = []
            if STATUS.search(sent):
                found += [f"{HEALTH_REPO}#{n}" for n in HEALTH.findall(sent)]
            sent = HEALTH.sub(" ", sent)  # the issue number is not a PR number, the repo name is not a slug
            if STATUS.search(sent):
                found += wws_card.keys_in(sent)
            if PR_STATUS.search(sent):
                found += [f"#{n}" for n in wws_card.pr_refs(sent)]
            if ARTICLE_STATUS.search(sent):
                found += [m for m in SLUG.findall(sent) if not re.search(r"\d{4}-\d{2}-\d{2}", m) and m not in wws_card.OTHER_REPOS]
            for f in found:
                if f not in out:
                    out.append(f)
    return out


def _in_topic(subject: str, topic: str) -> bool:
    """The subject as a WHOLE token of the topic: `LC-1` is not in `LC-1345`, `catalog` is not in `catalog-ingest`."""
    return re.search(r"(?<![A-Za-z0-9-])" + re.escape(subject) + r"(?![A-Za-z0-9-])", topic, re.IGNORECASE) is not None


def health_read(subject: str, rows: list) -> bool:
    """True when the session read that GitHub issue (`issue_read`, repo bbm-health-issues, issue_number N)."""
    n = subject.split("#", 1)[-1]
    return any(ISSUE_READ.search(name) and str(inp.get("repo", "")).lower() == HEALTH_REPO
               and str(inp.get("issue_number", inp.get("issueNumber", ""))) == n for name, inp, _ in tr.tool_uses(rows))


def pr_read_this_turn(subject: str, rows: list) -> bool:
    """True when the current turn (after the last user prompt) read PR `#N` with pull_request_read and got a result back."""
    n = subject[1:]
    if not n.isdigit():
        return False
    last = max((i for i, r in enumerate(rows) if tr._is_prompt(r)), default=-1)
    return any(PR_READ.search(name) and str(inp.get("pullNumber", inp.get("pull_number", ""))) == n and text.strip()
               for name, inp, text in tr.tool_calls_with_results(rows[last + 1:]))


def covered(subject: str, cards: list, rows: list | None = None) -> bool:
    if subject.startswith(HEALTH_REPO + "#"):
        return health_read(subject, rows or [])
    if subject.startswith("#") and pr_read_this_turn(subject, rows or []):
        return True
    for c in cards or []:
        if subject.startswith("#"):
            if subject[1:].isdigit() and int(subject[1:]) in [int(n) for n in c.get("prs") or [] if str(n).isdigit()]:
                return True
        elif subject in (c.get("tickets") or []) or subject in (c.get("terms") or []) or _in_topic(subject, str(c.get("topic") or "")):
            return True
    return False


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


def evaluate(payload: dict) -> str | None:
    """Block reason, or None to let the turn end."""
    rows = tr.rows_for(payload)
    if own_block_this_turn(rows, MARK):
        return None
    reply = tr.final_reply_text(rows)
    missing = [s for s in claims(reply) if not covered(s, payload.get("cards") or [], rows)]
    if not missing:
        return None
    shown = ", ".join(missing[:MAX_SHOWN]) + (f" (+{len(missing) - MAX_SHOWN} more)" if len(missing) > MAX_SHOWN else "")
    tickets = [m for m in missing if re.fullmatch(r"[A-Z][A-Z0-9]+-\d+", m)]
    health = [m for m in missing if m.startswith(HEALTH_REPO + "#")]
    terms = [m for m in missing if not m.startswith("#") and m not in tickets and m not in health]
    prs = [int(m[1:]) for m in missing if m.startswith("#")]  # claims() only yields `#<digits>`
    # LCH-554: name only the arrays that are not empty. The lookup refuses a request with no ticket, term or PR, and a PR-only
    # claim used to be sent back with `{"tickets": [], "terms": []}`. PR numbers now go in `prs`.
    args = ", ".join(f'"{k}": {v!r}' for k, v in (("tickets", tickets), ("terms", terms), ("prs", prs)) if v)
    gh = ""
    if health:
        gh = (f" {', '.join(health)}: not a Jira ticket, read the GitHub issue (issue_read, owner brand-bridge-media, repo {HEALTH_REPO}, "
              "its issue number, newest comment included); it is never looked up in Jira.")
    if not args:
        return (f"[mod:where-we-stand] This reply states a status with no read of the source for: {shown}.{gh} Then re-send the reply "
                "using what the issue says and its dates, or mark the claim 'not checked'.").replace("'", '"')
    return (f"[mod:where-we-stand] This reply states a status with no where-we-stand card for: {shown}. A title, a census line or "
            "an earlier turn is not a read of the source. Call the tool mcp__where-we-stand__lookup with "
            f"{{{args}}} (add \"kind\": \"article-status\" for a slug), or read the Jira issue / query the "
            f"surface, which injects the card.{gh} Then re-send the reply using the card's facts and dates, or mark the claim 'not checked'.").replace("'", '"')


def _selftest() -> int:
    fails: list[str] = []
    total = [0]

    def ck(cond: bool, msg: str) -> None:
        total[0] += 1
        if not cond:
            fails.append(msg)

    ck(claims("LC-1345 is Done.") == ["LC-1345"], "a ticket with a status word is a claim")
    ck(claims("I read LC-1345 yesterday.") == [], "a ticket with no status word is not")
    ck(claims("The ticket is Done.") == [], "a status word with no ticket key is not")
    ck(claims("SHA-256 is open source and UTF-8 is done") == [], "keys of other projects are not tickets")
    ck(claims("PR #694 merged on Thursday.") == ["#694"], "a PR with a merge word is a claim")
    ck(claims("See #694 for details.") == [], "a PR reference with no status word is not")
    ck(claims("bbm-refresh-agent #155 is merged.") == [], "another repo's PR number is not ours")
    ck(claims("most-comfortable-couches is live.") == ["most-comfortable-couches"], "a three-word slug with 'live' is a claim")
    ck(claims("two-word is live.") == [], "a two-word hyphenation is not a slug")
    ck(claims("It was published 2026-10-08-ish.") == [], "a date is not a slug")
    ck(claims("The catalog-ingest function is deployed.") == [], "catalog-ingest has two words: not a slug claim (the ticket and PR rules cover jobs)")
    ck(claims("LC-1345 is Done, but that is not checked.") == [], "a sentence that says it did not check is not a claim")
    ck(claims("LC-1345 is Done (unverified).") == [], "unverified is the honest alternative")
    ck(claims("```\nLC-1345 is Done\n```") == [], "code fences are skipped")
    ck(claims("> LC-1345 is Done\nWHERE WE STAND — x\n[mod:where-we-stand] LC-9 is Done") == [], "quoted text and the card itself are skipped")
    ck(claims("LC-1 is Done. LC-2 is Open. LC-1 is Done again.") == ["LC-1", "LC-2"], "subjects are deduplicated, in order")
    ck(claims("") == [] and claims(None) == [], "empty reply")

    cards = [{"tickets": ["LC-1345"], "terms": ["catalog-ingest"], "prs": [694, "770"], "topic": "most-comfortable-couches publish state"}]
    ck(covered("LC-1345", cards) and not covered("LC-1", cards), "a ticket is covered by a card that read it")
    ck(covered("#694", cards) and covered("#770", cards) and not covered("#1", cards), "a PR is covered by a card that checked it")
    ck(covered("most-comfortable-couches", cards) and covered("catalog-ingest", cards) and not covered("other-slug-here", cards), "a slug is covered by terms or topic")
    ck(not covered("LC-1", []) and not covered("#1", None), "no cards cover nothing")
    ck(not covered("LC-1", [{"tickets": ["LC-1345"], "terms": [], "prs": [], "topic": "LC-1345"}]), "a card for LC-1345 does not cover a claim about LC-1 (substring, not token)")
    ck(not covered("catalog-ingest", [{"tickets": [], "terms": [], "prs": [], "topic": "catalog-ingest-v2 notes"}]) and covered("catalog-ingest", [{"topic": "diagnosis of catalog-ingest, 546"}]), "a slug is covered by a whole token of the topic, not by a longer name that contains it")
    ck(covered("LC-1345", [{"topic": "x lc-1345"}]) and not covered("LC-13", [{"topic": "LC-1345"}]) and not covered("LC-1345", [{"topic": "LC-13456"}]), "token boundaries hold at both ends, case-insensitively")
    ck(not covered("#abc", cards), "a malformed PR subject is not covered")

    rows = [{"type": "user", "message": {"role": "user", "content": "q"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "LC-1345 is Done and PR #694 merged. most-comfortable-couches is live."}]}}]
    pay = {"transcript_rows": rows, "cards": []}
    why = evaluate(pay)
    ck(why is not None and why.startswith("[mod:where-we-stand] ") and "LC-1345, #694, most-comfortable-couches" in why, "an uncovered reply is blocked, naming every subject")
    ck('"tickets": ["LC-1345"]' in why and '"terms": ["most-comfortable-couches"]' in why, "the block says exactly which tool call produces the card")
    ck('"prs": [694]' in why, "a PR claim is asked for through the prs input of the tool")
    prow = [{"type": "user", "message": {"role": "user", "content": "q"}}, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "#2065, #2066 merged."}]}}]
    only = evaluate({"transcript_rows": prow, "cards": []})
    ck(only is not None and "{\"prs\": [2065, 2066]}" in only and "tickets" not in only.split("with ")[1].split(" (add")[0] and "[]" not in only, "LCH-554: a PR-only claim names a request the lookup accepts, with no empty arrays")
    ck(evaluate({"transcript_rows": prow, "cards": [{"tickets": [], "terms": [], "prs": [2065, 2066]}]}) is None, "LCH-554: the card that lookup produces covers the PRs, so the reply passes")
    # LC-1974: only this gate's OWN callout in the turn lets the re-sent reply through, never stop_hook_active.
    def resent(*fb: str) -> dict:
        r = list(rows)
        for t in fb:
            r += [{"type": "user", "message": {"role": "user", "content": t}}, rows[1]]
        return {"transcript_rows": r, "cards": [], "stop_hook_active": True}
    other = "Stop hook feedback: [mod:where-we-stand] NEEDS YOU guard: the ticket is moot"
    own = f"Stop hook feedback: {why}"
    ck(why.startswith(MARK), "the block text opens with the gate's own mark")
    ck(evaluate(resent(other)) is not None, "the bug: stop_hook_active=true after ANOTHER mod's block (even the NEEDS YOU guard) still checks")
    ck(evaluate(resent(own)) is None, "the valid case: this gate's own block is already in the turn -> the re-send passes (no loop)")
    ck(evaluate(resent(own, other)) is None and evaluate(resent(other, own)) is None, "another mod's block before or after ours changes nothing")
    ck(evaluate(resent(own, "next question")) is not None, "a real prompt after our old block starts a fresh turn that is checked")

    # own_block_this_turn / feedback recognition, directly (LC-1974)
    def _u(t):
        return {"type": "user", "message": {"content": t}}
    _own, _bare, _modonly = _u(f"Stop hook feedback: {MARK} x"), _u("Stop hook feedback: no callout"), _u("[mod:other] no harness words")
    ck(own_block_this_turn([_own, _bare], MARK) and own_block_this_turn([_own, _modonly], MARK),
       "own marker found behind feedback recognised by the harness words alone, or by a mod callout alone")
    ck(not own_block_this_turn([_bare, _modonly], MARK) and not own_block_this_turn([], MARK),
       "other mods' feedback without our marker, or no rows at all: not fired")
    ck(not own_block_this_turn([_own, _u("a real question")], MARK), "a real prompt ends the walk")
    # LC-1974 review: feedback is recognised only by an anchored prefix, so a person who mentions a hook
    # or quotes a callout typed a real prompt; it ends the walk and never counts as this hook's own block.
    ck(not own_block_this_turn([_own, _u("Why did Stop hook feedback appear?")], MARK),
       "a real prompt that mentions 'Stop hook' mid-sentence ends the walk")
    ck(not own_block_this_turn([_u(f"what does {MARK} mean?")], MARK),
       "a real prompt quoting this hook's callout is not its block")
    ck(not own_block_this_turn([_own, _u("see the [mod:x] note above")], MARK),
       "a real prompt with a mid-sentence callout ends the walk")
    ck(_is_feedback(_bare) and _is_feedback(_modonly) and not _is_feedback(_u("a real question")),
       "feedback signals are each sufficient; a real prompt is not feedback")
    ck(evaluate({**resent(own), "stop_hook_active": False}) is None, "own mark present, stop_hook_active false: passes")
    ck(evaluate({**pay, "cards": [{"tickets": ["LC-1345"], "prs": [694], "terms": ["most-comfortable-couches"]}]}) is None, "a covered reply passes")
    part = evaluate({**pay, "cards": [{"tickets": ["LC-1345"], "prs": [], "terms": []}]})
    ck(part is not None and "#694, most-comfortable-couches" in part and "LC-1345" not in part.split("card for:")[1].split(".")[0], "only the uncovered subjects are named")
    quiet = [{"type": "user", "message": {"role": "user", "content": "q"}}, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Built the module and ran the tests."}]}}]
    ck(evaluate({"transcript_rows": quiet, "cards": []}) is None, "a reply with no status claim passes")
    ck(evaluate({"transcript_rows": [], "cards": []}) is None, "no reply, nothing to check")
    many = [{"type": "user", "message": {"role": "user", "content": "q"}}, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": " ".join(f"LC-{i} is Done." for i in range(1, 9))}]}}]
    big = evaluate({"transcript_rows": many, "cards": []})
    ck(big is not None and "(+3 more)" in big and "LC-5" in big and "LC-6" not in big.split("card for:")[1].split(".")[0], "a long list is capped")
    # LCH-794: a health issue is a subject of its own, read from GitHub, never sent to the Jira lookup.
    ck(claims("bbm-health-issues#12 is open.") == ["bbm-health-issues#12"], "LCH-794: bbm-health-issues#N with a status word is a claim, and only that (no PR #12, no slug)")
    ck(claims("https://github.com/brand-bridge-media/bbm-health-issues/issues/7 is closed.") == ["bbm-health-issues#7"], "LCH-794: the full issue URL is the same subject")
    ck(claims("Fixes brand-bridge-media/bbm-health-issues#31, merged.") == ["bbm-health-issues#31"], "LCH-794: the Fixes owner/repo#N form is the same subject")
    ck(claims("I read bbm-health-issues#12 yesterday.") == [], "LCH-794: a health reference with no status word is not a claim")
    ck(claims("bbm-health-issues#12 is open and LC-5 is Done and PR #694 merged.") == ["bbm-health-issues#12", "LC-5", "#694"], "LCH-794: Jira keys and PRs in the same sentence still count")
    hrow = lambda t: [{"type": "user", "message": {"role": "user", "content": "q"}}, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": t}]}}]
    hwhy = evaluate({"transcript_rows": hrow("bbm-health-issues#12 is open."), "cards": []})
    ck(hwhy is not None and hwhy.startswith("[mod:where-we-stand] ") and "not a Jira ticket" in hwhy and "issue_read" in hwhy and "lookup" not in hwhy and '"tickets"' not in hwhy and '"terms"' not in hwhy,
       "LCH-794: an unread health issue is sent back to the GitHub issue path, with no Jira lookup request")
    mixed = evaluate({"transcript_rows": hrow("bbm-health-issues#12 is open and LC-5 is Done."), "cards": []})
    ck(mixed is not None and '"tickets": ["LC-5"]' in mixed and "not a Jira ticket" in mixed and "terms" not in mixed.split("lookup with ")[1].split(" (add")[0], "LCH-794: a mixed reply asks the lookup for the Jira key only")
    read = lambda repo, n: [{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "mcp__github__issue_read", "input": {"method": "get", "owner": "brand-bridge-media", "repo": repo, "issue_number": n}}]}}]
    ck(evaluate({"transcript_rows": read(HEALTH_REPO, 12) + hrow("bbm-health-issues#12 is open."), "cards": []}) is None, "LCH-794: a session that read the GitHub issue may state its status")
    ck(evaluate({"transcript_rows": read(HEALTH_REPO, 13) + hrow("bbm-health-issues#12 is open."), "cards": []}) is not None, "LCH-794: reading a different issue number does not cover it")
    ck(evaluate({"transcript_rows": read("bbm-infrastructure", 12) + hrow("bbm-health-issues#12 is open."), "cards": []}) is not None, "LCH-794: reading issue 12 of another repo does not cover it")
    # LC-2067: a live pull_request_read of the PR in the same turn is a read of the source (non-BBM repos have no card).
    def turn(t: str, n: int | None, result: str = '{"merged": true}', before: bool = False) -> list:
        call = [{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "p1", "name": "mcp__github__pull_request_read", "input": {"method": "get", "owner": "mykhaylenkostan", "repo": "ai-city-hall", "pullNumber": n}}]}},
                {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "p1", "content": result}]}}]
        q = [{"type": "user", "message": {"role": "user", "content": "q"}}]
        a = [{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": t}]}}]
        return (call + q + a) if before else (q + (call if n is not None else []) + a)
    ck(evaluate({"transcript_rows": turn("PR #14 is merged.", 14), "cards": []}) is None, "LC-2067: a same-turn pull_request_read of #14 lets 'PR #14 is merged' through")
    ck(evaluate({"transcript_rows": turn("PR #14 is merged.", None), "cards": []}) is not None, "LC-2067: the same claim with no read is still blocked")
    ck(evaluate({"transcript_rows": turn("PR #14 is merged.", 13), "cards": []}) is not None, "LC-2067: a read of a different PR number does not cover it")
    ck(evaluate({"transcript_rows": turn("PR #14 is merged.", 14, before=True), "cards": []}) is not None, "LC-2067: a read before the last user prompt is an earlier turn and does not cover it")
    ck(evaluate({"transcript_rows": turn("PR #14 is merged.", 14, result=" "), "cards": []}) is not None, "LC-2067: a read that returned nothing does not cover it")
    ck(evaluate({"transcript_rows": turn("PR #14 is merged and LC-5 is Done.", 14), "cards": []}) is not None, "LC-2067: a PR read does not cover a Jira key in the same reply")
    ck(not covered("#abc", [], turn("x", "abc")) and covered("#14", [], turn("x", 14)), "LC-2067: only a numeric PR subject is matched against a read")
    for f in fails:
        print("FAIL:", f)
    print(f"wws_gate selftest: {total[0] - len(fails)}/{total[0]} checks passed")
    return 1 if fails else 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(__doc__)

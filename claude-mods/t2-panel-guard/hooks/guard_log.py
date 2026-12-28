"""Ship one guard decision to the shared guard_events table (bbm-work #2873, LC-2141).

WHY. Guard mods refused or flagged work with no central record, so a misfiring rule was found only
when someone filed a bug, and a shadow review (LC-2771) had nothing to read: notes died with each
thread's container. One row per decision, in one table, lets a weekly read rank rules by how often
they fire and how often they were overridden.

RULES. Fire-and-forget and fail-open: a slow or unreachable database never delays or changes a
verdict (2 s timeout, every error swallowed). No payloads: the reason is capped at 300 characters by
the database function. BBM_GUARD_LOG=off turns shipping off (tests, local runs).
Meant to be copied byte-identical into each gate mod that adopts it (a mod cannot import a sibling).
"""
from __future__ import annotations

import json
import os
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
VERDICTS = {"deny", "ask", "block", "would-deny", "would-ask", "would-block", "note"}


def _cfg() -> dict:
    try:
        with open(os.path.join(HERE, "guard-log.json"), encoding="utf-8") as fh:
            v = json.load(fh)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def row(mod: str, verdict: str, mode: str, rule_id: str | None = None, tool_name: str | None = None,
        project: str | None = None, reason: str | None = None) -> dict | None:
    """The RPC arguments for one decision, or None when the decision is not one the table takes."""
    if not mod or verdict not in VERDICTS or mode not in ("shadow", "enforce"):
        return None
    return {"p_mod": mod, "p_verdict": verdict, "p_mode": mode, "p_rule_id": rule_id, "p_tool_name": tool_name,
            "p_session_id": os.environ.get("CLAUDE_CODE_SESSION_ID") or None, "p_project": project,
            "p_reason": (reason or "")[:300] or None}


def send(args: dict | None, opener=urllib.request.urlopen, timeout: float = 2.0) -> bool:
    """POST one row; True only when the database answered true. Never raises."""
    if not args or os.environ.get("BBM_GUARD_LOG", "").lower() == "off":
        return False
    cfg = _cfg()
    url, key, rpc = cfg.get("url"), cfg.get("publishable_key"), cfg.get("rpc")
    if not (url and key and rpc):
        return False
    req = urllib.request.Request(f"{url.rstrip('/')}/rest/v1/rpc/{rpc}", data=json.dumps(args).encode(),
                                 headers={"apikey": key, "Authorization": f"Bearer {key}",
                                          "Content-Type": "application/json"}, method="POST")
    try:
        with opener(req, timeout=timeout) as resp:
            return getattr(resp, "status", 0) == 200 and resp.read().strip() == b"true"
    except Exception:  # noqa: BLE001 -- fail open: logging must never change or delay a verdict
        return False


def _selftest() -> int:
    checks = fails = 0

    def ck(cond: bool, label: str) -> None:
        nonlocal checks, fails
        checks += 1
        if not cond:
            fails += 1
            print(f"  FAIL {label}")

    class Resp:
        def __init__(self, status: int, body: bytes) -> None:
            self.status, self.body = status, body

        def __enter__(self):
            return self

        def __exit__(self, *a) -> None:
            return None

        def read(self) -> bytes:
            return self.body

    seen: list = []

    def ok(req, timeout):
        seen.append((req, timeout))
        return Resp(200, b"true")

    def boom(req, timeout):
        raise OSError("proxy refused")

    old = os.environ.pop("BBM_GUARD_LOG", None)
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    os.environ["CLAUDE_CODE_SESSION_ID"] = "cse_test"
    r = row("decision-owner-check", "would-deny", "shadow", "relayed-decision", "mcp__x", "tools-services", "x" * 400)
    ck(r is not None and r["p_mod"] == "decision-owner-check" and r["p_project"] == "tools-services", "row carries mod and project")
    ck(r is not None and r["p_session_id"] == "cse_test" and len(r["p_reason"]) == 300, "row carries the session id; reason capped at 300")
    ck(row("m", "nope", "shadow") is None, "an unknown verdict is not shipped")
    ck(row("m", "deny", "live") is None, "an unknown mode is not shipped")
    ck(row("", "deny", "shadow") is None, "a row needs a mod name")
    ck(row("m", "deny", "shadow", reason="")["p_reason"] is None, "an empty reason is sent as null")
    ck(send(r, opener=ok) is True, "a 200 'true' answer counts as shipped")
    req, timeout = seen[-1]
    ck(req.full_url.endswith("/rest/v1/rpc/log_guard_event") and req.get_method() == "POST", "posts to the rpc")
    ck(req.get_header("Apikey", "").startswith("sb_publishable_") and timeout <= 2.0, "public key, short timeout")
    ck(json.loads(req.data)["p_verdict"] == "would-deny", "the body is the row")
    ck(send(r, opener=lambda q, timeout: Resp(200, b"false")) is False, "a refused write (flood guard) is not shipped")
    ck(send(r, opener=lambda q, timeout: Resp(500, b"true")) is False, "a server error is not shipped")
    ck(send(r, opener=boom) is False, "an unreachable host fails open")
    ck(send(None, opener=ok) is False, "nothing to send sends nothing")
    global _cfg
    real_cfg = _cfg
    for cut in ("url", "publishable_key", "rpc"):
        _cfg = lambda c=cut: {k: v for k, v in real_cfg().items() if k != c}  # noqa: E731
        n = len(seen)
        ck(send(r, opener=ok) is False and len(seen) == n, f"a config without {cut} sends nothing")
    _cfg = real_cfg
    os.environ["BBM_GUARD_LOG"] = "OFF"
    n = len(seen)
    ck(send(r, opener=ok) is False and len(seen) == n, "BBM_GUARD_LOG=off sends nothing")
    os.environ.pop("BBM_GUARD_LOG", None)
    if old is not None:
        os.environ["BBM_GUARD_LOG"] = old
    if sid is None:
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
    else:
        os.environ["CLAUDE_CODE_SESSION_ID"] = sid
    print(f"guard_log selftest: {checks - fails}/{checks} checks passed")
    return 1 if fails else 0


if __name__ == "__main__":
    import sys
    sys.exit(_selftest() if "--selftest" in sys.argv[1:] else 0)

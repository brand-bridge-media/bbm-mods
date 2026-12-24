#!/usr/bin/env python3
"""Which copy of the file list (paths.json) decides: main's, or the one shipped inside this mod (bbm-work#2874).

WHY. The CI step reads the list from main; the mod read only its own bundled copy, and a session keeps the mod copy
it started with. So sessions kept asking the ci-speed desk about files main had already let go (11 of 24 requests
from 2026-12-20 to 12-22). Operator decision (2026-12-24): keep the permit as it is, stop the needless asks.

HOW. Judge with both copies. Both let the change through: done, no network. Otherwise a session is about to be held,
so main is fetched once and the list just fetched decides (never the local `origin/main` pointer, which can be old or
moved). Anything that goes wrong (no checkout, no network, a list this version cannot fully read, an error while
judging) leaves the bundled copy in charge, exactly as before. It never ends in "nothing is gated".
The hold message says which list decided.

TIME. register.ts stops a check after 10 seconds and then allows the call, so git work here has a small budget.

THE DESK'S FIRST STEP (scripts/ci/lch600_review_desk.md) uses the same list:
    python3 rules_source.py --files <path> ...      # a plan: every file it will touch
    python3 rules_source.py --branch <branch>       # a finished PR
Last line: RESULT=REVIEW NEEDED <files> | RESULT=NO REVIEW NEEDED | RESULT=NOT CHECKED <why>. Exit 0, 0, 2.

Review by 2027-02-23, with the gate itself. Self-test: python3 rules_source.py --selftest
"""
from __future__ import annotations

import importlib.util
import json
import os
import posixpath
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
OWNER, REPO = "brand-bridge-media", "bbm-infrastructure"  # where the list lives, whatever repo is being changed
LIST_PATH = "claude-mods/lch600-review-gate/hooks/paths.json"
BUDGET_S = 3.0      # for this module's own git calls
HARD_STOP_S = 9.0   # after process start: leaves a second to print the bundled answer before the 10 s cut-off
START = time.monotonic()
# Everything this version understands. A key or rule outside these means main's list is newer than this code.
TOP_KEYS = {"mode", "shadow_until", "bash_mode", "bash_shadow_until", "plan", "default", "repos"}
PLAN_KEYS = {"mode", "shadow_until"}
REPO_KEYS = {"gate", "not_gated", "new_ok", "append_ok", "retire_ok", "derived", "ask_seconds"}
RULE_KEYS = {"rule", "refuse", "grow", "shrink"}


def _named(d, allowed: set, where: str) -> dict:
    if not isinstance(d, dict):
        raise ValueError(f"{where} is not an object")
    extra = sorted(k for k in d if not k.startswith("_") and k not in allowed)
    if extra:
        raise ValueError(f"{where} has settings this version does not know: {', '.join(extra)}")
    return d


def _strings(v, where: str) -> None:
    if not isinstance(v, list) or not all(isinstance(s, str) and s for s in v):
        raise ValueError(f"{where} is not a list of names")


def parse(text: str, gate) -> dict:
    """main's list, or ValueError when any part of it is something this version cannot apply in full."""
    data = _named(json.loads(text), TOP_KEYS, "the list")
    plan = _named(data.get("plan"), PLAN_KEYS, "plan")
    if plan.get("mode") not in ("shadow", "enforce") or not gate._when(str(plan.get("shadow_until")) + "T00:00:00+00:00"):
        raise ValueError("plan needs a mode and a date")
    repos = _named(data.get("repos"), set(data.get("repos") or ()), "repos")
    if f"{OWNER}/{REPO}" not in repos:
        raise ValueError(f"repos has no {REPO} entry")
    for name, r in [*repos.items(), ("default", data.get("default"))]:
        _named(r, REPO_KEYS, name)
        if not r.get("gate"):
            raise ValueError(f"{name} gates nothing")
        for kind in ("new_ok", "append_ok", "retire_ok"):
            for pat, cfg in _named(r.get(kind, {}), set(r.get(kind) or ()), f"{name} {kind}").items():
                _named(cfg, RULE_KEYS, f"{name} {pat}")
                for k in RULE_KEYS - {"rule"}:
                    _strings(cfg.get(k, ["-"]) or ["-"], f"{name} {pat} {k}")
        for pat, cfg in _named(r.get("derived"), set(r.get("derived") or ()), f"{name} derived").items():
            gen = _named(cfg, {"generator"}, f"{name} {pat}").get("generator")
            _strings([gen], f"{name} {pat} generator")
    # The gate's own checks last (mode, dates, list types, rule names); it reads a file, so hand it one.
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "paths.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return gate.load_rules(path)


def budgeted(now=time.monotonic):
    """A git runner that stops answering once the budget is spent; every caller reads that as "could not"."""
    end = min(now() + BUDGET_S, START + HARD_STOP_S)

    def run(argv: list) -> tuple[int, str]:
        try:
            # Past the end the timeout is negative, which stops the command at once.
            r = subprocess.run(argv, capture_output=True, text=True, timeout=end - now(),
                               env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
            return r.returncode, r.stdout
        except (OSError, ValueError, subprocess.SubprocessError):
            return 127, ""
    return run


def checkout(gate, near: str | None, run) -> str | None:
    """A bbm-infrastructure checkout: the one the edited file is in, else wherever the gate finds one."""
    if near:
        rc, url = run(["git", "-C", near, "remote", "get-url", "origin"])
        if rc == 0 and gate.same_repo(url, OWNER, REPO):
            return near
    return gate.find_checkout(OWNER, REPO, run)


def fetched_commit(top: str, run) -> str | None:
    """Fetch main and return the commit GitHub answered with. The FETCH_HEAD line must name main: another process in
    the same checkout can fetch its own branch in between, and that branch may carry its own copy of the list."""
    if run(["git", "-C", top, "fetch", "-q", "--no-tags", "origin", "main"])[0] != 0:
        return None
    _, out = run(["git", "-C", top, "rev-parse", "--git-path", "FETCH_HEAD"])
    try:  # a failed rev-parse answers "", and opening the folder itself is an OSError
        with open(os.path.join(top, out.strip()), encoding="utf-8") as fh:
            line = next((ln for ln in fh if "branch 'main' of " in ln), "")
    except OSError:
        return None
    return line.split("\t")[0].strip() or None


def read_list(top: str, commit: str, gate, run) -> dict:
    rc, text = run(["git", "-C", top, "show", f"{commit}:{LIST_PATH}"])
    if rc != 0:
        raise ValueError("the list could not be read")
    return parse(text, gate)


def _note(out: dict | None, which: str) -> dict | None:
    """The answer, with the list that decided it added to whatever text the session will read."""
    h = (out or {}).get("hookSpecificOutput") or {}
    for k in ("permissionDecisionReason", "additionalContext"):
        if h.get(k):
            return dict(out, hookSpecificOutput=dict(h, **{k: f"{h[k]}\nFile list used: {which}."}))
    return out


def decide(gate, bundled: dict, answer, near: str | None = None, run=None) -> dict | None:
    """The hook's answer. `answer(rules)` is the check itself, run with one list or the other."""
    mine = answer(bundled)
    run = run or budgeted()
    why = "no bbm-infrastructure checkout to read main from"
    try:
        top = checkout(gate, near, run)
        if top:
            if mine is None:
                try:
                    agreed = answer(read_list(top, "origin/main", gate, run)) is None
                except Exception:  # noqa: BLE001 - an old or damaged local copy settles nothing: ask GitHub below
                    agreed = False
                if agreed:
                    return None
            why = "main could not be fetched"
            commit = fetched_commit(top, run)
            if commit:
                why = f"main's list at {commit[:9]} could not be used"
                return _note(answer(read_list(top, commit, gate, run)), f"main at {commit[:9]}")
    except Exception as exc:  # noqa: BLE001 - whatever failed, the bundled copy still decides
        why += f" ({exc})"
    return _note(mine, f"the copy built into this mod, because {why}")


# ---- the desk's first step ------------------------------------------------------------------------------------------

def unplaced(names: list[str], top: str, commit: str, run) -> list[str]:
    """The names that cannot be judged. The gate matches exact repo paths, so `./x`, a full path, a short name or a
    folder would match nothing and read as "no review needed". A name counts only as a file on main, or as a new file
    in a folder that is on main (a new file at the top of the repo has no such folder, so it is not taken on trust)."""
    def kind(path: str) -> str:
        return run(["git", "-C", top, "cat-file", "-t", f"{commit}:{path}"])[1].strip()

    def placed(name: str) -> bool:
        if posixpath.normpath(name) != name:
            return False
        here, folder = kind(name), posixpath.dirname(name)
        return here == "blob" or (not here and folder != "" and kind(folder) == "tree")
    return [n for n in names if not placed(n)]


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def cli(argv: list[str], run=None) -> int:
    """`--files` is judged as a plan (the edit-time rule), `--branch` as a finished PR; the two differ for some
    workflow files. Only a list fetched now counts here: a desk answer must not rest on an old copy."""
    plan = _load("lch600_plan_stage", "plan_stage.py")
    gate, names = plan.gate, argv[1:]
    run = run or gate._run
    if argv[:1] not in (["--files"], ["--branch"]) or not names:
        print("RESULT=NOT CHECKED usage: rules_source.py --files <path> ... | --branch <branch>")
        return 2
    try:
        top = checkout(gate, None, run)
        commit = fetched_commit(top, run) if top else None
        if not commit:
            raise ValueError("main could not be fetched from a bbm-infrastructure checkout")
        r = gate.repo_rules(read_list(top, commit, gate, run), OWNER, REPO)
        if argv[0] == "--files":
            lost = unplaced(names, top, commit, run)
            if lost:
                raise ValueError("not a file on main, nor a new file in a folder on main: " + ", ".join(lost))
            hit = [f for f in names if plan.asks_plan(f, r)]
        else:
            changes = gate.changed_files({"tool_input": {"owner": OWNER, "repo": REPO, "head": names[0]}}, r, run)
            if not changes:
                raise ValueError(f"no changes could be read for branch {names[0]}")
            hit = gate.gated_changes(changes, r)
    except Exception as exc:  # noqa: BLE001 - never "no review needed" on a failure
        print(f"RESULT=NOT CHECKED {exc}")
        return 2
    print(f"list: main at {commit[:9]}")
    print("RESULT=REVIEW NEEDED " + ", ".join(hit) if hit else "RESULT=NO REVIEW NEEDED")
    return 0


# ---- selftest -------------------------------------------------------------------------------------------------------

def _selftest() -> int:
    import contextlib
    import copy
    import io
    results: list[bool] = []

    def check(label, got, want):
        results.append(got == want)
        if got != want:
            print(f"FAIL {label}: got {got!r}, want {want!r}")

    plan = _load("lch600_plan_stage", "plan_stage.py")
    gate = plan.gate
    bundled = gate.load_rules()  # the built-in copy only, so a change on main can never turn this selftest red
    text = json.dumps(bundled)

    # What counts as a list this version can apply.
    check("parse: the shipped list is accepted", parse(text, gate), bundled)

    def refused(change) -> bool:
        d = copy.deepcopy(bundled)
        change(d)
        try:
            parse(json.dumps(d), gate)
            return False
        except Exception:  # noqa: BLE001 - any refusal counts
            return True
    infra = f"{OWNER}/{REPO}"
    wf = ".github/workflows/*.yml"
    bad = {
        "no plan block": lambda d: d.pop("plan"),
        "a plan mode it does not know": lambda d: d["plan"].update(mode="off"),
        "a plan with no date": lambda d: d["plan"].update(shadow_until="soon"),
        "an unknown plan setting": lambda d: d["plan"].update(new=1),
        "an unknown top setting": lambda d: d.update(extra={}),
        "an unknown repo setting": lambda d: d["repos"][infra].update(maybe_ok={}),
        "an unknown rule setting": lambda d: d["repos"][infra]["append_ok"][wf].update(unless=["x"]),
        "an unknown rule name": lambda d: d["repos"][infra]["append_ok"][wf].update(rule="new_rule"),
        "an unknown retire rule": lambda d: d["repos"][infra]["retire_ok"][wf].update(rule="new_rule"),
        "a refuse list that is text": lambda d: d["repos"][infra]["append_ok"][wf].update(refuse="deploy*"),
        "a refuse list with an empty name": lambda d: d["repos"][infra]["append_ok"][wf].update(refuse=[""]),
        "a derived entry that is not an object": lambda d: d["repos"][infra]["derived"].update({"a.yml": "gen.py"}),
        "a derived entry with no generator": lambda d: d["repos"][infra]["derived"].update({"a.yml": {}}),
        "a derived entry with an unknown setting": lambda d: d["repos"][infra]["derived"].update({"a.yml": {"generator": "g", "x": 1}}),
        "an empty gate": lambda d: d["repos"][infra].update(gate=[]),
        "an empty default gate": lambda d: d["default"].update(gate=[]),
        "no default": lambda d: d.pop("default"),
        "no entry for bbm-infrastructure": lambda d: d["repos"].pop(infra),
        "repos as a list": lambda d: d.update(repos=[infra]),
        "a mode the gate refuses": lambda d: d.update(mode="off"),
    }
    for label, change in bad.items():
        check(f"parse: refused, {label}", refused(change), True)
    check("parse: a new _note is fine", refused(lambda d: d.update(_new_note="x")), False)
    check("parse: an empty refuse list is fine", refused(lambda d: d["repos"][infra]["append_ok"][wf].update(refuse=[])), False)
    for label, t in {"not JSON": "nope", "a JSON list": "[]", "empty": ""}.items():
        try:
            parse(t, gate)
            check(f"parse: refused, {label}", "accepted", "refused")
        except ValueError:
            check(f"parse: refused, {label}", "refused", "refused")

    # The time budget.
    rc, out = budgeted()(["git", "--version"])
    check("budget: a command runs and its text comes back", (rc, str(out).startswith("git version")), (0, True))
    ticks = iter([START, START + 0.1, START + BUDGET_S + 1])
    run = budgeted(lambda: next(ticks))
    check("budget: inside it, git answers", run(["git", "--version"])[0], 0)
    check("budget: past it, nothing runs", run(["git", "--version"]), (127, ""))
    late = iter([START + HARD_STOP_S - 0.5, START + HARD_STOP_S + 0.1])
    check("budget: the hard stop wins over a fresh budget", budgeted(lambda: next(late))(["git", "--version"]), (127, ""))
    check("budget: a missing program is a failure, not a crash", budgeted()(["/no/such/program"]), (127, ""))
    slow = iter([START, START + BUDGET_S - 0.05])
    check("budget: a slow command is cut off", budgeted(lambda: next(slow))(["sleep", "5"]), (127, ""))
    check("budget: whole check ends before register.ts gives up at 10 s", 0 < BUDGET_S <= 3 and HARD_STOP_S < 10, True)

    # The choice, against real git: a "GitHub" repo and a clone whose origin URL is answered as the real one.
    hold_path, free_path = "scripts/ci/merge_route.py", "docs/a.md"

    def variant(change=None):
        d = copy.deepcopy(bundled)
        if change:
            change(d["repos"][infra])
        return json.dumps(d)
    frees = variant(lambda r: r.setdefault("not_gated", []).append(hold_path))
    gates_doc = variant(lambda r: r["gate"].append(free_path))

    def answer_for(path):
        def answer(rules):
            if not plan.asks_plan(path, gate.repo_rules(rules, OWNER, REPO)):
                return None
            return {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "HELD"}}
        return answer

    with tempfile.TemporaryDirectory() as td:
        hub, top = os.path.join(td, "hub"), os.path.join(td, "clone")

        def git(where, *a):
            return subprocess.run(["git", "-C", where, "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                  check=True, capture_output=True, text=True).stdout.strip()

        def publish(body):
            full = os.path.join(hub, LIST_PATH)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as fh:
                fh.write(body)
            git(hub, "add", "-A")
            git(hub, "commit", "-q", "--allow-empty", "-m", "x")
            return git(hub, "rev-parse", "HEAD")
        os.makedirs(hub)
        git(hub, "init", "-q", "-b", "main")
        for path in (hold_path, free_path):
            os.makedirs(os.path.dirname(os.path.join(hub, path)), exist_ok=True)
            with open(os.path.join(hub, path), "w", encoding="utf-8") as fh:
                fh.write("on main\n")
        publish(text)
        subprocess.run(["git", "clone", "-q", hub, top], check=True, capture_output=True)
        calls: list[list[str]] = []
        broken: set[str] = set()

        def fake(argv):
            calls.append(argv)
            if broken & set(argv):
                return 1, ""
            if "get-url" in argv:
                return (0, f"https://github.com/{infra}.git\n") if argv[2] == top else (2, "")
            return gate._run(argv)

        def go(path, near=top):
            calls.clear()
            out = decide(gate, bundled, answer_for(path), near, fake)
            return ((out or {}).get("hookSpecificOutput") or {}).get("permissionDecisionReason", "")

        def fetches():
            return sum("fetch" in c for c in calls)

        check("both let it through: allowed", go(free_path), "")
        check("both let it through: no network", fetches(), 0)
        sha = git(hub, "rev-parse", "HEAD")
        check("gated on main: held, and the message names main's commit", go(hold_path), f"HELD\nFile list used: main at {sha[:9]}.")
        check("about to hold: main fetched once", fetches(), 1)

        sha = publish(frees)
        check("main let the file go, local copies both old: allowed", go(hold_path), "")
        publish(text)
        git(top, "update-ref", "refs/remotes/origin/main", sha)
        check("a moved local pointer to a looser list does not lift the hold", go(hold_path).startswith("HELD"), True)

        sha = publish(gates_doc)
        git(top, "fetch", "-q", "origin", "main")
        check("newly gated on main: held", go(free_path), f"HELD\nFile list used: main at {sha[:9]}.")
        broken = {"fetch"}
        check("no network, only main's old copy gates it: the built-in list decides", go(free_path), "")
        out = go(hold_path)
        check("no network: held on the built-in list", out.startswith("HELD\nFile list used: the copy built into this mod"), True)
        check("no network: the message says why", "main could not be fetched" in out, True)
        broken = {"--git-path"}
        check("FETCH_HEAD cannot be located: built-in list", "main could not be fetched" in go(hold_path), True)
        broken = set()

        publish("{}")
        out = go(hold_path)
        check("an unusable list on main: held on the built-in list, with the reason",
              out.startswith("HELD") and "could not be used (" in out and "built into" in out, True)
        git(top, "fetch", "-q", "origin", "main")
        check("an unusable list on main never holds an ungated file", go(free_path), "")
        check("an unusable local copy settles nothing: GitHub is asked", fetches(), 1)
        git(hub, "rm", "-q", LIST_PATH)
        git(hub, "commit", "-qm", "gone")
        check("the list is missing on main: held on the built-in list", "could not be read" in go(hold_path), True)

        def fussy(rules):
            if rules is not bundled:
                raise KeyError("judging failed")
            return answer_for(hold_path)(rules)
        publish(text)
        out = decide(gate, bundled, fussy, top, fake)
        check("judging with main's list fails: the built-in answer stands",
              out["hookSpecificOutput"]["permissionDecisionReason"].startswith("HELD\nFile list used: the copy built"), True)

        # FETCH_HEAD left by another process's fetch of its own branch.
        git(hub, "branch", "side")
        head_file = os.path.join(top, ".git", "FETCH_HEAD")

        def raced(argv):
            rc, out = fake(argv)
            if "fetch" in argv:
                git(top, "fetch", "-q", "origin", "side")
            return rc, out
        check("a side branch in FETCH_HEAD is not main", fetched_commit(top, raced), None)
        os.remove(head_file)
        broken = set()
        check("no FETCH_HEAD file at all", fetched_commit(top, lambda a: (0, ".git/FETCH_HEAD\n")), None)

        # Finding the checkout.
        real_find, asked = gate.find_checkout, []
        gate.find_checkout = lambda o, r, run: asked.append((o, r)) or None
        try:
            check("the edited file's own checkout is used first", (checkout(gate, top, fake), asked), (top, []))
            asked.clear()
            check("git failed but printed the right address: not trusted",
                  (checkout(gate, top, lambda a: (1, f"https://github.com/{infra}.git\n")), len(asked)), (None, 1))
            asked.clear()
            check("a file in another repo: look elsewhere", (checkout(gate, td, fake), asked), (None, [(OWNER, REPO)]))
            out = go(hold_path, td)
            check("no checkout: held on the built-in list, and it says so", out.startswith("HELD") and "no bbm-infrastructure checkout" in out, True)
            check("no checkout: an ungated file still passes", go(free_path, None), "")
            gate.find_checkout = lambda o, r, run: top

            # The desk's command.
            def desk(*argv):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = _desk(list(argv))
                return rc, buf.getvalue().strip().splitlines()[-1]

            def _desk(argv):
                global _load
                keep = _load
                _load = lambda *a: plan  # noqa: E731 - the desk command must judge with this test's gate
                try:
                    return cli(argv, fake)
                finally:
                    _load = keep
            check("desk: a gated file needs a review", desk("--files", free_path, hold_path), (0, f"RESULT=REVIEW NEEDED {hold_path}"))
            check("desk: no gated file", desk("--files", free_path), (0, "RESULT=NO REVIEW NEEDED"))
            publish(frees)
            check("desk: main's list decides, not the built-in one", desk("--files", hold_path), (0, "RESULT=NO REVIEW NEEDED"))
            publish(text)
            # A gated file written any other way must never read as "no review needed" (desk review round 2, item 1).
            for name in ("./" + hold_path, os.path.join(top, hold_path), f"{REPO}/{hold_path}", "scripts/ci", "scripts/ci/",
                         "ci/merge_route.py", "merge_route.py", "scripts//ci/merge_route.py", "../" + hold_path, "", "."):
                rc, line = desk("--files", free_path, name)
                check(f"desk: {name!r} is NOT CHECKED", (rc, line.startswith("RESULT=NOT CHECKED not a file on main")), (2, True))
            check("desk: a new file in a gated folder needs a review", desk("--files", "scripts/ci/brand_new.py"),
                  (0, "RESULT=REVIEW NEEDED scripts/ci/brand_new.py"))
            check("desk: usage", desk("--files")[0], 2)
            check("desk: unknown option", desk("--what", "x")[0], 2)
            check("desk: no option", desk()[0], 2)
            git(hub, "checkout", "-q", "-b", "gated-branch")
            with open(os.path.join(hub, hold_path), "w", encoding="utf-8") as fh:
                fh.write("x\n")
            git(hub, "add", "-A")
            git(hub, "commit", "-qm", "x")
            git(hub, "checkout", "-q", "main")
            git(hub, "branch", "empty-branch")
            check("desk: a branch that changes a gated file", desk("--branch", "gated-branch"), (0, f"RESULT=REVIEW NEEDED {hold_path}"))
            rc, line = desk("--branch", "empty-branch")
            check("desk: a branch with nothing to read is NOT CHECKED", (rc, line.startswith("RESULT=NOT CHECKED no changes")), (2, True))
            broken = {"fetch"}
            rc, line = desk("--files", free_path)
            check("desk: main not fetched is NOT CHECKED, never a pass", (rc, line.startswith("RESULT=NOT CHECKED main could not")), (2, True))
            gate.find_checkout = lambda o, r, run: None
            check("desk: no checkout is NOT CHECKED", desk("--files", free_path)[0], 2)
        finally:
            gate.find_checkout = real_find

    note = {"hookSpecificOutput": {"additionalContext": "NOTE"}}
    check("a shadow note names the list too", _note(note, "x")["hookSpecificOutput"]["additionalContext"], "NOTE\nFile list used: x.")
    check("nothing to say stays nothing", _note(None, "x"), None)

    print(f"selftest: {sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else cli(sys.argv[1:]))

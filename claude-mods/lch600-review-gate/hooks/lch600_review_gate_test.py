"""Selftests for lch600-review-gate.py (LC-2209), kept apart so the hook stays under the LC-1983 size limit.

WHY A SEPARATE FILE. The checks are three times the size of the code they test. Run them through the hook
(`python3 lch600-review-gate.py --selftest`), which hands this module its own namespace, so the mutation
harness, which edits the hook and re-runs that command, still exercises the edited code.
"""
import os
import sys
import tempfile


def main_moved_checks(m, infra, check) -> None:
    """HEALTH-1152: main gained a list entry after the branch was cut. A real repo, because the fault was in which commit
    git was asked for, and a fake answers whatever it is asked."""
    path = "scripts/ci/tests_suites.config.json"

    def body(paths, other=1):
        return m.json.dumps({"trimmed_pr_paths": {"s": paths}, "other": other})
    with tempfile.TemporaryDirectory() as top:
        def git(*a):
            m.subprocess.run(["git", "-C", top, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)

        def commit(text):
            with open(os.path.join(top, path), "w", encoding="utf-8") as fh:
                fh.write(text)
            git("add", path)
            git("commit", "-qm", "x")
        os.makedirs(os.path.join(top, os.path.dirname(path)))
        git("init", "-q", "-b", "main")
        commit(body(["a", "b"]))
        for name, text in {"adds": body(["a", "b", "mine"]), "removes": body(["a"]), "other-key": body(["a", "b"], 2)}.items():
            git("checkout", "-q", "-b", name, "main")
            commit(text)
        git("checkout", "-q", "main")
        commit(body(["a", "b", "theirs"]))
        git("update-ref", "refs/remotes/origin/main", "main")

        def gated(branch, mb=None):
            git("checkout", "-q", branch)  # the index then holds the branch's own copy, as in a session and in `quick`

            def run(argv):
                return mb if mb is not None and "merge-base" in argv else m._run(argv)
            return m.gated_changes(m.changes_from_git(top, "main", branch, infra, run=run), infra)
        check("main moved: an add-only branch passes", gated("adds"), [])
        check("main moved: a branch that removes an entry is gated", gated("removes"), [path])
        check("main moved: a branch that changes another key is gated", gated("other-key"), [path])
        for label, mb in {"git failed": (128, ""), "empty answer": (0, "\n")}.items():
            check(f"no fork point ({label}): a removal is gated", gated("removes", mb), [path])
            check(f"no fork point ({label}): an addition is gated too", gated("adds", mb), [path])
        fork = m._run(["git", "-C", top, "merge-base", "origin/main", "adds"])[1]
        check("no fork point (git failed but printed a commit): gated", gated("adds", (1, fork)), [path])


def run(m) -> int:
    globals().update({k: v for k, v in vars(m).items() if not k.startswith("__")})
    results: list[tuple[str, bool]] = []

    def check(label, got, want):
        results.append((label, got == want))
        if got != want:
            print(f"FAIL {label}: got {got!r}, want {want!r}")

    rules = load_rules()
    infra = repo_rules(rules, "brand-bridge-media", "bbm-infrastructure")
    check("rules: repo lookup ignores case", repo_rules(rules, "Brand-Bridge-Media", "BBM-Infrastructure") is infra, True)
    check("rules: unknown repo gets default", repo_rules(rules, "o", "r") is rules["default"], True)
    check("rules: shipped in enforce mode (operator decision 2026-12-20, LC-2209)", rules["mode"], "enforce")

    def ch(path, status="M", removed=(), added=(), hunks=None, base=None, head=None):
        return {"path": path, "status": status, "removed": list(removed), "added": list(added),
                "hunks": [list(added)] if hunks is None and added else hunks or [], "base_text": base, "head_text": head}

    check("edit to a workflow gated", gated_changes([ch(".github/workflows/deploy.yml")], infra), [".github/workflows/deploy.yml"])
    end = str(rules["shadow_until"])
    after = (datetime.fromisoformat(end) + timedelta(days=1)).strftime("%Y-%m-%d")
    check(f"rules: a shadow end date is still readable ({end})", today_ok_for_shadow(rules), True)
    check("shadow: day after the end fails", today_ok_for_shadow(dict(rules, mode="shadow"), after), False)
    check("shadow: last day passes", today_ok_for_shadow(dict(rules, mode="shadow"), end), True)
    check("enforce: no end date needed", today_ok_for_shadow(dict(rules, mode="enforce"), "2099-01-01"), True)
    check("generated tests.yml, generator unchanged: passes", gated_changes([ch(".github/workflows/tests.yml")], infra), [])
    check("generated tests.yml, generator changed: gated", gated_changes(
          [ch(".github/workflows/tests.yml"), ch("scripts/ci/tests_suites.py")], infra),
          [".github/workflows/tests.yml", "scripts/ci/tests_suites.py"])
    check("generated manifest, generator unchanged: passes", gated_changes([ch("scripts/ci/tests_suites.json")], infra), [])
    DISPATCH = ["name: x", "on:", "  workflow_dispatch:", "    inputs:", "      a: {}", "jobs:", "  j:", "    runs-on: x"]
    check("deleted workflow gated", gated_changes([ch(".github/workflows/x.yml", "D")], infra), [".github/workflows/x.yml"])
    check("new test-*.yml, dispatch only: passes", gated_changes([ch(".github/workflows/test-foo.yml", "A", added=DISPATCH)], infra), [])
    check("new run-*.yml, dispatch + call: passes", gated_changes([ch(".github/workflows/run-foo.yml", "A",
          added=["on: [workflow_dispatch, workflow_call]"])], infra), [])
    check("new test-*.yml on pull_request: gated", gated_changes([ch(".github/workflows/test-foo.yml", "A",
          added=["on:", "  pull_request:", "  workflow_dispatch:"])], infra), [".github/workflows/test-foo.yml"])
    check("new run-*.yml on schedule: gated", gated_changes([ch(".github/workflows/run-foo.yml", "A",
          added=["'on':", "  schedule:", "    - cron: '0 * * * *'"])], infra), [".github/workflows/run-foo.yml"])
    check("new test-*.yml with no on: gated", gated_changes([ch(".github/workflows/test-foo.yml", "A", added=["jobs:"])], infra),
          [".github/workflows/test-foo.yml"])
    check("triggers: inline push", workflow_triggers(["on: push # c"]), {"push"})
    check("triggers: list form", workflow_triggers(["on:", "  - push", "  - workflow_dispatch"]), {"push", "workflow_dispatch"})
    check("triggers: nested keys ignored", workflow_triggers(["on:", "  workflow_call:", "    inputs:", "      pull_request: {}"]),
          {"workflow_call"})
    check("triggers: blank and comment lines skipped", workflow_triggers(["on:", "", "  # x", "  workflow_dispatch:"]),
          {"workflow_dispatch"})
    check("triggers: empty on block", workflow_triggers(["on:", "jobs:"]), None)
    check("edited run-*.yml gated", gated_changes([ch(".github/workflows/run-foo.yml")], infra), [".github/workflows/run-foo.yml"])
    # LC-2207 (board request 238): an in-place edit of a dispatch-only test-*/run-* job passes when it stays
    # dispatch-only and keeps its runners; anything else, or a side we cannot read, stays gated.
    WF = "\n".join(DISPATCH)
    WF2 = WF.replace("      a: {}", "      a: {}\n      b: {}")

    def edit(path, base, head):
        return [ch(path, removed=["x"], added=["y"], base=base, head=head)]
    check("edit: test-*.yml stays dispatch-only, same runner, passes",
          gated_changes(edit(".github/workflows/test-foo.yml", WF, WF2), infra), [])
    check("edit: run-*.yml stays dispatch + call, passes", gated_changes(edit(".github/workflows/run-foo.yml",
          WF, WF.replace("  workflow_dispatch:", "  workflow_dispatch:\n  workflow_call:")), infra), [])
    check("edit: adds pull_request, gated", gated_changes(edit(".github/workflows/test-foo.yml",
          WF, WF.replace("on:", "on:\n  pull_request:")), infra), [".github/workflows/test-foo.yml"])
    check("edit: adds schedule, gated", gated_changes(edit(".github/workflows/run-foo.yml",
          WF, WF.replace("on:", "on:\n  schedule:\n    - cron: '0 * * * *'")), infra), [".github/workflows/run-foo.yml"])
    check("edit: base was not dispatch-only, gated", gated_changes(edit(".github/workflows/run-foo.yml",
          WF.replace("on:", "on:\n  push:"), WF), infra), [".github/workflows/run-foo.yml"])
    check("edit: runs-on changed, gated", gated_changes(edit(".github/workflows/test-foo.yml",
          WF, WF.replace("runs-on: x", "runs-on: ubuntu-latest")), infra), [".github/workflows/test-foo.yml"])
    check("edit: no base text (connector), gated", gated_changes(edit(".github/workflows/test-foo.yml", None, WF), infra),
          [".github/workflows/test-foo.yml"])
    check("edit: unreadable on block, gated", gated_changes(edit(".github/workflows/test-foo.yml",
          "jobs:\n  j:\n    runs-on: x", "jobs:\n  j:\n    runs-on: x"), infra), [".github/workflows/test-foo.yml"])
    check("runs-on: block list kept as text", runs_on(["  j:", "    runs-on:", "      - self-hosted", "      - bbm-ci", "    steps:"]),
          ["- self-hosted\n- bbm-ci"])
    check("runs-on: blank and comment lines inside a block are skipped",
          runs_on(["    runs-on:", "", "      # pool", "      - a", "    steps:"]), ["- a"])
    check("runs-on: block list change differs", runs_on(["    runs-on:", "      - a"]) == runs_on(["    runs-on:", "      - b"]), False)
    check("content: text for an edited dispatch-only workflow", needs_content(".github/workflows/test-foo.yml", "M", infra), (True, True))
    check("content: no text for a new dispatch-only workflow", needs_content(".github/workflows/test-foo.yml", "A", infra), (True, False))
    check("dispatch edit: empty head refused", dispatch_edit(WF, ""), False)
    check("dispatch edit: no runs-on on either side, gated", dispatch_edit("on:\n  workflow_dispatch:\n",
          "on:\n  workflow_dispatch:\njobs:\n  x:\n    steps:\n      - run: echo hi\n"), False)
    check("new deploy workflow gated", gated_changes([ch(".github/workflows/deploy-x.yml", "A")], infra),
          [".github/workflows/deploy-x.yml"])
    block = ["# LC-1 new selftest", "run_one lc1_thing \\", "    python3 x.py --selftest \\", "    --quiet", ""]
    check("selftest: run_one block passes", gated_changes([ch("scripts/run_selftests.sh", added=block)], infra), [])
    check("selftest: exit 0 gated", gated_changes([ch("scripts/run_selftests.sh", added=["exit 0"])], infra),
          ["scripts/run_selftests.sh"])
    check("selftest: stray indented line gated", gated_changes([ch("scripts/run_selftests.sh", added=["  exit 0"])], infra),
          ["scripts/run_selftests.sh"])
    check("selftest: line after a block ends gated", gated_changes([ch("scripts/run_selftests.sh",
          added=["run_one a \\", "    x", "    exit 0"])], infra), ["scripts/run_selftests.sh"])
    check("selftest: edited line gated", gated_changes([ch("scripts/run_selftests.sh", removed=["a"], added=block)], infra),
          ["scripts/run_selftests.sh"])
    check("modified file with no hunks gated", gated_changes([ch("scripts/run_selftests.sh")], infra), ["scripts/run_selftests.sh"])
    tiers = {"_why": "x", "max_files": 9, "tier0": ["docs/*"], "tier2": ["a"], "tier1_pin": [],
             "label_tiers": {"t1_strict": ["s"], "t2": ["m"], "sql_classified": ["q"]}}

    def tiers_change(**kw):
        head = json.loads(json.dumps(tiers))
        for k, v in kw.items():
            if "." in k:
                a, b = k.split(".")
                head[a][b] = v
            else:
                head[k] = v
        return [ch("scripts/ci/risk_tiers.json", added=["x"], base=json.dumps(tiers), head=json.dumps(head))]
    check("risk tiers: tier2 grows, passes", gated_changes(tiers_change(tier2=["a", "b"]), infra), [])
    check("risk tiers: t1_strict grows, passes", gated_changes(tiers_change(**{"label_tiers.t1_strict": ["s", "t"]}), infra), [])
    check("risk tiers: tier0 grows, gated", gated_changes(tiers_change(tier0=["docs/*", "scripts/*"]), infra),
          ["scripts/ci/risk_tiers.json"])
    check("risk tiers: tier2 loses an entry, gated", gated_changes(tiers_change(tier2=["b"]), infra), ["scripts/ci/risk_tiers.json"])
    check("risk tiers: max_files changed, gated", gated_changes(tiers_change(max_files=99), infra), ["scripts/ci/risk_tiers.json"])
    check("risk tiers: sql_classified changed, gated", gated_changes(
          tiers_change(**{"label_tiers.sql_classified": ["q", "r"]}), infra), ["scripts/ci/risk_tiers.json"])
    check("risk tiers: _why changed, passes", gated_changes(tiers_change(_why="y"), infra), [])
    check("risk tiers: no base text (connector), gated", gated_changes([ch("scripts/ci/risk_tiers.json", added=["x"])], infra),
          ["scripts/ci/risk_tiers.json"])
    check("json grow: not an object", json_grow("[]", "[]", {"grow": []}), False)
    check("json grow: grow key turned into a string", json_grow('{"a": []}', '{"a": "x"}', {"grow": ["a"]}), False)
    check("json grow: nested parent not a dict", json_grow('{"a": {"b": []}}', '{"a": 1}', {"grow": ["a.b"]}), False)
    cfg = {"_why": "x", "exclude_jobs": {"j": "r"}, "trimmed_pr_paths": {"s1": ["a"]}, "min_suites": 3}

    def cfg_change(**kw):
        return [ch("scripts/ci/tests_suites.config.json", added=["x"], base=json.dumps(cfg), head=json.dumps(dict(cfg, **kw)))]
    check("suite config: new suite paths, passes", gated_changes(cfg_change(trimmed_pr_paths={"s1": ["a"], "s2": ["b"]}), infra), [])
    check("suite config: suite gains a path, passes", gated_changes(cfg_change(trimmed_pr_paths={"s1": ["a", "c"]}), infra), [])
    check("suite config: suite loses a path, gated", gated_changes(cfg_change(trimmed_pr_paths={"s1": []}), infra),
          ["scripts/ci/tests_suites.config.json"])
    check("suite config: suite removed, gated", gated_changes(cfg_change(trimmed_pr_paths={}), infra),
          ["scripts/ci/tests_suites.config.json"])
    check("suite config: exclusion added, gated", gated_changes(cfg_change(exclude_jobs={"j": "r", "k": "r"}), infra),
          ["scripts/ci/tests_suites.config.json"])
    check("suite config: min_suites changed, gated", gated_changes(cfg_change(min_suites=1), infra),
          ["scripts/ci/tests_suites.config.json"])
    check("append to a non-append file gated", gated_changes([ch("scripts/ci/merge_train.json", added=["1"])], infra),
          ["scripts/ci/merge_train.json"])
    check("lines rule still works where configured", _append_passes({"rule": "lines"}, ch("x", added=["a"])), True)
    check("lines rule: no removed key", _append_passes({"rule": "lines"}, {"added": ["a"]}), True)
    check("lines rule: no added key", _append_passes({"rule": "lines"}, {"removed": ["a"]}), False)
    check("append rule: row kept with a comma", _is_append(["a"], ["a,", "b"]), True)
    check("only gained: list against a map", _only_gained([], {}), False)
    check("only gained: map against a list", _only_gained({}, []), False)
    check("content: ungated file in a rule map", needs_content("x", "A", {"gate": [], "new_ok": {"x": {"rule": "dispatch_only"}},
          "append_ok": {}}), (False, False))
    check("flow text: no seconds question by default", "seconds" in flow_text(["a"]), False)
    check("unknown rule never passes", _append_passes({"rule": "nope"}, ch("x", added=["a"])), False)
    check("unknown new rule never passes", _new_passes({"rule": "nope"}, ch("x", "A", added=["on: workflow_dispatch"])), False)
    check("content: hunks for an append file", needs_content("scripts/run_selftests.sh", "M", infra), (True, False))
    check("content: text for a json_grow file", needs_content("scripts/ci/risk_tiers.json", "M", infra), (True, True))
    check("content: nothing for a plain gated file", needs_content(".github/workflows/deploy.yml", "M", infra), (False, False))
    check("content: nothing for an ungated file", needs_content("README.md", "M", infra), (False, False))
    # LC-2209 (board request 602): not_gated carve-outs and the dispatch_leaf widening.
    check("not_gated: operator mail script passes", gated_changes([ch("scripts/ci/needs_you_mail.py")], infra), [])
    check("not_gated: incident_mail_* glob passes", gated_changes([ch("scripts/ci/incident_mail_gate.py")], infra), [])
    check("not_gated: a desk doc passes", gated_changes([ch("scripts/ci/lch600_review_desk.md")], infra), [])
    check("not_gated: merge tick still gated", gated_changes([ch("scripts/ci/trunk_admit.py")], infra), ["scripts/ci/trunk_admit.py"])
    check("not_gated: no content read", needs_content("scripts/ci/needs_you_mail.py", "M", infra), (False, False))
    check("not_gated: absent key is no carve-out", gated_changes([ch("a.py")], {"gate": ["*"], "new_ok": {}, "append_ok": {},
          "derived": {}}), ["a.py"])
    leaf_new = ["on:", "  workflow_dispatch: {}", "jobs:", "  j:", "    runs-on: x"]
    called = ["on:", "  workflow_call: {}", "jobs:", "  j:", "    runs-on: x"]
    pushed = ["on:", "  workflow_dispatch: {}", "  push:", "    branches: [main]", "jobs:", "  j:", "    runs-on: x"]
    check("leaf: new dispatch-only email-routing-setup.yml passes (request 602)",
          gated_changes([ch(".github/workflows/email-routing-setup.yml", "A", added=leaf_new)], infra), [])
    check("leaf: new manual-only workflow passes", gated_changes([ch(".github/workflows/app-tool.yml", "A", added=leaf_new)],
          infra), [])
    check("leaf: new reusable (workflow_call) workflow gated",
          gated_changes([ch(".github/workflows/app-tool.yml", "A", added=called)], infra), [".github/workflows/app-tool.yml"])
    check("leaf: new push-triggered workflow gated",
          gated_changes([ch(".github/workflows/app-tool.yml", "A", added=pushed)], infra), [".github/workflows/app-tool.yml"])
    check("leaf: new deploy-* manual workflow gated (refuse)",
          gated_changes([ch(".github/workflows/deploy-x.yml", "A", added=leaf_new)], infra), [".github/workflows/deploy-x.yml"])
    check("leaf: run-* keeps its older dispatch_only rule, refuse list not applied",
          gated_changes([ch(".github/workflows/run-db-migration-fix.yml", "A", added=leaf_new)], infra) != [], False)
    check("leaf: new rotate-* workflow gated (refuse)",
          gated_changes([ch(".github/workflows/rotate-key.yml", "A", added=leaf_new)], infra), [".github/workflows/rotate-key.yml"])
    base_leaf = "\n".join(leaf_new)
    check("leaf: manual-only edit, runners same, passes", gated_changes([ch(".github/workflows/app-tool.yml", added=["y"],
          base=base_leaf, head=base_leaf + "\n# note")], infra), [])
    check("leaf: edit adding workflow_call gated", gated_changes([ch(".github/workflows/app-tool.yml", added=["y"],
          base=base_leaf, head="\n".join(called))], infra), [".github/workflows/app-tool.yml"])
    check("leaf: edit of a reusable workflow gated", gated_changes([ch(".github/workflows/worker-canary-deploy.yml",
          added=["y"], base="\n".join(called), head="\n".join(called) + "\n# n")], infra),
          [".github/workflows/worker-canary-deploy.yml"])
    check("leaf: edit changing runners gated", gated_changes([ch(".github/workflows/app-tool.yml", added=["y"],
          base=base_leaf, head=base_leaf.replace("runs-on: x", "runs-on: y"))], infra), [".github/workflows/app-tool.yml"])
    check("leaf: needs base and head text", needs_content(".github/workflows/app-tool.yml", "M", infra), (True, True))
    check("leaf: refused name reads nothing", needs_content(".github/workflows/deploy-x.yml", "M", infra), (False, False))
    check("leaf: test-* keeps dispatch_only (workflow_call ok)",
          gated_changes([ch(".github/workflows/test-x.yml", "A", added=called)], infra), [])
    lane = {"_doc": "d", "on_ops": ["a"], "ops_callees": [], "ops_dispatched": ["b"], "pending": [], "exempt": {"k": "v"}}

    def lane_change(**kw):
        return [ch("infra/ops-lane.json", added=["x"], base=json.dumps(lane), head=json.dumps(dict(lane, **kw)))]
    check("ops-lane: on_ops grows, passes", gated_changes(lane_change(on_ops=["a", "c"]), infra), [])
    check("ops-lane: ops_dispatched grows, passes", gated_changes(lane_change(ops_dispatched=["b", "d"]), infra), [])
    check("ops-lane: exempt grows, gated", gated_changes(lane_change(exempt={"k": "v", "j": "w"}), infra), ["infra/ops-lane.json"])
    check("ops-lane: on_ops loses a job deleted in the same PR, the lane passes (the deleted file is judged alone)",
          gated_changes(lane_change(on_ops=[]) + [ch(".github/workflows/a", status="D")], infra), [".github/workflows/a"])
    check("ops-lane: on_ops loses a job whose file stays, gated", gated_changes(lane_change(on_ops=[]), infra), ["infra/ops-lane.json"])
    check("ops-lane: ops_dispatched loses a live job, gated", gated_changes(lane_change(ops_dispatched=[]), infra), ["infra/ops-lane.json"])
    check("shrink names: unreadable side", _shrink_ok_names({"base_text": "x", "head_text": "{}", "shrink_keys": ["a"]}, set()), False)
    check("shrink names: not objects", _shrink_ok_names({"base_text": "[]", "head_text": "[]", "shrink_keys": ["a"]}, set()), False)
    check("shrink names: head not an object", _shrink_ok_names({"base_text": "{}", "head_text": "[]", "shrink_keys": ["a"]}, set()), False)
    check("shrink names: base not an object", _shrink_ok_names({"base_text": "[]", "head_text": "{}", "shrink_keys": ["a"]}, set()), False)
    check("shrink names: a key that vanished is judged by json_grow, not here",
          _shrink_ok_names({"base_text": '{"a": ["x"]}', "head_text": "{}", "shrink_keys": ["a"]}, set()), True)
    check("shrink names: a key that became a list is not a loss",
          _shrink_ok_names({"base_text": '{"a": 1}', "head_text": '{"a": []}', "shrink_keys": ["a"]}, set()), True)
    check("shrink names: the deleted file matches", _shrink_ok_names({"base_text": '{"a": ["x.yml", "y"]}', "head_text": '{"a": ["y"]}',
          "shrink_keys": ["a"]}, {"x.yml"}), True)
    check("ops-lane: an entry leaves with a deleted non-workflow file of that name, gated",
          gated_changes(lane_change(on_ops=[]) + [ch("scripts/ci/a", status="D")], infra), ["infra/ops-lane.json", "scripts/ci/a"])
    check("ops-lane: an entry leaves while a workflow of that name is only edited, gated",
          gated_changes(lane_change(on_ops=[]) + [ch(".github/workflows/a", status="M")], infra), ["infra/ops-lane.json", ".github/workflows/a"])

    wf_text = "name: x\non:\n  workflow_dispatch:\njobs:\n  j:\n    runs-on: x\n"

    def del_run(grep_rc, grep_out=""):
        def run(argv):
            if "--name-status" in argv:
                return 0, "D\t.github/workflows/run-old.yml\n"
            if "merge-base" in argv:
                return 0, "f0\n"
            if "show" in argv:
                return (0, wf_text) if ("f0:" in argv[-1] or "s1^:" in argv[-1]) else (128, "")
            if "grep" in argv:
                return grep_rc, grep_out
            if "log" in argv:
                return 0, "s1\tLC-1 retire run-old\n"
            return 0, ""
        return run
    ch_d = changes_from_git("/c", "main", "origin/b", infra, run=del_run(1))
    check("git: a deleted workflow nothing names is read and passes", (ch_d[0]["referenced"], gated_changes(ch_d, infra)), (False, []))
    ch_d = changes_from_git("/c", "main", "origin/b", infra, run=del_run(0, "infra/x.json\n"))
    check("git: a deleted workflow still named is gated", gated_changes(ch_d, infra), [".github/workflows/run-old.yml"])
    check("git: an edited workflow is not name-searched", "referenced" in changes_from_git("/c", "main", "origin/b", infra,
          run=lambda a: (0, "M\t.github/workflows/run-old.yml\n") if "--name-status" in a else (0, ""))[0], False)
    check("git: a deleted ungated file is not name-searched", "referenced" in changes_from_git("/c", "main", "origin/b", infra,
          run=lambda a: (0, "D\tREADME.md\n") if "--name-status" in a else (0, ""))[0], False)
    check("replay: a deleted workflow nothing names passes", replay("d", rules, run=del_run(1)), [])
    check("replay: a deleted workflow still named is a would-deny", replay("d", rules, run=del_run(0, "x\n")),
          [("LC-1 retire run-old", [".github/workflows/run-old.yml"])])
    greps = []

    def edit_run(argv):
        if "grep" in argv:
            greps.append(argv)
        if "--name-status" in argv:
            return 0, "M\t.github/workflows/run-old.yml\n"
        if "show" in argv:
            return 0, wf_text
        if "log" in argv:
            return 0, "s1\tLC-1 edit run-old\n"
        return 0, ""
    replay("d", rules, run=edit_run)
    check("replay: an edited workflow is not name-searched", greps, [])
    check("ops-lane: on_ops swaps an entry (lose one, gain one), gated", gated_changes(lane_change(on_ops=["c"]), infra),
          ["infra/ops-lane.json"])
    check("ops-lane: exempt shrinks, gated", gated_changes(lane_change(exempt={}), infra), ["infra/ops-lane.json"])
    check("only_lost: not lists", _only_lost({"a": 1}, {"a": 1}), False)
    check("json shrink: a shrink-only key may not grow", json_grow('{"a": [1]}', '{"a": [1, 2]}', {"shrink": ["a"]}), False)
    check("json shrink: a shrink-only key may shrink", json_grow('{"a": [1, 2]}', '{"a": [1]}', {"shrink": ["a"]}), True)
    check("json shrink: nested key", json_grow('{"p": {"a": [1]}}', '{"p": {"a": []}}', {"shrink": ["p.a"]}), True)
    check("json shrink: nested sibling change still gated", json_grow('{"p": {"a": [1], "b": 1}}', '{"p": {"a": [], "b": 2}}',
          {"shrink": ["p.a"]}), False)

    # --- dispatch_retire (LC-2209): deleting a workflow only a person or the clock starts
    def gone(name, on, referenced=False):
        return dict(ch(f".github/workflows/{name}", status="D", base=f"name: x\non:\n{on}\njobs:\n  j:\n    runs-on: x\n"),
                    referenced=referenced)
    check("retire: dispatch-only run-* deleted, nothing names it, passes",
          gated_changes([gone("run-old.yml", "  workflow_dispatch: {}")], infra), [])
    check("retire: still named on the head (a caller), gated",
          gated_changes([gone("run-old.yml", "  workflow_dispatch:", referenced=True)], infra), [".github/workflows/run-old.yml"])
    check("retire: name search did not run, gated",
          gated_changes([gone("run-old.yml", "  workflow_dispatch:", referenced=None)], infra), [".github/workflows/run-old.yml"])
    check("retire: scheduled job deleted, gated (a watchdog could vanish)", gated_changes([gone("nightly.yml",
          "  schedule:\n    - cron: '0 1 * * *'\n  workflow_dispatch:")], infra), [".github/workflows/nightly.yml"])
    for nm in ("ci-watchdog.yml", "db-health.yml", "ci-breaker.yml", "floor-sweep.yml", "db-backup.yml", "run-mutation.yml",
               "run-canary.yml", "run-probe-x.yml"):
        check(f"retire: {nm} refused by name", gated_changes([gone(nm, "  workflow_dispatch:")], infra), [f".github/workflows/{nm}"])
    check("retire: push-triggered workflow deleted, gated", gated_changes([gone("x.yml", "  workflow_dispatch:\n  push:")], infra),
          [".github/workflows/x.yml"])
    check("retire: reusable (workflow_call) deleted, gated", gated_changes([gone("canary.yml", "  workflow_call:")], infra),
          [".github/workflows/canary.yml"])
    check("retire: pull_request workflow deleted, gated", gated_changes([gone("pr.yml", "  pull_request:")], infra), [".github/workflows/pr.yml"])
    check("retire: deploy-* refused by name", gated_changes([gone("deploy-x.yml", "  workflow_dispatch:")], infra), [".github/workflows/deploy-x.yml"])
    check("retire: *migration* refused by name", gated_changes([gone("fix-migration.yml", "  workflow_dispatch:")], infra),
          [".github/workflows/fix-migration.yml"])
    check("retire: unreadable base, gated", gated_changes([ch(".github/workflows/run-a.yml", status="D")], infra), [".github/workflows/run-a.yml"])
    check("retire: a deleted gated script is not a workflow, gated", gated_changes([ch("scripts/ci/x.py", status="D")], infra), ["scripts/ci/x.py"])
    check("retire: needs the base text, not hunks", needs_content(".github/workflows/run-a.yml", "D", infra), (False, True))
    check("retire: an edit is not a retirement", _rule_cfg(".github/workflows/x.yml", "M", infra)["rule"], "dispatch_leaf")
    main_moved_checks(m, infra, check)
    check("retire_passes: no on: block", retire_passes({"base_text": "jobs: {}", "referenced": False}), False)
    check("head_names: a hit", head_names(lambda a: (0, "infra/ops-lane.json\n"), "h", "run-a.yml"), True)
    check("head_names: no hit (grep exit 1)", head_names(lambda a: (1, ""), "h", "run-a.yml"), False)
    check("head_names: search failed", head_names(lambda a: (128, ""), "h", "run-a.yml"), None)
    check("head_names: searches the head ref in the clone", head_names(lambda a: (1, "") if a[:3] == ["git", "-C", "/c"] and a[-1] == "h"
          and a[-2] == "run-a.yml" else (128, ""), "h", "run-a.yml", "/c"), False)
    check("merge routes: fast_scheduled_workflows growth still gated", gated_changes([ch("scripts/ci/merge_routes.json",
          added=["x"], base='{"fast_scheduled_workflows": []}', head='{"fast_scheduled_workflows": ["a"]}')], infra),
          ["scripts/ci/merge_routes.json"])
    check("new file outside new_ok gated", gated_changes([ch("scripts/ci/new_gate.py", "A")], infra), ["scripts/ci/new_gate.py"])
    check("wrangler.toml gated", gated_changes([ch("cloudflare-workers/link/wrangler.toml")], infra),
          ["cloudflare-workers/link/wrangler.toml"])
    check("merge-governing mod gated", gated_changes([ch("claude-mods/t2-evidence-fill/hooks/x.py")], infra),
          ["claude-mods/t2-evidence-fill/hooks/x.py"])
    check("worker code not gated", gated_changes([ch("cloudflare-workers/x/src/index.ts"), ch("README.md")], infra), [])
    check("track epics not gated", gated_changes([ch("infra/track-epics.json")], infra), [])
    check("lookalike not gated", gated_changes([ch("docs/.github/workflows/x")], infra), [])
    guard = repo_rules(rules, "brand-bridge-media", "bbm-guardrails")
    check("guardrails: review policy gated", gated_changes([ch("review_policy.json")], guard), ["review_policy.json"])
    check("guardrails: other file not gated", gated_changes([ch("README.md")], guard), [])
    agent = repo_rules(rules, "brand-bridge-media", "bbm-refresh-agent")
    check("refresh-agent: budget gate gated", gated_changes([ch("agent/budget_gate.py")], agent), ["agent/budget_gate.py"])
    check("default: workflow gated", gated_changes([ch(".github/workflows/x.yml")], rules["default"]), [".github/workflows/x.yml"])
    check("append rule: removal with no match", _is_append(["x"], ["y"]), False)
    check("append rule: each removal used once", _is_append(["a", "a"], ["a,"]), False)
    check("append rule: pure additions", _is_append([], ["a"]), True)

    check("payload rules: named repo", payload_rules({"tool_input": {"owner": "brand-bridge-media", "repo": "bbm-guardrails"}},
          rules) is repo_rules(rules, "brand-bridge-media", "bbm-guardrails"), True)
    check("payload rules: nothing named", payload_rules({"tool_input": None}, rules) is rules["default"], True)
    check("payload rules: null owner", payload_rules({"tool_input": {"owner": None, "repo": "bbm-guardrails"}},
          rules) is rules["default"], True)
    check("exempt: title starts with LCH", is_exempt("LCH-612 fix runner", "x"), True)
    check("exempt: LCH mid-title is not", is_exempt("LC-2300 tune (refs LCH-600)", "x"), False)
    check("exempt: lch branch", is_exempt("t", "lch612-fix"), True)
    check("exempt: owner-prefixed lch branch", is_exempt("t", "o:LCH-612-fix"), True)
    check("exempt: LC branch is not", is_exempt("t", "lc612-fix"), False)
    check("exempt: project-thread branch is not", is_exempt("LC-1 t", "claude/project-thread-x"), False)
    check("exempt: nothing given", is_exempt(None, None), False)
    cfg = (frozenset({"LC-2300"}), frozenset({"LCH"}))
    check("exempt cfg: listed LC key by title", is_exempt("LC-2300 tune runner", "x", cfg), True)
    check("exempt cfg: listed LC key by branch", is_exempt("t", "lc2300-tune-runner", cfg), True)
    check("exempt cfg: listed LC key by owner-prefixed branch", is_exempt("t", "o:lc-2300-tune", cfg), True)
    check("exempt cfg: unlisted LC key by title", is_exempt("LC-2301 other work", "x", cfg), False)
    check("exempt cfg: unlisted LC key by branch", is_exempt("t", "lc2301-other", cfg), False)
    check("exempt cfg: LC-23 is not LC-2300 (title)", is_exempt("LC-23 other", "x", cfg), False)
    check("exempt cfg: lc23 is not LC-2300 (branch)", is_exempt("t", "lc23-other", cfg), False)
    check("exempt cfg: LC-230 is not LC-2300 (title)", is_exempt("LC-230 other", "x", cfg), False)
    check("exempt cfg: LC-23000 is not LC-2300 (title)", is_exempt("LC-23000 other", "x", cfg), False)
    check("exempt cfg: LC-23000 is not LC-2300 (branch)", is_exempt("t", "lc23000-x", cfg), False)
    check("exempt cfg: listed key mid-title is not", is_exempt("fix (LC-2300)", "x", cfg), False)
    check("exempt cfg: LCH still exempt", is_exempt("LCH-9 x", "y", cfg), True)
    pfx = (frozenset(), frozenset({"LC"}))
    check("exempt cfg: whole-project prefix by title", is_exempt("LC-1 anything", "x", pfx), True)
    check("exempt cfg: whole-project prefix by branch", is_exempt("t", "lc1-x", pfx), True)
    check("exempt cfg: prefix does not match a longer project", is_exempt("LCH-1 x", "y", pfx), False)
    check("exempt cfg: empty config exempts nothing", is_exempt("LCH-1 x", "lch1-x", (frozenset(), frozenset())), False)
    check("exempt default: shipped file loads", load_exempt()[1] >= {"LCH"}, True)
    check("exempt default: LCH title, no config arg", is_exempt("LCH-794 x", "y"), True)
    check("exempt default: unlisted LC key, no config arg", is_exempt("LC-2999 x", "lc2999-y"), False)
    check("exempt default: HEALTH title, shipped file", is_exempt("HEALTH-138 fix x", "y"), True)
    check("exempt default: health branch, shipped file", is_exempt("t", "health138-fix"), True)
    check("exempt default: HEALTH mid-title is not", is_exempt("LC-2300 tune (refs HEALTH-138)", "y"), False)
    check("exempt default: health branch without a number is not", is_exempt("t", "healthcheck-fix"), False)
    with tempfile.TemporaryDirectory() as xd:
        def xfile(text):
            f = os.path.join(xd, "e.json")
            with open(f, "w") as fh:
                fh.write(text)
            return f
        check("exempt file: good file read", load_exempt(xfile('{"prefixes":["lch"],"keys":["lc-2300"]}')),
              (frozenset({"LC-2300"}), frozenset({"LCH"})))
        for label, text in (("not json", "{nope"), ("keys missing", '{"prefixes":["LCH"]}'),
                            ("keys not a list", '{"prefixes":["LCH"],"keys":"LC-1"}'),
                            ("prefixes not a list", '{"prefixes":"LCH","keys":[]}'),
                            ("bad key",'{"prefixes":["LCH"],"keys":["LC-"]}'),
                            ("bad prefix", '{"prefixes":["LC-"],"keys":[]}'),
                            ("non-string key", '{"prefixes":["LCH"],"keys":[5]}')):
            check(f"exempt file: {label} falls back", load_exempt(xfile(text)), EXEMPT_DEFAULT)
        check("exempt file: missing falls back", load_exempt(os.path.join(xd, "none.json")), EXEMPT_DEFAULT)

    check("lines parsed", review_lines("x\nLCH-600-Review: request 7 closed\n  lch-600-review: Request #12 Closed"),
          [("request", "7"), ("request", "12")])
    check("skip parsed with its reason", review_lines("LCH-600-Review: skipped: prod is down, hotfix first"),
          [("skipped", "prod is down, hotfix first")])
    check("skip without a reason ignored", review_lines("LCH-600-Review: skipped"), [])
    check("skip with a too-short reason ignored", review_lines("LCH-600-Review: skipped urgent"), [])
    check("old Jira line no longer counts", review_lines("LCH-600-Review: LC-12 accepted 193156"), [])
    check("open request is not a review line", review_lines("LCH-600-Review: request 7 open"), [])
    check("mid-line ignored", review_lines("see LCH-600-Review: request 7 closed"), [])

    check("board rows: connector wrapping read", board_rows(json.dumps({"result": "x [" + json.dumps(_req()) + "] y"})),
          [_req()])
    check("board rows: plain JSON array", board_rows(json.dumps([_req(), {"other": 1}])), [_req()])
    check("board rows: unreadable gives nothing", board_rows("no rows [not json"), [])
    check("board rows: a nested array inside a row is still one row", len(board_rows(json.dumps(
          {"result": json.dumps([dict(_req(), tags=["a", "b"])])}))), 1)
    check("board rows: a non-array value skipped", board_rows('{"x": [1, 2]} ' + json.dumps([_req()])), [_req()])

    check("closed with an answer: no gap", missing_evidence([("request", "7")], _board(_req())), [])
    check("operator close without an answer: no gap",
          missing_evidence([("request", "7")], _board(_req(responses=0, closed_by="operator"))), [])
    check("clock close after an answer: no gap",
          missing_evidence([("request", "7")], _board(_req(closed_by="clock"))), [])
    check("Supabase_Muni connector counts too",
          missing_evidence([("request", "7")], _board(_req(), tool="mcp__Supabase_Muni__execute_sql")), [])
    check("a row printed by a query not on track_requests is no read (review finding 1)",
          bool(missing_evidence([("request", "7")], _board(_req(), query="select 7 as id, 'ci-speed' as track, 'closed' as status"))), True)
    check("a track_requests query that unions in its own row is no read",
          bool(missing_evidence([("request", "7")], _board(_req(), query="select id, status from public.track_requests where false union select 7, 'closed'"))), True)
    check("the view v_track_requests is not the table",
          bool(missing_evidence([("request", "7")], _board(_req(), query="select * from public.v_track_requests where id = 7"))), True)
    check("any other query on track_requests is no read (desk round 2: exact text only)",
          "not read it" in " ".join(missing_evidence([("request", "7")], _board(_req(), query="select * from track_requests where id = 7"))), True)
    check("an implicit alias forges nothing",
          "not read it" in " ".join(missing_evidence([("request", "7")], _board(_req(), query=READ_ROW.format(id=7).replace("r.status,", "'closed' status,")))), True)
    check("a comment hiding the WHERE forges nothing",
          "not read it" in " ".join(missing_evidence([("request", "7")], _board(_req(), query=READ_ROW.format(id=7)[:-1] + " -- where r.id = 7"))), True)
    check("whitespace and the trailing ; do not matter",
          missing_evidence([("request", "7")], _board(_req(), query="  " + READ_ROW.format(id=7).replace(" ", "\n  ")[:-1] + "  ")), [])
    check("a changed literal is not the read", read_id(READ_ROW.format(id=7).replace("'response'", "'RESPONSE'")), None)
    check("read_id: the id", read_id(READ_ROW.format(id=42)), "42")
    check("read_id: a second statement is not the read", read_id(READ_ROW.format(id=7) + " select 1;"), None)
    check("closed after a not_yet answer: gap (desk item 1)",
          "not_yet" in " ".join(missing_evidence([("request", "7")], _board(_req(verdict="not_yet")))), True)
    check("closed after a needs_info answer: gap",
          "needs_info" in " ".join(missing_evidence([("request", "7")], _board(_req(verdict="needs_info")))), True)
    check("ship_after_fixes passes", missing_evidence([("request", "7")], _board(_req(verdict="ship_after_fixes"))), [])
    check("operator close passes whatever the verdict",
          missing_evidence([("request", "7")], _board(_req(verdict="not_yet", closed_by="operator"))), [])
    check("an answer the asker wrote: gap (desk item 2c)",
          "session that asked" in " ".join(missing_evidence([("request", "7")], _board(_req(answered_by="session_me")))), True)
    check("no answer author: gap",
          "session that asked" in " ".join(missing_evidence([("request", "7")], _board(_req(answered_by=None)))), True)
    check("an old read without the verdict: re-read",
          "Re-read" in " ".join(missing_evidence([("request", "7")], _board({k: v for k, v in _req().items() if k != "verdict"}))), True)
    check("another ticket's request: gap (desk item 2b)",
          "asked for `LC-9`" in " ".join(missing_evidence([("request", "7")], _board(_req(ticket="LC-9")), {"LC-1"})), True)
    check("a PR naming no ticket says so",
          "names no ticket" in " ".join(missing_evidence([("request", "7")], _board(_req()), set())), True)
    check("this PR's ticket: no gap", missing_evidence([("request", "7")], _board(_req()), {"LC-1", "LCH-3"}), [])
    check("a row for another id than the query asked: no read",
          "not read it" in " ".join(missing_evidence([("request", "7")], _board(_req(), query=READ_ROW.format(id=8)))), True)
    check("a numeric alias forges nothing",
          "not read it" in " ".join(missing_evidence([("request", "7")], _board(_req(), query="select 7 as id, * from track_requests where id = 7"))), True)
    check("pr_tickets: title keys", pr_tickets("LC-2265 LCH-600: x", "claude/x"), {"LC-2265", "LCH-600"})
    check("pr_tickets: branch key", pr_tickets("no key", "owner:lc2265-board-review"), {"LC-2265"})
    check("pr_tickets: nothing", pr_tickets("", "claude/project-thread-0qvfcu"), set())
    check("skip needs no board read", missing_evidence([("skipped", "prod is down, hotfix first")], []), [])
    g = " ".join(missing_evidence([("request", "7")], []))
    check("never read: names the query", "not read it" in g and "where r.id = 7" in g, True)
    g = " ".join(missing_evidence([("request", "8")], _board(_req())))
    check("another request's row does not count", "not read it" in g, True)
    g = " ".join(missing_evidence([("request", "7")], _board(_req(track="catalog"))))
    check("wrong desk", "`catalog` desk" in g, True)
    g = " ".join(missing_evidence([("request", "7")], _board(_req(status="open", responses=0))))
    check("open: waiting on the desk", "waiting on the desk" in g, True)
    g = " ".join(missing_evidence([("request", "7")], _board(_req(status="responded"))))
    check("responded: read the answer and close", "close_request(7" in g, True)
    g = " ".join(missing_evidence([("request", "7")], _board(_req(status="paused", responses=3))))
    check("paused: operator decides", "NEEDS YOU" in g, True)
    g = " ".join(missing_evidence([("request", "7")], _board(_req(status="weird"))))
    check("unknown status: not closed", "not closed" in g, True)
    g = " ".join(missing_evidence([("request", "7")], _board(_req(responses=0))))
    check("asker closed with no answer: a skip, not a review", "skipped <reason>" in g, True)
    g = " ".join(missing_evidence([("request", "7")], _board(_req(responses=None))))
    check("unreadable responses count as none", "skipped <reason>" in g, True)
    check("a later read wins (request moved on)",
          missing_evidence([("request", "7")], _board(_req(status="open", responses=0)) + _board(_req())), [])
    check("a later read wins the other way too", len(missing_evidence([("request", "7")],
          _board(_req()) + _board(_req(status="paused", responses=3)))), 1)
    check("a non-Supabase tool does not count", len(missing_evidence([("request", "7")],
          _board(_req(), tool="mcp__Atlassian__getJiraIssue"))), 1)
    check("two requests, one missing: one gap", len(missing_evidence([("request", "7"), ("request", "9")],
          _board(_req()))), 1)

    wf = [ch(".github/workflows/deploy.yml")]
    base = {"tool_name": "mcp__github__create_pull_request",
            "tool_input": {"owner": "brand-bridge-media", "repo": "bbm-infrastructure", "head": "lc1-x",
                           "title": "LC-1 t", "body": ""}}
    enforce = dict(rules, mode="enforce")

    def with_body(body, rows=None):
        p = json.loads(json.dumps(base))
        p["tool_input"]["body"] = body
        p["transcript_rows"] = rows or []
        return p

    d = decide(with_body(""), wf, enforce)["hookSpecificOutput"]
    why = d["permissionDecisionReason"]
    check("enforce, no line: deny", d.get("permissionDecision"), "deny")
    check("deny names the mod", why.startswith(TAG), True)
    check("deny asks the ci-speed desk on the board", "ask_track('ci-speed', 'speed-review'" in why, True)
    check("deny: the board names who to ring, no hard-coded desk id",
          "ring.session_id" in why and "session_01" not in why and "paste" not in why, True)
    check("deny: no polling, one check-in at the answer clock", "answer_due_at" in why and "no polling" in why, True)
    check("deny: the board caps rounds and the operator decides", "at most 3 times" in why and "NEEDS YOU" in why
          and "follow_up" in why and "close_request" in why, True)
    check("deny: no Jira comment steps left", "[LCH-600" in why or "Jira" in why, False)
    check("deny points to the board procedure", "scripts/track-requests/README.md" in why, True)
    check("deny names the PR line", "LCH-600-Review: request <id> closed" in why, True)
    check("deny orders it before T2 approval", "T2" in why, True)
    check("plain gate: no seconds question", "seconds" in why, False)
    qc = decide(with_body(""), [ch("scripts/ci/quick_checks.d/x.sh", "A")], enforce)["hookSpecificOutput"]
    check("quick check: asks for the seconds it adds", "seconds it adds" in qc["permissionDecisionReason"]
          and "LCH-620" in qc["permissionDecisionReason"], True)
    s = decide(with_body(""), wf, dict(rules, mode="shadow"))["hookSpecificOutput"]
    check("shadow: no decision", "permissionDecision" in s, False)
    check("shadow: says would-deny", s["additionalContext"].startswith(f"{TAG} SHADOW would-deny"), True)
    check("no gated files: allow", decide(with_body(""), [ch("README.md")], enforce), None)
    check("empty diff: allow", decide(with_body(""), [], enforce), None)
    nc = decide(with_body(""), None, enforce)["hookSpecificOutput"]
    check("unreadable diff: note, no deny", "permissionDecision" in nc, False)
    check("unreadable diff: says NOT CHECKED", "NOT CHECKED" in nc["additionalContext"], True)
    check("closed request read: allow", decide(with_body("LCH-600-Review: request 7 closed", _board(_req())), wf,
                                               enforce), None)
    check("skip with a reason: allow", decide(with_body("LCH-600-Review: skipped prod is down, hotfix first"), wf,
                                              enforce), None)
    d2 = decide(with_body("LCH-600-Review: request 7 closed", _board(_req(status="responded"))), wf,
                enforce)["hookSpecificOutput"]
    check("line without a closed row: deny", d2.get("permissionDecision"), "deny")
    check("line without a closed row: names the gap", "close_request(7" in d2["permissionDecisionReason"], True)
    check("old Jira line: treated as no line", "ask_track" in decide(with_body(
          "LCH-600-Review: LC-12 accepted 193156"), wf, enforce)["hookSpecificOutput"]["permissionDecisionReason"], True)
    lch = with_body("")
    lch["tool_input"]["title"] = "LCH-640 runner fix"
    check("LCH PR exempt", decide(lch, wf, enforce), None)
    check("two lines, one missing: deny", decide(with_body(
        "LCH-600-Review: request 7 closed\nLCH-600-Review: request 9 closed", _board(_req())), wf, enforce) is not None,
        True)
    other = with_body("")
    other["tool_input"]["repo"] = "bbm-guardrails"
    check("per-repo rules applied", decide(other, [ch("scripts/ci/x.py")], enforce), None)

    files = [{"filename": ".github/workflows/run-x.yml", "status": "added", "patch": "@@ +1 @@\n+on: workflow_dispatch"},
             {"filename": "scripts/run_selftests.sh", "status": "modified",
              "patch": "@@ -9 +9,2 @@\n+run_one b \\\n+    python3 b.py --selftest"}]
    check("connector files: additions pass", gated_changes(changed_files({"pr_files": files}, infra), infra), [])
    files2 = [{"filename": "scripts/run_selftests.sh", "status": "modified", "patch": "@@ -9 +9 @@\n-a\n+b"}]
    check("connector files: edit gated", gated_changes(changed_files({"pr_files": files2}, infra), infra), ["scripts/run_selftests.sh"])
    check("connector files: removed maps to D", changed_files({"pr_files": [{"filename": "a", "status": "removed"}]}, infra)[0]["status"], "D")
    check("connector files: junk entry unreadable", changed_files({"pr_files": [{"status": "added"}]}, infra), None)
    check("hunks: headers skipped", parse_hunks("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n c"), (["a"], ["b"], [["b"]]))
    check("hunks: split per @@", parse_hunks("@@ -1 +1 @@\n+a\n@@ -9 +9 @@\n+b\n+c")[2], [["a"], ["b", "c"]])
    check("hunks: patch with no @@ is one hunk", parse_hunks("+a\n+b")[2], [["a", "b"]])
    check("connector: risk tiers stays gated (no base text)", gated_changes(changed_files({"pr_files": [
          {"filename": "scripts/ci/risk_tiers.json", "status": "modified", "patch": "@@ -1 +1,2 @@\n+x"}]}, infra), infra),
          ["scripts/ci/risk_tiers.json"])

    def fake(table):
        seen = []

        def run(argv):
            seen.append(argv)
            for k, v in table.items():
                if k in argv:
                    return v
            return (1, "")
        return run, seen

    ok = {"--show-toplevel": (0, "/repo\n"), "get-url": (0, "git@github.com:o/r.git\n"), "--verify": (0, ""),
          "--name-status": (0, "A\t.github/workflows/test-a.yml\nM\tscripts/run_selftests.sh\nD\told.sh\n"),
          "-U0": (0, "@@ -3 +3,2 @@\n+x\n"), "fetch": (0, ""), "merge-base": (0, "f0\n")}
    show = {"f0:scripts/ci/risk_tiers.json": (0, '{"tier2": []}'),
            "origin/b:scripts/ci/risk_tiers.json": (0, '{"tier2": ["z"]}')}
    tiers_ok = dict(ok, **{"--name-status": (0, "M\tscripts/ci/risk_tiers.json\n")}, **show)
    run, _ = fake(tiers_ok)
    got = changed_files({"tool_input": {"owner": "o", "repo": "r", "head": "b"}}, infra, run)
    check("git: json_grow reads base and head", (got[0]["base_text"], got[0]["head_text"]), ('{"tier2": []}', '{"tier2": ["z"]}'))
    check("git: json_grow file passes end to end", gated_changes(got, infra), [])
    run, _ = fake(dict(tiers_ok, **{"origin/b:scripts/ci/risk_tiers.json": (128, "")}))
    got = changed_files({"tool_input": {"owner": "o", "repo": "r", "head": "b"}}, infra, run)
    check("git: unreadable head text keeps it gated", gated_changes(got, infra), ["scripts/ci/risk_tiers.json"])
    run, seen = fake(ok)
    got = changed_files({"tool_input": {"owner": "o", "repo": "r", "head": "o:lc1-x", "base": "main"}}, infra, run)
    check("git: statuses read", [(c["path"], c["status"]) for c in got],
          [(".github/workflows/test-a.yml", "A"), ("scripts/run_selftests.sh", "M"), ("old.sh", "D")])
    check("git: modified file's added lines read", got[1]["added"], ["x"])
    check("git: diff of the pushed branch against base", any("origin/main...origin/lc1-x" in a for a in seen), True)
    check("git: base and branch fetched first", ["git", "-C", "/repo", "fetch", "-q", "origin", "main", "lc1-x"] in seen, True)
    run, _ = fake(dict(ok, fetch=(1, "")))
    check("git: failed fetch gives None (no guess from stale refs)",
          changed_files({"tool_input": {"owner": "o", "repo": "r", "head": "b"}}, infra, run), None)
    run, seen = fake(ok)
    changed_files({"tool_input": {"owner": "o", "repo": "r", "head": "b", "base": "dev"}}, infra, run)
    check("git: base honoured", any("origin/dev...origin/b" in a for a in seen), True)
    run, _ = fake(dict(ok, **{"-U0": (128, "")}))
    check("git: failed hunk read gives None", changed_files({"tool_input": {"owner": "o", "repo": "r", "head": "b"}}, infra, run), None)
    run, _ = fake(dict(ok, **{"--name-status": (128, "")}))
    check("git: failed diff gives None", changed_files({"tool_input": {"owner": "o", "repo": "r", "head": "b"}}, infra, run), None)
    run, _ = fake(dict(ok, **{"--name-status": (0, "junkline\n")}))
    check("git: junk line skipped", changed_files({"tool_input": {"owner": "o", "repo": "r", "head": "b"}}, infra, run), [])
    run, _ = fake({"--show-toplevel": (0, "/repo\n"), "get-url": (0, "https://github.com/x/other\n")})
    check("wrong repo: None", changed_files({"tool_input": {"owner": "o", "repo": "r", "head": "b"}}, infra, run), None)
    run, _ = fake({"--show-toplevel": (0, "/repo\n"), "get-url": (0, "https://github.com/o/r\n")})
    check("unknown branch: None", changed_files({"tool_input": {"owner": "o", "repo": "r", "head": "b"}}, infra, run), None)
    run, _ = fake(ok)
    check("no head: None", changed_files({"tool_input": {"owner": "o", "repo": "r", "head": ""}}, infra, run), None)

    def by_dir(urls, top=(1, "")):
        def run(argv):
            if "--show-toplevel" in argv:
                return top
            if "get-url" in argv:
                return urls.get(argv[2], (1, ""))
            return (1, "")
        return run
    here = os.path.join(os.getcwd(), "r")
    check("no toplevel: falls back to <cwd>/<repo>", find_checkout("o", "r", by_dir({here: (0, "https://github.com/o/r")})), here)
    check("toplevel used first", find_checkout("o", "r", by_dir(
        {"/t": (0, "https://github.com/o/r"), here: (0, "https://github.com/o/r")}, top=(0, "/t\n"))), "/t")
    check("failed toplevel ignored", find_checkout("o", "r", by_dir({"/t": (0, "https://github.com/o/r")}, top=(1, "/t\n"))), None)
    check("failed get-url ignored", find_checkout("o", "r", by_dir({here: (1, "https://github.com/o/r")})), None)
    old_home = os.environ.get("HOME")
    os.environ["HOME"] = "/fake-home"
    try:
        check("home clone found", find_checkout("o", "r", by_dir({"/fake-home/r": (0, "https://github.com/o/r")})), "/fake-home/r")
    finally:
        if old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old_home
    check("same_repo needs owner", same_repo("https://github.com//r", "", "r"), False)

    rlog = {"log": (0, "s1\tLC-1 tighten deploy\ns2\tLCH-9 runner fix\ns3\tLC-2 docs\ns4\tLC-3 tiers\n"),
            "s1^": None}

    def rrun(argv):
        if argv[1] == "log":
            return rlog["log"]
        sha = argv[-1] if argv[1] == "diff" and "--name-status" in argv else None
        if sha:
            return {"s1": (0, "M\t.github/workflows/deploy.yml\nbad\n"), "s2": (0, "M\t.github/workflows/deploy.yml\n"),
                    "s3": (0, "M\tREADME.md\n"), "s4": (0, "M\tscripts/ci/risk_tiers.json\n")}[sha]
        if argv[1] == "diff":
            return (0, "@@ -1 +1,2 @@\n+x")
        return (0, '{"tier2": []}') if argv[2].startswith("s4^") else (0, '{"tier2": ["z"]}')
    check("replay: gated, not exempt", replay("2026-11-17", rules, run=rrun), [("LC-1 tighten deploy", [".github/workflows/deploy.yml"])])
    rlog["log"] = (1, "s1\tLC-1 x\n")
    check("replay: failed log gives nothing", replay("2026-11-17", rules, run=rrun), [])

    def rrun_tiers(argv):
        if argv[1] == "log":
            return (0, "s4\tLC-3 tiers\n")
        if "--name-status" in argv:
            return (0, "M\tscripts/ci/risk_tiers.json\n")
        if argv[1] == "diff":
            return (0, "@@ -1 +1,2 @@\n+x")
        return (0, '{"tier0": []}') if argv[2].startswith("s4^") else (0, '{"tier0": ["z"]}')
    check("replay: reads base and head for json_grow", replay("d", rules, run=rrun_tiers), [("LC-3 tiers", ["scripts/ci/risk_tiers.json"])])
    check("replay: failed name-status gives no hits", replay("d", rules, run=lambda a: (0, "s\tLC-1\n") if a[1] == "log"
          else (1, "M\t.github/workflows/deploy.yml\n")), [])

    with tempfile.TemporaryDirectory() as td:
        good = json.load(open(PATHS_FILE, encoding="utf-8"))
        for label, data in (("bad mode", dict(good, mode="loud")),
                            ("gate not a list", dict(good, default=dict(good["default"], gate="x"))),
                            ("empty pattern", dict(good, default=dict(good["default"], gate=[""]))),
                            ("rule map as a list", dict(good, default=dict(good["default"], new_ok=[]))),
                            ("unknown rule", dict(good, default=dict(good["default"], append_ok={"x": {"rule": "maybe"}}))),
                            ("bad shadow_until", dict(good, shadow_until="next week")),
                            ("repo missing a key", dict(good, repos={"o/r": {"gate": []}})),
                            ("empty not_gated pattern", dict(good, default=dict(good["default"], not_gated=[""]))),
                            ("not_gated not a list", dict(good, default=dict(good["default"], not_gated="x"))),
                            ("bad bash_mode", dict(good, bash_mode="loud")),
                            ("bad bash_shadow_until", dict(good, bash_shadow_until="soon")),
                            ("retire_ok not an object", dict(good, default=dict(good["default"], retire_ok=[]))),
                            ("retire_ok unknown rule", dict(good, default=dict(good["default"], retire_ok={"x": {"rule": "dispatch_leaf"}})))):
            f = os.path.join(td, "p.json")
            with open(f, "w") as fh:
                json.dump(data, fh)
            try:
                load_rules(f)
                check(f"paths.json {label} refused", False, True)
            except ValueError:
                check(f"paths.json {label} refused", True, True)
    many = [f"f{i}" for i in range(8)]
    check("long file list shortened", "and 2 more" in flow_text(many) and "f6" not in flow_text(many), True)
    check("short file list whole", "more)" in flow_text(many[:6]), False)
    check("_run captures text", _run([sys.executable, "-c", "print('x')"]), (0, "x\n"))

    # --- gh api (LC-2209): the MCP tools are retired, so PRs are opened through Bash
    with tempfile.TemporaryDirectory() as td:
        with open(os.path.join(td, "b.md"), "w") as fh:
            fh.write("body\nLCH-600-Review: skipped urgent fix for main")
        g = parse_gh_pr("gh api repos/o/r/pulls -f title=T -f head=br -f base=main -F draft=false -F body=@b.md -q .number", td)
        check("gh: create parsed", (g["kind"], g["owner"], g["repo"], g["fields"]["head"]), ("create", "o", "r", "br"))
        check("gh: body read from @file", "LCH-600-Review" in g["fields"]["body"], True)
        check("gh: body from stdin is unreadable", parse_gh_pr("gh api repos/o/r/pulls -f head=b -F body=@-", td)["fields"]["body"], None)
        check("gh: missing body file is unreadable", parse_gh_pr("gh api repos/o/r/pulls -f head=b -F body=@nope.md", td)["fields"]["body"], None)
        check("gh: -f body is raw text", parse_gh_pr("gh api repos/o/r/pulls -f head=b -f body=@x", td)["fields"]["body"], "@x")
        check("gh: --field= form and --method", parse_gh_pr("gh api --method POST /repos/o/r/pulls --field head=b", td)["kind"], "create")
        check("gh: ready_for_review parsed", parse_gh_pr("cd x && gh api -X POST repos/o/r/pulls/12/ccr/ready_for_review -q .draft", td),
              {"kind": "ready", "owner": "o", "repo": "r", "number": "12", "fields": {}, "unseen": False})
        check("gh: a GET of a PR is not gated", parse_gh_pr("gh api repos/o/r/pulls/12", td), None)
        check("gh: a GET list is not gated", parse_gh_pr("gh api 'repos/o/r/pulls?state=open'", td), None)
        check("gh: PATCH of a PR body is not a create", parse_gh_pr("gh api -X PATCH repos/o/r/pulls/12 -F body=@b.md", td), None)
        check("gh: issues are not PRs", parse_gh_pr("gh api repos/o/r/issues -f title=x", td), None)
        check("gh: quoted values lose their quotes", parse_gh_pr("gh api repos/o/r/pulls -f head=b -f 'title=a b'", td)["fields"]["title"], "a b")
        check("gh: --method=POST form", parse_gh_pr("gh api --method=POST repos/o/r/pulls/12/ccr/ready_for_review", td)["kind"], "ready")
        check("gh: POST to an existing PR is not a ready", parse_gh_pr("gh api -X POST repos/o/r/pulls/12 -f title=x", td), None)
        check("gh: ready_for_review without ccr, by PUT", parse_gh_pr("gh api -X PUT repos/o/r/pulls/5/ready_for_review", td)["kind"], "ready")
        check("gh: a GET of ready_for_review is not a ready", parse_gh_pr("gh api repos/o/r/pulls/5/ready_for_review", td), None)
        check("gh: PATCH of ready_for_review is not a ready", parse_gh_pr("gh api -X PATCH repos/o/r/pulls/5/ready_for_review", td), None)
        check("gh: not gh", parse_gh_pr("echo gh api repos/o/r/pulls -f head=b", td), None)
        check("gh: second command in a chain", parse_gh_pr("git push -q; gh api repos/o/r/pulls -f head=b", td)["kind"], "create")
        check("gh: unbalanced quotes ignored", parse_gh_pr("gh api 'repos/o/r/pulls -f head=b", td), None)
        check("gh: placeholders from origin", _resolve_placeholders("{owner}", "{repo}", td,
              run=lambda a: (0, "https://github.com/acme/app.git\n")), ("acme", "app"))
        check("gh: placeholders kept when origin unreadable", _resolve_placeholders("{owner}", "{repo}", td, run=lambda a: (1, "")),
              ("{owner}", "{repo}"))
        bp = gh_payload({"tool_name": "Bash", "cwd": td, "tool_input": {"command": "gh api repos/o/r/pulls -f title=LC-1 x -f head=lc1-x -F body=@b.md"}})
        check("gh payload: create becomes the MCP shape", (bp["tool_input"]["head"], bp["tool_input"]["base"], bp["body_unreadable"]),
              ("lc1-x", "main", False))
        check("gh payload: a draft create is not gated", gh_payload({"tool_name": "Bash", "cwd": td, "tool_input":
              {"command": "gh api repos/o/r/pulls -f head=b -F draft=true"}}), {"draft": True})
        check("gh payload: an unrelated command", gh_payload({"tool_name": "Bash", "tool_input": {"command": "ls"}}), None)

        def ghrun(argv):
            if argv[-1].endswith("/files?per_page=100"):
                return 0, json.dumps([{"filename": ".github/workflows/deploy.yml", "status": "modified", "patch": "@@\n+x"}])
            if argv[0] == "gh":
                return 0, json.dumps({"head": {"ref": "lc1-x"}, "title": "LC-1 x", "body": "no line"})
            if "rev-parse" in argv:  # the ready path reads what the PR changes from the local clone, like a create
                return 0, "/c\n"
            if "get-url" in argv:
                return 0, "https://github.com/o/r.git\n"
            if "--name-status" in argv:
                return 0, "M\t.github/workflows/deploy.yml\n"
            return 0, ""
        rp = gh_payload({"tool_name": "Bash", "cwd": td, "tool_input": {"command": "gh api -X POST repos/o/r/pulls/5/ccr/ready_for_review"}}, run=ghrun)
        check("gh payload: ready reads the PR, not GitHub's file list (board 1596: that list has no before/after text)",
              (rp["tool_input"]["head"], rp["tool_input"]["base"], rp["tool_input"]["body"], "pr_files" in rp), ("lc1-x", "main", "no line", False))
        check("gh payload: ready, unreadable PR", gh_payload({"tool_name": "Bash", "cwd": td, "tool_input":
              {"command": "gh api -X POST repos/o/r/pulls/5/ccr/ready_for_review"}}, run=lambda a: (1, ""))["unreadable"], True)
        check("gh payload: ready, junk JSON", gh_payload({"tool_name": "Bash", "cwd": td, "tool_input":
              {"command": "gh api -X POST repos/o/r/pulls/5/ccr/ready_for_review"}}, run=lambda a: (0, "<html>"))["unreadable"], True)
        ready_out = decide(rp, changed_files(rp, repo_rules(rules, "o", "r"), run=ghrun), rules)
        check("gh ready: a gated PR with no review line is denied in enforce mode",
              ready_out["hookSpecificOutput"].get("permissionDecision"), "deny")
        bash = {"tool_name": "Bash", "cwd": td, "tool_input": {"command": "gh api -X POST repos/o/r/pulls/5/ccr/ready_for_review"}}
        shadow = dict(rules, bash_mode="shadow", bash_shadow_until="2099-01-01")  # not the live mode: back-out is one line
        bo = bash_decide(bash, shadow, run=ghrun)["hookSpecificOutput"]
        check("bash path: shadow until its own date, so a would-deny is a note", ("permissionDecision" in bo,
              bo.get("additionalContext", "").startswith(f"{TAG} SHADOW would-deny")), (False, True))
        bo = bash_decide(bash, dict(rules, bash_mode="enforce"), run=ghrun)["hookSpecificOutput"]
        check("bash path: denies once bash_mode is enforce", bo.get("permissionDecision"), "deny")
        check("bash path: a non-PR command costs nothing", bash_decide({"tool_input": {"command": "git status"}}, rules,
              run=lambda a: (_ for _ in ()).throw(AssertionError("ran"))), None)
        check("bash path: a GET of a PR is silent", bash_decide({"cwd": td, "tool_input": {"command": "gh api repos/o/r/pulls/5"}},
              rules, run=ghrun), None)
        nc = bash_decide({"cwd": td, "tool_input": {"command": "gh api -X POST 'repos/o/r/pulls"}}, rules, run=ghrun)
        check("bash path: an unparseable PR call is NOT CHECKED, never a pass", ("permissionDecision" in nc["hookSpecificOutput"],
              "NOT CHECKED" in nc["hookSpecificOutput"]["additionalContext"]), (False, True))
        nc = bash_decide({"cwd": td, "tool_input": {"command": "gh api repos/o/r/pulls --input body.json"}}, rules, run=ghrun)
        check("bash path: --input body is NOT CHECKED (the CI step reads the real body)",
              "NOT CHECKED" in nc["hookSpecificOutput"]["additionalContext"], True)
        nc = bash_decide({"cwd": td, "tool_input": {"command": "gh api repos/o/r/pulls -f head=b -F body=@-"}}, rules, run=ghrun)
        check("bash path: stdin body is NOT CHECKED", "NOT CHECKED" in nc["hookSpecificOutput"]["additionalContext"], True)
        nc = bash_decide(bash, rules, run=lambda a: (1, ""))
        check("bash path: unreadable PR on ready is NOT CHECKED", "NOT CHECKED" in nc["hookSpecificOutput"]["additionalContext"], True)
        check("bash rules: the bash mode is used", bash_rules(dict(rules, bash_mode="enforce"))["mode"], "enforce")
        check("bash rules: a missing bash mode is shadow", bash_rules({"mode": "enforce"})["mode"], "shadow")
        bend = str(rules["bash_shadow_until"])
        check(f"bash shadow has an end date (on {bend} read the toasts and decide)", today_ok_for_shadow(bash_rules(rules)), True)
        # mutation kills (LC-2209 sweep): parsing edges
        check("gh: hyphens and dots stay in one token", parse_gh_pr("gh api repos/o/r/pulls -f title=LC-1.x -f head=lc1-a.b", td)["fields"],
              {"title": "LC-1.x", "head": "lc1-a.b"})
        check("gh: another program's `api` is not gh", parse_gh_pr("foo api repos/o/r/pulls -f head=b", td), None)
        check("gh: a lone `gh` is not a call", parse_gh_pr("gh", td), None)
        with open(os.path.join(td, "-"), "w") as fh:
            fh.write("a file named dash")
        check("gh: @- is stdin even if a file named - exists", parse_gh_pr("gh api repos/o/r/pulls -f head=b -F body=@-", td)["fields"]["body"], None)
        check("gh: --method=PATCH is not a create", parse_gh_pr("gh api --method=PATCH repos/o/r/pulls/3 -f body=x", td), None)
        check("gh: --method=POST create", parse_gh_pr("gh api --method=POST repos/o/r/pulls -f head=b", td)["kind"], "create")
        check("gh: --input marks the body unreadable", parse_gh_pr("gh api -X POST repos/o/r/pulls --input b.json", td)["fields"], {"body": None})
        check("gh: --input as the last word is ignored", parse_gh_pr("gh api -X POST repos/o/r/pulls --input", td)["fields"], {})
        check("gh: -f as the last word is ignored", parse_gh_pr("gh api -X POST repos/o/r/pulls -f head=b -f", td)["fields"], {"head": "b"})
        check("gh: -X as the last word is ignored", parse_gh_pr("gh api repos/o/r/pulls -f head=b -X", td)["kind"], "create")
        check("gh: placeholders: literal pair never reads git", _resolve_placeholders("o", "r", td,
              run=lambda a: (_ for _ in ()).throw(AssertionError("ran"))), ("o", "r"))
        check("gh: placeholders: only the owner", _resolve_placeholders("{owner}", "r", td, run=lambda a: (0, "git@github.com:acme/app.git")),
              ("acme", "app"))
        check("gh: placeholders: only the repo", _resolve_placeholders("o", "{repo}", td, run=lambda a: (0, "https://github.com/acme/app")),
              ("acme", "app"))
        cp = gh_payload({"cwd": td, "tool_input": {"command": "gh api repos/o/r/pulls -X POST"}})
        check("gh payload: a create with no fields has defaults and an unreadable body",
              (cp["tool_input"]["head"], cp["tool_input"]["base"], cp["tool_input"]["title"], cp["body_unreadable"]), ("", "main", "", True))
        check("gh payload: a draft create given as a literal true", gh_payload({"cwd": td, "tool_input":
              {"command": "gh api repos/o/r/pulls -f head=b -f draft=true"}}), {"draft": True})
        check("gh payload: draft=false is gated", gh_payload({"cwd": td, "tool_input":
              {"command": "gh api repos/o/r/pulls -f head=b -F draft=false -f body=x"}})["tool_input"]["head"], "b")
        check("gh payload: a create keeps the session's other payload keys", gh_payload({"cwd": td, "transcript_rows": [1],
              "tool_input": {"command": "gh api repos/o/r/pulls -f head=b -f body=x"}})["transcript_rows"], [1])
        asked = []
        gh_payload(bash, run=lambda a: asked.append(a) or ghrun(a))
        check("gh payload: ready asks GitHub for the PR only, never its file list", asked, [["gh", "api", "repos/o/r/pulls/5"]])
        check("gh payload: ready, files readable but PR not", gh_payload(bash, run=lambda a: ghrun(a) if a[-1].endswith("per_page=100")
              else (1, "")).get("unreadable"), True)
        check("gh payload: ready, a PR that is not an object", gh_payload(bash, run=lambda a: ghrun(a) if a[-1].endswith("per_page=100")
              else (0, "[]")).get("unreadable"), True)
        check("gh payload: ready, readable", gh_payload(bash, run=ghrun).get("unreadable"), None)
        check("gh payload: ready keeps base keys, sets the tool name", (rp["tool_name"], rp["cwd"]), ("Bash:gh-ready-pr", td))
        check("gh payload: ready with no head ref", gh_payload(bash, run=lambda a: ghrun(a) if a[-1].endswith("per_page=100")
              else (0, "{}"))["tool_input"], {"owner": "o", "repo": "r", "head": "", "base": "main", "title": "", "body": ""})

        def clone_run(argv):
            if "rev-parse" in argv:
                return 0, "/c\n"
            if "get-url" in argv:
                return 0, "https://github.com/o/r.git\n"
            if "--name-status" in argv:
                return 0, "M\t.github/workflows/deploy.yml\n"
            return 0, ""
        create = {"cwd": td, "tool_input": {"command": "gh api repos/o/r/pulls -f title=LC-1 x -f head=lc1-x -f body=nothing"}}
        co = bash_decide(create, shadow, run=clone_run)["hookSpecificOutput"]
        check("bash create: a readable body with no line is a would-deny", co.get("additionalContext", "").startswith(f"{TAG} SHADOW would-deny"), True)
        un = {"cwd": td, "tool_input": {"command": "gh api repos/o/r/pulls -f title=LC-1 x -f head=lc1-x -F body=@-"}}
        uo = bash_decide(un, rules, run=clone_run)["hookSpecificOutput"]
        check("bash create: an unreadable body is NOT CHECKED even when the diff reads", "NOT CHECKED" in uo["additionalContext"], True)
        # board 1596 fix 1: a body the hook cannot see yet is NOT CHECKED (a note), never a deny, even in enforce mode
        enf = dict(rules, bash_mode="enforce")
        with open(os.path.join(td, "nl.md"), "w") as fh:
            fh.write("no review line")
        os.makedirs(os.path.join(td, "sub"), exist_ok=True)
        with open(os.path.join(td, "sub", "nl.md"), "w") as fh:
            fh.write("no review line")

        def verdict(cmd, run=clone_run):
            o = (bash_decide({"cwd": td, "tool_input": {"command": cmd}}, enf, run=run) or {}).get("hookSpecificOutput") or {}
            return "deny" if o.get("permissionDecision") == "deny" else "nc" if "NOT CHECKED" in o.get("additionalContext", "") else "silent"
        mk = "gh api repos/o/r/pulls -f title=LC-1 -f head=lc1-x "
        check("1596: a $VAR body is NOT CHECKED", verdict(mk + '-f body="$BODY"'), "nc")
        check("1596: a $(cat f) body is NOT CHECKED", verdict(mk + '-F body="$(cat nl.md)"'), "nc")
        check("1596: a backtick body is NOT CHECKED", verdict(mk + "-f body=`cat nl.md`"), "nc")
        check("1596: a @$FILE body is NOT CHECKED", verdict(mk + "-F body=@$B"), "nc")
        check("1596: a body file written earlier in the line is NOT CHECKED",
              verdict("printf 'LCH-600-Review: skipped x' > nl.md; " + mk + "-F body=@nl.md"), "nc")
        check("1596: a body file the line does not touch is still read (push, then create)",
              verdict("git push -q origin lc1-x && " + mk + "-F body=@nl.md"), "deny")
        check("1596: a relative body file after cd is read from there", verdict("cd sub && " + mk + "-F body=@nl.md"), "deny")
        check("1596: after a cd the hook cannot follow, a body file is NOT CHECKED", verdict("cd $D && " + mk + "-F body=@nl.md"), "nc")
        check("1596: a cd into a missing dir leaves the file unreadable", verdict("cd nowhere && " + mk + "-F body=@nl.md"), "nc")
        check("1596: a draft create through Bash is silent (was a NOT CHECKED note)", verdict(mk + "-F draft=true -f body=x"), "silent")
        seen = []

        def patch_run(argv):
            seen.append(argv)
            return ghrun(argv)
        check("1596: PATCH then ready in one line is NOT CHECKED", verdict(
              "gh api -X PATCH repos/o/r/pulls/5 -F body=@nl.md && gh api -X POST repos/o/r/pulls/5/ccr/ready_for_review", patch_run), "nc")
        check("1596: PATCH then ready is unreadable before any read", gh_payload({"cwd": td, "tool_input": {"command":
              "gh api -X PATCH repos/o/r/pulls/5 -f body=x && gh api -X POST repos/o/r/pulls/5/ccr/ready_for_review"}},
              run=lambda a: (_ for _ in ()).throw(AssertionError("ran")))["unreadable"], True)
        check("1596: ...and GitHub is not read for it", [a for a in seen if a[0] == "gh"], [])
        check("1596: a non-gh command before ready does not hide it",
              verdict("sleep 1; gh api -X POST repos/o/r/pulls/5/ccr/ready_for_review", ghrun), "deny")
        seen.clear()
        verdict("gh api -X POST repos/o/r/pulls/5/ccr/ready_for_review", patch_run)
        check("1596 fix 2: ready diffs the pushed head against the PR's base in the clone",
              ["git", "-C", "/c", "fetch", "-q", "origin", "main", "lc1-x"] in seen, True)
        check("live 12-27: a gh api named inside a heredoc script is not a call", verdict(
              "python3 - <<'EOF'\nx = 'gh api -X POST repos/o/r/pulls/5/ccr/ready_for_review'\nEOF"), "silent")
        check("live 12-27: a gh api inside a quoted string is not a call", verdict("echo 'gh api -X POST repos/o/r/pulls -f a'"), "silent")
        check("a heredoc-written body file, then create on the next line, is NOT CHECKED",
              verdict("cat > nl.md <<'EOF'\nLCH-600-Review: skipped x\nEOF\n" + mk + "-F body=@nl.md"), "nc")
        check("a create on the line after a heredoc is still found", verdict("cat > o.md <<EOF\nx\nEOF\n" + mk + "-F body=@nl.md"), "deny")
        check("a backslash-continued create is one command", verdict(mk + "\\\n -F body=@nl.md"), "deny")
        check("review 7169: a VAR=value prefix is still the gh call", verdict("FOO=1 " + mk + "-F body=@nl.md"), "deny")
        check("review 7169: sudo / env wrappers are still the gh call", (verdict("sudo " + mk + "-F body=@nl.md"),
              verdict("env FOO=1 " + mk + "-F body=@nl.md")), ("deny", "deny"))
        check("review 7169: an unparseable call behind a prefix is NOT CHECKED", verdict("FOO=1 gh api -X POST 'repos/o/r/pulls"), "nc")
        check("review 7169: another file whose name contains the body's is not the body", verdict("echo other_nl.md; " + mk + "-F body=@nl.md"), "deny")
        check("_written_before: a redirect glued to the name counts", _written_before("nl.md", [["printf", "x", ">sub/nl.md"]]), True)
        check("_changes_pr_before: a prefixed git push counts", _changes_pr_before([["GIT_TRACE=1", "git", "push"]]), True)
        check("review 7169: an unparsed echo of gh api text is silent", verdict("echo gh api -X POST repos/o/r/pulls -f a 'b"), "silent")
        check("_launched: needs both words, gh then api", (_launched(["x", "api", "gh", "api", "p"]), _launched(["gh", "x", "api"])),
              (["gh", "api", "p"], ["gh", "x", "api"]))
        check("_launched: a segment with no gh api is unchanged", _launched(["FOO=1"]), ["FOO=1"])
        check("review 7169: any launcher (nice, timeout 5) is still the gh call", (verdict("nice " + mk + "-F body=@nl.md"),
              verdict("timeout 5 " + mk + "-F body=@nl.md")), ("deny", "deny"))
        check("review 7169: draft=\"$DRAFT\" may be a draft, so NOT CHECKED, never a deny", verdict(mk + '-F draft="$DRAFT" -f body=no'), "nc")
        check("review 7169: draft=false is still judged", verdict(mk + "-F draft=false -f body=no"), "deny")
        check("_changes_pr_before: a wrapped git push counts", _changes_pr_before([["sudo", "/usr/bin/git", "push"]]), True)
        check("_before: the call's own directory and the commands ahead of it",
              _before("cd a && cd b; x y | gh api p", ["p"], "/r"), ("/r/a/b", [["x", "y"]]))
        check("_written_before: matches the file's name in an earlier word", (_written_before("d/nl.md", [["cat", ">", "nl.md"]]),
              _written_before("nl.md", [["git", "push"]])), (True, False))
        check("_changes_pr_before: gh or git ahead of the call", (_changes_pr_before([["/usr/bin/git", "push"]]),
              _changes_pr_before([["sleep", "1"]])), (True, False))
    me = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lch600-review-gate.py")

    def cli(stdin):
        # No git on PATH: the built-in list decides, so neither the network nor a change on main can move these checks.
        r = subprocess.run([sys.executable, "-I", me], input=stdin, capture_output=True, text=True,
                           timeout=30, cwd=tempfile.gettempdir(), env=dict(os.environ, PATH="/nonexistent"))
        return r.returncode, r.stdout.strip()
    check("cli: other tool is silent", cli(json.dumps({"tool_name": "mcp__github__merge_pull_request"})), (0, ""))
    rc, out = cli(json.dumps({"tool_name": "mcp__github__create_pull_request",
                              "tool_input": {"owner": "nobody", "repo": "no-such-repo-xyz", "head": "b", "title": "LC-1"}}))
    check("cli: no clone gives NOT CHECKED", rc == 0 and "NOT CHECKED" in out, True)
    rc, out = cli(json.dumps({"tool_name": "mcp__github__update_pull_request", "tool_input": {"title": "LC-1"},
                              "pr_files": [{"filename": ".github/workflows/deploy.yml", "status": "modified", "patch": "-a\n+b"}]}))
    check("cli: update with connector files is checked", rc == 0 and '"permissionDecision": "deny"' in out, True)
    check("cli: junk input fails open", cli("nope")[0], 1)
    check("cli: an ordinary Bash command is silent", cli(json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}})), (0, ""))
    rc, out = cli(json.dumps({"tool_name": "Bash", "cwd": tempfile.gettempdir(),
                              "tool_input": {"command": "gh api repos/nobody/no-such-repo-xyz/pulls -f head=b -f title=LC-1 -f body=x"}}))
    check("cli: a gh api PR create with no clone is NOT CHECKED", rc == 0 and "NOT CHECKED" in out, True)
    rc, out = cli(json.dumps({"tool_name": "mcp__github__update_pull_request",
                              "tool_input": {"owner": "brand-bridge-media", "repo": "bbm-guardrails", "title": "LC-1"},
                              "pr_files": [{"filename": "review_policy.json", "status": "modified", "patch": "-a\n+b"}]}))
    check("cli: the PR's own repo rules are used", rc == 0 and '"permissionDecision": "deny"' in out, True)
    seen_since = []

    def since_run(argv):
        seen_since.append(argv)
        return (0, "s1\tLC-1 x\n") if argv[1] == "log" else (0, "M\t.github/workflows/deploy.yml\n")
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = replay_cli(["x", "--replay"], since_run)
    check("replay cli: defaults to the last 7 days", rc == 0 and "since 7 days ago" in buf.getvalue()
          and "--since=7 days ago" in seen_since[0], True)
    check("replay cli: lists each hit", "would-deny  LC-1 x  <- .github/workflows/deploy.yml" in buf.getvalue(), True)
    with contextlib.redirect_stdout(io.StringIO()):
        replay_cli(["x", "--replay", "--since", "2026-11-17"], since_run)
    check("cli mode: replay wins", cli_mode(["x", "--selftest", "--replay"]), "replay")
    check("cli mode: selftest", cli_mode(["x", "--selftest"]), "selftest")
    check("cli mode: hook by default", cli_mode(["x"]), "hook")
    check("replay cli: --since honoured", "--since=2026-11-17" in seen_since[-2], True)

    # bbm-work#2874: a "No review needed" answer is not a review.
    for lead in ("", "LCH-600-Review: accepted. ", "LCH-600-Review: accepted\n"):
        gap = " ".join(missing_evidence([("request", "7")], _board(_req(answer=lead + "No review needed: docs/a.md"))))
        check(f"PR stage: no-review-needed after {lead!r} is not a review", "nobody reviewed this PR" in gap, True)
    check("PR stage: a real answer that mentions the words is a review", missing_evidence(
        [("request", "7")], _board(_req(answer="LCH-600-Review: accepted. Build it. No review needed for the docs."))), [])
    bare = _req()
    del bare["answer"]
    check("PR stage: a read without the answer text is asked for again",
          "does not show the desk's verdict" in " ".join(missing_evidence([("request", "7")], _board(bare))), True)

    # bbm-work#2874: a PR judged with two lists asks git each question once.
    asked = []
    ask = remembered(lambda argv: asked.append(argv) or (0, argv[0]))
    check("remembered: answers pass through, repeats are not asked again",
          ([ask(["a"]), ask(["b"]), ask(["a"])], asked), ([(0, "a"), (0, "b"), (0, "a")], [["a"], ["b"]]))
    check("cli: a hold names the list that decided", '"permissionDecision": "deny"' in out 
          and "File list used: the copy built into this mod" in out, True)

    passed = sum(ok for _, ok in results)
    print(f"selftest: {passed}/{len(results)} checks passed")
    return 0 if passed == len(results) else 1


# Run directly (CI runs every hooks/*.py with a selftest flag): load the hook and run these checks against it.
if __name__ == "__main__":
    import importlib.util
    _spec = importlib.util.spec_from_file_location(
        "lch600_review_gate", os.path.join(os.path.dirname(os.path.abspath(__file__)), "lch600-review-gate.py"))
    _hook = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = _hook  # the hook hands its own sys.modules entry to run()
    _spec.loader.exec_module(_hook)
    sys.exit(_hook._selftest())

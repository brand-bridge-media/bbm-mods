#!/usr/bin/env python3
"""Verdict gates for .github/workflows/claude-mods.yml (LC-1711).

Kept in a script, not inline YAML, so each gate can carry a --selftest that feeds it
empty / decoy / zero-pass / ambiguous input and asserts it says NO. A gate that has
never been seen red is not verified (guardrail-design).

  ci_gates.py listed <marketplace.json> <mod>    exit 0 iff plugins[].source == ./claude-mods/<mod>
                                                  and neither copy of its description is over 500 characters
  ci_gates.py summary <test-output-file> <rc>     prints pass count iff one clean summary, exit 0
  ci_gates.py --selftest
"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile


def is_listed(marketplace_text: str, mod: str) -> bool:
    try:
        plugins = json.loads(marketplace_text).get("plugins", [])
    except (ValueError, AttributeError):
        return False
    if not isinstance(plugins, list):
        return False
    want = "./claude-mods/" + mod
    return any(isinstance(p, dict) and p.get("source") == want for p in plugins)


# claude.ai's marketplace page warns the operator above this on every sync ("Plugin description must be at most
# 500 characters", seen on supabase-guard 2026-12-29); `claude plugin validate` does not check it.
MAX_DESCRIPTION = 500


def description_length(manifest_text: str, mod: str) -> int:
    """Length of the mod's description in its plugin.json or its marketplace entry; 0 when there is none."""
    data = json.loads(manifest_text)
    entry = next((p for p in data["plugins"] if p.get("source") == "./claude-mods/" + mod), {}) if "plugins" in data else data
    return len(entry.get("description", ""))


def check_listed(marketplace: str, mod: str) -> int:
    """0 iff the mod can ship cleanly: it is listed, and claude.ai will not warn about its description."""
    with open(marketplace) as fh:
        text = fh.read()
    if not is_listed(text, mod):
        return 1
    plugin = os.path.join(os.path.dirname(marketplace), "..", "claude-mods", mod, ".claude-plugin", "plugin.json")
    with open(plugin) as fh:
        lengths = {marketplace: description_length(text, mod), plugin: description_length(fh.read(), mod)}
    too_long = {path: n for path, n in lengths.items() if n > MAX_DESCRIPTION}
    for path, n in too_long.items():
        print(f"::error file={os.path.normpath(path)}::description of '{mod}' is {n} characters, claude.ai allows "
              f"{MAX_DESCRIPTION}: shorten it (this, not the listing, is why the next line fails)")
    return 1 if too_long else 0


def clean_pass_count(out: str, rc: int):
    """Passed-test count, or None unless the run is exactly one unambiguous clean summary."""
    if rc != 0:
        return None
    p = re.findall(r"(?m)^ *(\d+) pass$", out)
    f = re.findall(r"(?m)^ *(\d+) fail$", out)
    r = re.findall(r"(?m)^Ran (\d+) tests? across \d+ files?", out)
    if len(p) != 1 or len(f) != 1 or len(r) != 1:
        return None
    p, f, r = int(p[0]), int(f[0]), int(r[0])
    if p < 1 or f != 0 or p + f != r:
        return None
    return p


def selftest() -> int:
    good = " 6 pass\n 0 fail\nRan 6 tests across 2 files. [0.5s]\n"
    cases = [
        # (name, got, expected)
        ("clean summary", clean_pass_count(good, 0), 6),
        ("empty output", clean_pass_count("", 0), None),
        ("nonzero rc with clean text", clean_pass_count(good, 1), None),
        ("zero pass", clean_pass_count(" 0 pass\n 0 fail\nRan 0 tests across 0 files.\n", 0), None),
        ("a failure", clean_pass_count(" 5 pass\n 1 fail\nRan 6 tests across 1 file.\n", 0), None),
        ("decoy extra pass line", clean_pass_count("  5 pass\n" + good, 0), None),
        ("decoy fail line after real pass", clean_pass_count(good + " 1 fail\n", 0), None),
        ("ran count disagrees", clean_pass_count(" 6 pass\n 0 fail\nRan 9 tests across 2 files.\n", 0), None),
        ("no ran line", clean_pass_count(" 6 pass\n 0 fail\n", 0), None),
        ("listed by source", is_listed('{"plugins":[{"name":"a","source":"./claude-mods/a"}]}', "a"), True),
        ("only in description", is_listed('{"description":"./claude-mods/a","plugins":[]}', "a"), False),
        ("other mod listed", is_listed('{"plugins":[{"source":"./claude-mods/b"}]}', "a"), False),
        ("prefix is not a match", is_listed('{"plugins":[{"source":"./claude-mods/ab"}]}', "a"), False),
        ("garbage json", is_listed("not json", "a"), False),
        ("plugins not a list", is_listed('{"plugins":{"source":"./claude-mods/a"}}', "a"), False),
        ("empty plugins", is_listed('{"plugins":[]}', "a"), False),
        ("plugins a number", is_listed('{"plugins":5}', "a"), False),
    ]
    # The command line CI calls: the exit code is the verdict.
    with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
        market, clean, broken = (os.path.join(d, n) for n in (".claude-plugin/m.json", "clean", "broken"))
        # a: no description. b: not listed. c: exactly at the limit in both files. e: one over in the listing. f: one over in plugin.json.
        sizes = {"a": (0, 0), "c": (500, 500), "e": (501, 500), "f": (500, 501)}
        listing = {"plugins": [{"source": "./claude-mods/" + m, "description": "x" * n} for m, (n, _) in sizes.items()]}
        files = [(market, json.dumps(listing)), (clean, good), (broken, good + " 1 fail\n")]
        files += [(os.path.join(d, "claude-mods", m, ".claude-plugin", "plugin.json"), json.dumps({"description": "x" * n}))
                  for m, (_, n) in sizes.items()]
        for path, text in files:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write(text)
        cases += [("cli " + " ".join(os.path.basename(a) for a in args), main(["ci_gates.py", *args]), want) for args, want in (
            (["listed", market, "a"], 0), (["listed", market, "b"], 1), (["listed", market], 2),
            (["listed", market, "c"], 0), (["listed", market, "e"], 1), (["listed", market, "f"], 1),
            (["summary", clean, "0"], 0), (["summary", clean, "1"], 1), (["summary", broken, "0"], 1),
            (["summary", clean], 2), (["nothing", clean, "0"], 2), ([], 2))]
    bad = [c for c in cases if c[1] != c[2]]
    for name, got, want in bad:
        print(f"FAIL {name}: got {got!r}, want {want!r}")
    n = len(cases) - len(bad)
    print(f"selftest: {n}/{len(cases)} checks passed")
    return 1 if bad else 0


def main(argv) -> int:
    if argv[1:] == ["--selftest"]:
        return selftest()
    if len(argv) == 4 and argv[1] == "listed":
        return check_listed(argv[2], argv[3])
    if len(argv) == 4 and argv[1] == "summary":
        n = clean_pass_count(open(argv[2]).read(), int(argv[3]))
        if n is None:
            return 1
        print(n)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":  # not killable from inside: a selftest that never runs prints no count line, and CI needs one
    sys.exit(main(sys.argv))

#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# Original project: https://github.com/damt-xyz/unio
# SPDX-License-Identifier: AGPL-3.0-only
# See LICENSE and NOTICE for attribution and warranty terms.
# See LICENSE and NOTICE; distributed without warranty.
"""Fast regressions for the quality-gate runner itself.

Everything here runs against temporary fixture catalogues and marker
commands: no real suite, no installer run, no network, no long gate. The
tracked baseline snapshot (tests/fixtures/quality-gate-baseline.json) is an
independent record of the original 125-command gate; comparing the live
catalogue against it proves default coverage and order without mirroring
the implementation's own selection predicates.

Catalogue inventory: every tests/unio-*.py and tests/unio-*.sh suite must
stay reachable from the production catalogue — directly registered, run
transitively by a registered wrapper, or explicitly documented as a
standalone opt-in — so a newly added suite cannot silently disappear from
the gate. The inventory checks that each registered wrapper still exists and
still references its transitive suites instead of rerunning them, and it is
exercised against synthetic fixtures (an unregistered suite, a missing
nested reference) before it is trusted on the real tree.

Coverage only counts real invocations. A direct registration is the script
operand of one of the exact gate command shapes the catalogue uses ("bash
<script>", "python3 [-B] <script>", nothing else); a syntax check
("bash -n"), a "python3 -c" string or an argv element that merely names a
suite (an echo message) is text, not execution. A wrapper reference is a
line that starts with the invocation — python3 or bash with the suite as
its script operand, optionally preceded by a shell variable assignment and
command substitution, so forms like out=$(python3 -B "$HERE/x.py" 2>&1)
and plain python3 "$QUALITY_REPO/tests/x.py" count while inline comments
("true # python3 x.py"), comment lines and echo text never do. The
script operand must be exactly a $HERE/<suite>, $QUALITY_REPO/tests/<suite>
or literal tests/<suite> form, so the same basename in another directory
never counts. The inventory also reports a directly registered suite
whose file has vanished and a nested suite that is executed directly as
well (double execution).

Correction regressions (review 2026-11-16, REQUEST-CHANGES): a catalogue
override can never print the canonical full-gate success string; an outer
QUALITY_TIMINGS file survives nested gate runs (including a nested real
self-test) without truncation or NUL corruption while real failure exits
are preserved; SIGTERM/SIGHUP clean up the fixture and the owned child
without touching unrelated processes.
"""
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GATE = ["bash", str(REPO / "tools" / "quality-check.sh")]
CATALOGUE_PATH = REPO / "tools" / "quality-gate-commands.json"
BASELINE_PATH = REPO / "tests" / "fixtures" / "quality-gate-baseline.json"
SUCCESS = "quality-check: all checks passed"
EXPECTED_LANES = [
    "static", "install-smoke", "safety-core", "evidence-review", "managed-lead",
    "adapters", "observation", "bridge", "delegation", "admission-env", "save",
    "docs",
]
# Transitive coverage: a registered wrapper runs these suites inside its own
# sandbox, so they must not be registered (and rerun) as separate commands.
# The inventory verifies the wrapper still exists and still references each
# nested suite instead of rerunning it.
WRAPPER_NESTED = {
    "tests/unio-quality.sh": ("tests/unio-quality-cases.py",
                              "tests/unio-quality-coverage.py"),
    "tests/unio-probes.sh": ("tests/unio-index-lock.py",),
}
# Standalone, opt-in only: needs a Cargo toolchain to build the Rust crate, so
# it stays outside the normal gate; there is no normal Rust dependency.
STANDALONE_OPT_IN = {"tests/unio-rust-worker-supervisor.py":
                      "standalone opt-in; requires cargo"}

ok_count = 0
fail_count = 0


def check(name, condition, detail=""):
    global ok_count, fail_count
    if condition:
        ok_count += 1
        print(f"  ok    {name}")
    else:
        fail_count += 1
        print(f"  FAIL  {name}{' — ' + str(detail) if detail else ''}")


def run_gate(args, catalogue=None, timings=None, tmpdir=None):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # Sanitize inherited control variables even when this helper is invoked
    # standalone with them present: only explicitly passed values reach the
    # gate, so an ambient QUALITY_TIMINGS or catalogue override can neither
    # leak a timing path into nested runs nor change what is under test.
    env.pop("QUALITY_TIMINGS", None)
    env.pop("UNIO_QUALITY_GATE_CATALOGUE", None)
    if catalogue is not None:
        env["UNIO_QUALITY_GATE_CATALOGUE"] = str(catalogue)
    if timings is not None:
        env["QUALITY_TIMINGS"] = str(timings)
    if tmpdir is not None:
        env["TMPDIR"] = str(tmpdir)
    return subprocess.run(GATE + list(args), env=env, capture_output=True,
                          text=True, timeout=120)


def render_entry(entry):
    parts = [f"{key}={value}" for key, value in entry.get("env", {}).items()]
    parts.extend(entry["argv"])
    text = " ".join(parts)
    if entry.get("stdout_path"):
        text += " > " + entry["stdout_path"]
    return text


def coverage_diff(commands, baseline_commands):
    """Independent comparison of rendered catalogue vs baseline snapshot."""
    problems = []
    rendered = [render_entry(e) for e in commands]
    for index, (got, want) in enumerate(zip(rendered, baseline_commands)):
        if got != want:
            problems.append(f"position {index}: catalogue has {got!r}, baseline has {want!r}")
    if len(rendered) != len(baseline_commands):
        problems.append(f"count {len(rendered)} != baseline {len(baseline_commands)}")
    return problems


def marker_command(cid, marker, lanes):
    return {"id": cid, "argv": ["touch", str(marker)], "lanes": lanes}


# Direct gate command shapes the catalogue actually uses: exactly
# "bash <script>" and "python3 [-B] <script>". No other argv runs a suite
# file: "bash -n" is a syntax check, "python3 -c" runs a string, and an
# echo or touch argument is text — none of them can register a suite.
# A wrapper invocation line, anchored at the command start: an optional
# shell variable assignment and command substitution may precede the
# interpreter, python3 may carry -B, then one non-space script operand.
# Anchoring rejects inline comments ("true # python3 x.py") and quoted
# mentions inside another command's arguments; the operand forms below
# reject the same basename in a different directory.
WRAPPER_CALL = re.compile(
    r"^(?:[A-Za-z_]\w*=)?(?:\$\()?(?:bash|python3)\b(?:\s+-B)?\s+(\S+)")


def direct_suite_path(entry):
    """The script path a catalogue entry runs directly, or None.

    Exact shape recognition, not a shell parser: "bash <script>" or
    "python3 [-B] <script>" with nothing else. A syntax check, a -c
    string or an argument that merely names a suite never matches.
    """
    argv = entry["argv"]
    if len(argv) == 2 and argv[0] in ("bash", "python3"):
        return argv[1]
    if len(argv) == 3 and argv[0] == "python3" and argv[1] == "-B":
        return argv[2]
    return None


def wrapper_operands(suite):
    """The exact script-operand forms that reference a nested suite.

    The tracked wrappers invoke their nested suites as "$HERE/<name>",
    "$QUALITY_REPO/tests/<name>" or a literal "tests/<name>"; a path with
    the same basename in any other directory is a different script.
    """
    name = suite.rsplit("/", 1)[-1]
    return (f"$HERE/{name}", f"$QUALITY_REPO/tests/{name}", suite)


def wrapper_references(wrapper_text, suite):
    """True when a wrapper line invokes the suite, not merely mentions it.

    Comment lines and echo text never count. Any other line counts only
    when it starts with a recognized invocation whose script operand is
    one of the exact nested-suite forms.
    """
    operands = wrapper_operands(suite)
    for raw in wrapper_text.splitlines():
        line = raw.strip()
        if (not line or line.startswith("#")
                or line.split(None, 1)[0] == "echo"):
            continue
        match = WRAPPER_CALL.match(line)
        if match and match.group(1).strip("\"'") in operands:
            return True
    return False


def inventory_problems(tests_dir, catalogue_path, wrapper_nested, standalone_opt_in):
    """Suites in tests_dir that no gate line reaches, and stale references.

    A tests/unio-*.py or .sh suite is reachable when the catalogue runs it
    directly in one of the exact command shapes (bash <script> or
    python3 [-B] <script>; never a syntax check, a -c string or an echo
    argument), when a registered wrapper invokes it transitively on a
    line that starts with the invocation — carrying one of the exact
    nested-suite operand forms, never an inline comment, comment line,
    echo text or same-basename path in another directory — or
    when it is explicitly documented as a standalone opt-in suite. A
    directly registered suite whose file has vanished, and a nested suite
    that the catalogue also executes directly, are reported as problems.
    """
    problems = []
    suites = sorted("tests/" + p.name for p in tests_dir.glob("unio-*.py"))
    suites += sorted("tests/" + p.name for p in tests_dir.glob("unio-*.sh"))
    registered = set()
    for entry in json.loads(Path(catalogue_path).read_text(encoding="utf-8"))["commands"]:
        script = direct_suite_path(entry)
        if script and script.startswith("tests/"):
            registered.add(script)
    covered = set()
    for wrapper, nested in wrapper_nested.items():
        wrapper_path = tests_dir / wrapper.rsplit("/", 1)[-1]
        if wrapper not in registered:
            problems.append(f"wrapper {wrapper} is registered by no gate command")
        elif not wrapper_path.exists():
            problems.append(f"registered wrapper {wrapper} is missing")
        else:
            text = wrapper_path.read_text(encoding="utf-8")
            for suite in nested:
                if not (tests_dir / suite.rsplit("/", 1)[-1]).exists():
                    problems.append(f"nested suite {suite} of wrapper {wrapper} is missing")
                elif not wrapper_references(text, suite):
                    problems.append(f"wrapper {wrapper} no longer references "
                                    f"nested suite {suite}")
                else:
                    covered.add(suite)
    for suite in sorted(registered):
        if not (tests_dir / suite.rsplit("/", 1)[-1]).exists():
            problems.append(f"registered suite {suite} no longer exists")
    for suite in sorted(covered & registered):
        problems.append(f"nested suite {suite} is also executed directly")
    for suite, note in standalone_opt_in.items():
        if not (tests_dir / suite.rsplit("/", 1)[-1]).exists():
            problems.append(f"documented opt-in suite {suite} is missing ({note})")
    for suite in suites:
        if suite not in registered and suite not in covered and suite not in standalone_opt_in:
            problems.append(f"suite {suite} is reached by no gate command, wrapper "
                            f"or documented opt-in")
    return problems


def main():
    root = Path(tempfile.mkdtemp(prefix="quality gate selftest "))
    fixture_id = root.name.rsplit(" ", 1)[-1]
    try:
        catalogue = json.loads(CATALOGUE_PATH.read_text(encoding="utf-8"))
        baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
        commands = catalogue["commands"]
        runtime_additions = baseline["runtime_additions"]
        original = [e for e in commands if not e.get("added_self_test")
                    and e["id"] not in runtime_additions]
        added = [e for e in commands if e.get("added_self_test")]

        print("catalogue coverage and order")
        check("default coverage equals the baseline snapshot",
              coverage_diff(original, baseline["commands"]) == [],
              coverage_diff(original, baseline["commands"])[:3])
        check("baseline snapshot has the original 125 commands",
              len(baseline["commands"]) == 125, len(baseline["commands"]))
        check("runtime additions match their independently listed commands",
              [(e["id"], render_entry(e)) for e in commands
               if e["id"] in runtime_additions] == list(runtime_additions.items()))
        check("the two designated self-tests remain in the gate",
              [e["id"] for e in added] == ["test-unio-quality-gate",
                                          "test-unio-lead-session-attach"],
              [e["id"] for e in added])
        check("command ids are unique",
              len({e["id"] for e in commands}) == len(commands))
        check("lane names are exactly the documented twelve",
              catalogue["lanes"] == EXPECTED_LANES, catalogue["lanes"])
        known_lanes = set(catalogue["lanes"])
        check("every command belongs to at least one known lane",
              all(e["lanes"] and set(e["lanes"]) <= known_lanes for e in commands))
        per_lane = {name: 0 for name in catalogue["lanes"]}
        for entry in commands:
            for lane in entry["lanes"]:
                per_lane[lane] += 1
        check("every lane is non-empty",
              all(count > 0 for count in per_lane.values()), per_lane)

        print("catalogue inventory: a new suite cannot silently disappear")
        problems = inventory_problems(REPO / "tests", CATALOGUE_PATH,
                                      WRAPPER_NESTED, STANDALONE_OPT_IN)
        check("every tests/unio-*.py and .sh suite stays reachable from the gate",
              problems == [], problems[:3])
        synthetic = root / "inventory synthetic tests"
        synthetic.mkdir()
        (synthetic / "unio-synthetic-registered.py").write_text("pass\n")
        (synthetic / "unio-synthetic-wrapper.sh").write_text(
            "python3 -B tests/unio-synthetic-nested.py\n")
        (synthetic / "unio-synthetic-nested.py").write_text("pass\n")
        (synthetic / "unio-synthetic-unregistered.py").write_text("pass\n")
        synthetic_catalogue = root / "inventory synthetic catalogue.json"
        synthetic_catalogue.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [
                {"id": "reg", "argv": ["python3", "-B",
                                       "tests/unio-synthetic-registered.py"],
                 "lanes": ["alpha"]},
                {"id": "wrap", "argv": ["bash", "tests/unio-synthetic-wrapper.sh"],
                 "lanes": ["alpha"]},
            ],
        }))
        clean_nested = {"tests/unio-synthetic-wrapper.sh":
                        ["tests/unio-synthetic-nested.py"]}
        problems = inventory_problems(synthetic, synthetic_catalogue,
                                      clean_nested, {})
        check("a clean synthetic inventory reports only the planted gap",
              problems == ["suite tests/unio-synthetic-unregistered.py is reached "
                           "by no gate command, wrapper or documented opt-in"],
              problems)
        problems = inventory_problems(
            synthetic, synthetic_catalogue,
            {"tests/unio-synthetic-wrapper.sh": ["tests/unio-synthetic-nested.py",
                                                "tests/unio-synthetic-missing.py"]},
            {})
        check("a synthetic missing nested reference is detected",
              any("unio-synthetic-missing.py" in p for p in problems), problems)
        problems = inventory_problems(
            synthetic, synthetic_catalogue,
            {"tests/unio-synthetic-wrapper.sh": ["tests/unio-synthetic-registered.py"]},
            {})
        check("a wrapper that dropped its nested reference is detected",
              any("no longer references" in p for p in problems), problems)

        print("inventory: echo text and comment lines cannot fake coverage")
        echo_dir = root / "inventory echo tests"
        echo_dir.mkdir()
        (echo_dir / "unio-echo-unused.py").write_text("pass\n")
        (echo_dir / "unio-echo-live.py").write_text("pass\n")
        echo_catalogue = root / "inventory echo catalogue.json"
        echo_catalogue.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [
                {"id": "mention", "argv": ["echo", "tests/unio-echo-unused.py"],
                 "lanes": ["alpha"]},
                {"id": "run", "argv": ["python3", "-B", "tests/unio-echo-live.py"],
                 "lanes": ["alpha"]},
            ],
        }))
        problems = inventory_problems(echo_dir, echo_catalogue, {}, {})
        check("an echo argument does not register a suite",
              problems == ["suite tests/unio-echo-unused.py is reached by no gate "
                           "command, wrapper or documented opt-in"], problems)
        comment_dir = root / "inventory comment tests"
        comment_dir.mkdir()
        (comment_dir / "unio-comment-wrapper.sh").write_text(
            '# python3 "$HERE/unio-comment-inner.py"\n'
            'echo "python3 unio-comment-inner.py"\n')
        (comment_dir / "unio-comment-inner.py").write_text("pass\n")
        comment_catalogue = root / "inventory comment catalogue.json"
        comment_catalogue.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [{"id": "wrap",
                          "argv": ["bash", "tests/unio-comment-wrapper.sh"],
                          "lanes": ["alpha"]}],
        }))
        problems = inventory_problems(
            comment_dir, comment_catalogue,
            {"tests/unio-comment-wrapper.sh": ["tests/unio-comment-inner.py"]}, {})
        check("a comment-only or echo-only wrapper mention is not a reference",
              any("no longer references" in p for p in problems), problems)

        print("inventory: real wrapper invocation forms are recognized")
        forms_dir = root / "inventory forms tests"
        forms_dir.mkdir()
        (forms_dir / "unio-forms-wrapper.sh").write_text(
            '# python3 "$HERE/unio-forms-echoed.py"\n'
            'echo "python3 unio-forms-echoed.py"\n'
            'out=$(python3 -B "$HERE/unio-forms-substituted.py" 2>&1) || rc=$?\n'
            'python3 "$QUALITY_REPO/tests/unio-forms-plain.py"\n')
        for name in ("unio-forms-substituted.py", "unio-forms-plain.py",
                     "unio-forms-echoed.py"):
            (forms_dir / name).write_text("pass\n")
        forms_catalogue = root / "inventory forms catalogue.json"
        forms_catalogue.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [{"id": "wrap",
                          "argv": ["bash", "tests/unio-forms-wrapper.sh"],
                          "lanes": ["alpha"]}],
        }))
        problems = inventory_problems(
            forms_dir, forms_catalogue,
            {"tests/unio-forms-wrapper.sh": ["tests/unio-forms-substituted.py",
                                            "tests/unio-forms-plain.py"]}, {})
        check("command-substitution and variable-prefixed invocations count",
              problems == ["suite tests/unio-forms-echoed.py is reached by no gate "
                           "command, wrapper or documented opt-in"], problems)

        print("inventory: syntax checks, inline comments and wrong directories")
        shape_dir = root / "inventory shape tests"
        shape_dir.mkdir()
        (shape_dir / "unio-shape-syntax.sh").write_text("pass\n")
        (shape_dir / "unio-shape-code.py").write_text("pass\n")
        (shape_dir / "unio-shape-wrapper.sh").write_text(
            'true # python3 -B tests/unio-shape-code.py\n'
            'python3 "$QUALITY_REPO/tools/unio-shape-code.py"\n')
        shape_catalogue = root / "inventory shape catalogue.json"
        shape_catalogue.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [
                {"id": "syntax", "argv": ["bash", "-n", "tests/unio-shape-syntax.sh"],
                 "lanes": ["alpha"]},
                {"id": "code", "argv": ["python3", "-c",
                                        "print('tests/unio-shape-code.py')"],
                 "lanes": ["alpha"]},
                {"id": "wrap", "argv": ["bash", "tests/unio-shape-wrapper.sh"],
                 "lanes": ["alpha"]},
            ],
        }))
        problems = inventory_problems(
            shape_dir, shape_catalogue,
            {"tests/unio-shape-wrapper.sh": ["tests/unio-shape-code.py"]}, {})
        check("bash -n and python3 -c are not execution",
              problems == [
                  "wrapper tests/unio-shape-wrapper.sh no longer references "
                  "nested suite tests/unio-shape-code.py",
                  "suite tests/unio-shape-code.py is reached by no gate command, "
                  "wrapper or documented opt-in",
                  "suite tests/unio-shape-syntax.sh is reached by no gate command, "
                  "wrapper or documented opt-in",
              ], problems)
        check("an inline comment is not a wrapper reference",
              not wrapper_references("true # python3 -B tests/unio-shape-code.py",
                                     "tests/unio-shape-code.py"))
        check("a same-basename path in another directory is not a reference",
              not wrapper_references('python3 "$QUALITY_REPO/tools/unio-shape-code.py"',
                                     "tests/unio-shape-code.py"))
        check("the exact wrapper forms remain references",
              wrapper_references('python3 "$QUALITY_REPO/tests/unio-shape-code.py"',
                                 "tests/unio-shape-code.py")
              and wrapper_references(
                  'out=$(python3 -B "$HERE/unio-shape-code.py" 2>&1) || rc=$?',
                  "tests/unio-shape-code.py")
              and wrapper_references("python3 -B tests/unio-shape-code.py",
                                     "tests/unio-shape-code.py"))

        print("inventory: stale and doubly executed registrations are detected")
        stale_dir = root / "inventory stale tests"
        stale_dir.mkdir()
        (stale_dir / "unio-stale-live.py").write_text("pass\n")
        stale_catalogue = root / "inventory stale catalogue.json"
        stale_catalogue.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [
                {"id": "gone", "argv": ["python3", "-B", "tests/unio-stale-gone.py"],
                 "lanes": ["alpha"]},
                {"id": "live", "argv": ["python3", "-B", "tests/unio-stale-live.py"],
                 "lanes": ["alpha"]},
            ],
        }))
        problems = inventory_problems(stale_dir, stale_catalogue, {}, {})
        check("a registered suite whose file has vanished is reported",
              problems == ["registered suite tests/unio-stale-gone.py "
                           "no longer exists"], problems)
        dup_dir = root / "inventory duplicate tests"
        dup_dir.mkdir()
        (dup_dir / "unio-dup-wrapper.sh").write_text(
            'python3 -B "$HERE/unio-dup-inner.py"\n')
        (dup_dir / "unio-dup-inner.py").write_text("pass\n")
        dup_catalogue = root / "inventory duplicate catalogue.json"
        dup_catalogue.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [
                {"id": "wrap", "argv": ["bash", "tests/unio-dup-wrapper.sh"],
                 "lanes": ["alpha"]},
                {"id": "again", "argv": ["python3", "-B", "tests/unio-dup-inner.py"],
                 "lanes": ["alpha"]},
            ],
        }))
        problems = inventory_problems(
            dup_dir, dup_catalogue,
            {"tests/unio-dup-wrapper.sh": ["tests/unio-dup-inner.py"]}, {})
        check("a nested suite also executed directly is reported",
              problems == ["nested suite tests/unio-dup-inner.py "
                           "is also executed directly"], problems)

        print("planted drift is caught by the baseline comparison")
        check("an omitted command is detected",
              coverage_diff(original[:-1], baseline["commands"]) != [])
        check("an altered command is detected", coverage_diff(
            [{**original[0], "argv": original[0]["argv"] + ["--oops"]}] + original[1:],
            baseline["commands"]) != [])
        swapped = [original[1], original[0]] + original[2:]
        check("a reordered catalogue is detected",
              coverage_diff(swapped, baseline["commands"]) != [])

        print("dry listing against the real catalogue")
        tmp = root / "list tmp"
        tmp.mkdir()
        result = run_gate(["--list"], tmpdir=tmp)
        listed_ids = [line.split("\t", 1)[0] for line in result.stdout.splitlines()
                      if "\t" in line]
        check("full dry listing exits 0",
              result.returncode == 0, result.stderr)
        check("full dry listing shows every command in canonical order",
              listed_ids == [e["id"] for e in commands], len(listed_ids))
        check("dry listing claims no pass",
              "PASS" not in result.stdout.upper() and SUCCESS not in result.stdout)
        check("dry listing creates no fixture directory",
              not any(tmp.iterdir()), list(tmp.iterdir()))
        result = run_gate(["--list", "--lane", "static"], tmpdir=tmp)
        static_ids = [e["id"] for e in commands if "static" in e["lanes"]]
        listed_ids = [line.split("\t", 1)[0] for line in result.stdout.splitlines()
                      if "\t" in line]
        check("lane dry listing shows the lane in canonical order",
              result.returncode == 0 and listed_ids == static_ids, result.stderr)
        result = run_gate(["--list", "--lane", "static", "--lane", "docs"], tmpdir=tmp)
        listed_ids = [line.split("\t", 1)[0] for line in result.stdout.splitlines()
                      if "\t" in line]
        overlap = [e["id"] for e in commands
                   if {"static", "docs"}.intersection(e["lanes"])]
        check("overlapping lanes deduplicate in a dry listing",
              result.returncode == 0 and listed_ids == overlap
              and len(listed_ids) == len(set(listed_ids)), listed_ids)

        print("fixture catalogue behaviour")
        markers = root / "markers dir"
        markers.mkdir()
        m1 = markers / "one marker.txt"
        m2 = markers / "two marker.txt"
        m3 = markers / "three marker.txt"
        order_log = markers / "order log.txt"
        fixture = root / "fixture catalogue.json"
        def fixture_command(cid, marker, lanes):
            return {"id": cid, "lanes": lanes, "argv": [
                "bash", "-c",
                f"touch {shlex.quote(str(marker))}; "
                f"printf '%s\\n' {shlex.quote(cid)} >> {shlex.quote(str(order_log))}"]}
        fixture.write_text(json.dumps({
            "format": 1, "lanes": ["alpha", "beta"],
            "commands": [
                fixture_command("c1", m1, ["alpha"]),
                fixture_command("c2", m2, ["beta"]),
                fixture_command("c3", m3, ["alpha", "beta"]),
            ],
        }))
        tmp = root / "fixture tmp"
        tmp.mkdir()

        result = run_gate(["--list"], catalogue=fixture, tmpdir=tmp)
        check("dry listing of a fixture catalogue runs no commands",
              result.returncode == 0 and not m1.exists() and not m2.exists()
              and not m3.exists() and not any(tmp.iterdir()), result.stdout)

        print("invalid input is rejected before any check or fixture")
        for name, args in [
            ("unknown lane", ["--lane", "nope"]),
            ("unknown flag", ["--bogus"]),
            ("missing --lane value", ["--lane"]),
            ("duplicate lane", ["--lane", "alpha", "--lane", "alpha"]),
        ]:
            result = run_gate(args, catalogue=fixture, tmpdir=tmp)
            check(f"{name} exits 2 and runs nothing",
                  result.returncode == 2 and not m1.exists() and not m2.exists()
                  and not m3.exists() and not any(tmp.iterdir()),
                  (result.returncode, result.stderr))

        print("execution semantics")
        result = run_gate([], catalogue=fixture, tmpdir=tmp)
        check("a full fixture run passes, labelled FIXTURE, never the canonical string",
              result.returncode == 0 and "FIXTURE" in result.stdout
              and "noncanonical" in result.stdout and SUCCESS not in result.stdout,
              (result.returncode, result.stdout, result.stderr))
        check("full run output never says PARTIAL",
              "PARTIAL" not in result.stdout)
        check("commands with spaces in their paths ran",
              m1.exists() and m2.exists() and m3.exists())

        print("a catalogue override can never certify the production gate")
        single = root / "single true catalogue.json"
        single.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [{"id": "only", "argv": ["true"], "lanes": ["alpha"]}],
        }))
        result = run_gate([], catalogue=single, tmpdir=tmp)
        check("a one-command override run never prints the canonical success string",
              result.returncode == 0 and SUCCESS not in result.stdout,
              (result.returncode, result.stdout))
        check("an override run labels itself FIXTURE/noncanonical",
              "FIXTURE" in result.stdout and "noncanonical" in result.stdout,
              result.stdout)
        result = run_gate(["--list"], catalogue=single, tmpdir=tmp)
        check("an override dry listing is labelled FIXTURE and claims no pass",
              result.returncode == 0 and "FIXTURE" in result.stdout
              and "PASS" not in result.stdout.upper()
              and SUCCESS not in result.stdout,
              (result.returncode, result.stdout))

        failing = root / "failing catalogue.json"
        never = markers / "never marker.txt"
        failing.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [
                {"id": "ok", "argv": ["touch", str(markers / "ok marker.txt")],
                 "lanes": ["alpha"]},
                {"id": "boom", "argv": ["bash", "-c", "exit 7"], "lanes": ["alpha"]},
                {"id": "never", "argv": ["touch", str(never)], "lanes": ["alpha"]},
            ],
        }))
        result = run_gate([], catalogue=failing, tmpdir=tmp)
        check("a failing command's exit code is preserved",
              result.returncode == 7, result.returncode)
        check("the run stops at the first failure",
              not never.exists())
        check("a failed run cleans up its fixture directory",
              not any(tmp.iterdir()), list(tmp.iterdir()))

        print("lane selection, union and labels")
        for path in (m1, m2, m3):
            if path.exists():
                path.unlink()
        order_log.unlink()
        result = run_gate(["--lane", "alpha", "--lane", "beta"],
                          catalogue=fixture, tmpdir=tmp)
        ran = order_log.read_text().splitlines() if order_log.exists() else []
        check("overlapping lanes run each command exactly once, in canonical order",
              result.returncode == 0 and m1.exists() and m2.exists() and m3.exists()
              and ran == ["c1", "c2", "c3"],
              (result.returncode, ran, result.stderr))
        result = run_gate(["--lane", "alpha"], catalogue=fixture, tmpdir=tmp)
        check("a lane run reports PARTIAL coverage and never a full pass",
              result.returncode == 0 and "PARTIAL coverage" in result.stdout
              and SUCCESS not in result.stdout, result.stdout)
        check("the PARTIAL summary names the lanes and the gap",
              "lanes: alpha" in result.stdout and "2 of 3" in result.stdout
              and "1 not run" in result.stdout, result.stdout)

        print("fixture directory lifecycle")
        no_fixture = root / "no fixture catalogue.json"
        no_fixture.write_text(json.dumps({
            "format": 1, "lanes": ["gamma"],
            "commands": [{"id": "g1", "argv": ["bash", "-c", "exit 0"],
                          "lanes": ["gamma"]}],
        }))
        tmp2 = root / "nofix tmp"
        tmp2.mkdir()
        result = run_gate(["--lane", "gamma"], catalogue=no_fixture, tmpdir=tmp2)
        check("no fixture directory is created when no command needs one",
              result.returncode == 0 and not any(tmp2.iterdir()),
              list(tmp2.iterdir()))
        seen = markers / "seen fixture.txt"
        needs_fixture = root / "needs fixture catalogue.json"
        needs_fixture.write_text(json.dumps({
            "format": 1, "lanes": ["delta"],
            "commands": [{"id": "d1", "lanes": ["delta"], "needs_fixture": True,
                          "argv": ["bash", "-c",
                                   f"ls -d -- \"$TMPDIR\"/quality-check-* > {shlex.quote(str(seen))}"]}],
        }))
        result = run_gate(["--lane", "delta"], catalogue=needs_fixture, tmpdir=tmp2)
        check("the fixture directory exists while a needing command runs",
              result.returncode == 0 and seen.exists()
              and "quality-check-" in seen.read_text(), result.stderr)
        check("the fixture directory is removed after the run",
              not any(tmp2.iterdir()), list(tmp2.iterdir()))
        crash = root / "crash fixture catalogue.json"
        crash.write_text(json.dumps({
            "format": 1, "lanes": ["delta"],
            "commands": [{"id": "d2", "lanes": ["delta"], "needs_fixture": True,
                          "argv": ["bash", "-c", "exit 3"]}],
        }))
        result = run_gate(["--lane", "delta"], catalogue=crash, tmpdir=tmp2)
        check("a failing fixture run still cleans up",
              result.returncode == 3 and not any(tmp2.iterdir()),
              (result.returncode, list(tmp2.iterdir())))

        print("environment bounds reach every child command")
        bounds = root / "bounds catalogue.json"
        bounds.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [{"id": "b1", "lanes": ["alpha"], "argv": [
                "bash", "-c",
                'test "$UNIO_AUTO_VERIFY" = 0 && test "$UNIO_AUTO_OFF" = 0 && '
                'test "$UNIO_AUTO_SYNC" = 0 && test "$UNIO_CLI_UPDATES_OFFLINE" = 1 && '
                'test "$PYTHONDONTWRITEBYTECODE" = 1']}],
        }))
        result = run_gate([], catalogue=bounds, tmpdir=tmp)
        check("offline and bytecode bounds are exported to children",
              result.returncode == 0, (result.returncode, result.stderr))

        print("the parent task's status destinations never reach child fixtures")
        parent_status = root / "parent status destinations"
        parent_status.mkdir()
        occupied_report = parent_status / "GATE-SYNTHETIC parent report.md"
        occupied_report.write_text("small pre-existing artifact\n")
        synthetic_destinations = {
            "UNIO_TASK_REPORT": str(occupied_report),
            "UNIO_DELIVERY_DIR": str(parent_status / "delivery dir"),
            "UNIO_DELIVERY_BINDING": str(parent_status / "delivery binding.json"),
            "UNIO_ADAPTER_OUTCOME": str(parent_status / "adapter outcome"),
        }
        isolation = root / "status isolation catalogue.json"
        isolation.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [{"id": "s1", "lanes": ["alpha"], "argv": [
                "bash", "-c",
                "test -z \"${UNIO_TASK_REPORT-}\" && "
                "test -z \"${UNIO_DELIVERY_DIR-}\" && "
                "test -z \"${UNIO_DELIVERY_BINDING-}\" && "
                "test -z \"${UNIO_ADAPTER_OUTCOME-}\""]}],
        }))
        # Synthetic parent destinations only — never a real task channel.
        saved_destinations = {k: os.environ.get(k) for k in synthetic_destinations}
        os.environ.update(synthetic_destinations)
        try:
            result = run_gate([], catalogue=isolation, tmpdir=tmp)
        finally:
            for key, value in saved_destinations.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        check("child fixtures never inherit the parent task's status destinations",
              result.returncode == 0, (result.returncode, result.stderr))
        check("no child fixture wrote to the parent task's status destinations",
              [p.name for p in parent_status.iterdir()] == [occupied_report.name]
              and occupied_report.read_text() == "small pre-existing artifact\n",
              [p.name for p in parent_status.iterdir()])

        missing_tool = root / "missing tool catalogue.json"
        missing_tool.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [{"id": "x1", "argv": ["no-such-unio-tool-xyz"],
                          "lanes": ["alpha"]}],
        }))
        result = run_gate([], catalogue=missing_tool, tmpdir=tmp)
        check("a missing command exits 127 without a traceback",
              result.returncode == 127 and "Traceback" not in result.stderr,
              (result.returncode, result.stderr))

        print("timing records")
        timings_path = root / "timing dir" / "timings.tsv"
        timings_path.parent.mkdir()
        result = run_gate([], catalogue=failing, timings=timings_path, tmpdir=tmp)
        check("a failing run still exits with the command's code",
              result.returncode == 7, result.returncode)
        rows = timings_path.read_text().splitlines()
        check("the timing file has a header and one row per executed command",
              len(rows) == 3 and rows[0].split("\t") ==
              ["id", "command", "start_utc", "end_utc", "elapsed_seconds",
               "exit_code"], rows[:1])
        fields = [row.split("\t") for row in rows[1:]]
        check("timing rows record ids and actual exit codes",
              [f[0] for f in fields] == ["ok", "boom"]
              and [f[5] for f in fields] == ["0", "7"], fields)
        parsed = True
        for f in fields:
            try:
                datetime.fromisoformat(f[2])
                datetime.fromisoformat(f[3])
                parsed = parsed and float(f[4]) >= 0
            except ValueError:
                parsed = False
        check("timestamps parse as ISO 8601 and elapsed is non-negative",
              parsed, fields)
        check("the timing command column carries the rendered command",
              "touch" in fields[0][1] and "exit 7" in fields[1][1], fields)

        print("timing failure handling")
        unusable = root / "unusable timings"
        unusable.mkdir()
        passing = root / "passing catalogue.json"
        passing.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [{"id": "p1", "argv": ["bash", "-c", "exit 0"],
                          "lanes": ["alpha"]}],
        }))
        result = run_gate([], catalogue=passing, timings=unusable, tmpdir=tmp)
        check("an unusable timing output cannot produce a false full pass",
              result.returncode not in (0,) and SUCCESS not in result.stdout
              and "timing" in result.stderr.lower(),
              (result.returncode, result.stdout, result.stderr))
        result = run_gate([], catalogue=failing, timings=unusable, tmpdir=tmp)
        check("a timing failure never masks the command's failure code",
              result.returncode == 7 and "timing" in result.stderr.lower(),
              (result.returncode, result.stderr))

        print("nested timing isolation (outer rows survive nested gate runs)")
        nested_tmp = root / "nested tmp"
        nested_tmp.mkdir()
        inner = root / "inner catalogue.json"
        inner.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [{"id": "inner-true", "argv": ["true"], "lanes": ["alpha"]}],
        }))
        inner_timings = nested_tmp / "inner timings.tsv"
        outer_timings = nested_tmp / "outer timings.tsv"
        nested_gate = root / "nested gate catalogue.json"
        nested_gate.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [
                {"id": "pre", "argv": ["touch", str(nested_tmp / "pre marker.txt")],
                 "lanes": ["alpha"]},
                {"id": "nested-gate", "lanes": ["alpha"], "argv": [
                    "bash", str(REPO / "tools" / "quality-check.sh")],
                 "env": {"UNIO_QUALITY_GATE_CATALOGUE": str(inner)}},
                {"id": "nested-gate-timed", "lanes": ["alpha"], "argv": [
                    "bash", str(REPO / "tools" / "quality-check.sh")],
                 "env": {"UNIO_QUALITY_GATE_CATALOGUE": str(inner),
                         "QUALITY_TIMINGS": str(inner_timings)}},
                {"id": "boom", "argv": ["bash", "-c", "exit 7"], "lanes": ["alpha"]},
            ],
        }))
        result = run_gate([], catalogue=nested_gate, timings=outer_timings,
                          tmpdir=nested_tmp)
        raw = outer_timings.read_bytes()
        rows = outer_timings.read_text().splitlines()
        fields = [row.split("\t") for row in rows[1:]]
        check("an outer timing file survives nested gate runs with a real failure exit",
              result.returncode == 7 and b"\x00" not in raw and len(rows) == 5
              and [f[0] for f in fields] == ["pre", "nested-gate",
                                            "nested-gate-timed", "boom"]
              and [f[5] for f in fields] == ["0", "0", "0", "7"],
              (result.returncode, rows))
        check("the outer row before the nested runs keeps its rendered command",
              "touch" in fields[0][1] and "pre marker" in fields[0][1], fields[0])
        check("a nested gate child without explicit timings never touches the outer file",
              result.returncode == 7 and len(rows) == 5 and b"\x00" not in raw,
              (result.returncode, rows))
        check("a fixture can still set its own nested QUALITY_TIMINGS explicitly",
              inner_timings.exists()
              and inner_timings.read_text().splitlines()[1].split("\t")[0] == "inner-true",
              inner_timings.read_text() if inner_timings.exists() else "absent")

        if os.environ.get("UNIO_QUALITY_GATE_SELFTEST_GUARD"):
            print("  note  nested real self-test skipped (already nested; guard set)")
        else:
            selftest_catalogue = root / "nested selftest catalogue.json"
            selftest_catalogue.write_text(json.dumps({
                "format": 1, "lanes": ["alpha"],
                "commands": [
                    {"id": "pre", "argv": [
                        "touch", str(nested_tmp / "selftest pre marker.txt")],
                     "lanes": ["alpha"]},
                    {"id": "nested-selftest", "argv": [
                        "python3", "-B", str(REPO / "tests" / "unio-quality-gate.py")],
                     "env": {"UNIO_QUALITY_GATE_SELFTEST_GUARD": "1"},
                     "lanes": ["alpha"]},
                ],
            }))
            outer_selftest_timings = nested_tmp / "outer selftest timings.tsv"
            result = run_gate([], catalogue=selftest_catalogue,
                              timings=outer_selftest_timings, tmpdir=nested_tmp)
            raw = outer_selftest_timings.read_bytes()
            rows = outer_selftest_timings.read_text().splitlines()
            fields = [row.split("\t") for row in rows[1:]]
            check("an outer timing file survives a nested real self-test run",
                  result.returncode == 0 and b"\x00" not in raw and len(rows) == 3
                  and [f[0] for f in fields] == ["pre", "nested-selftest"]
                  and [f[5] for f in fields] == ["0", "0"],
                  (result.returncode, rows))
            check("the outer row before the nested self-test keeps its content",
                  "touch" in fields[0][1] and "selftest pre marker" in fields[0][1],
                  fields[0])
            check("the nested self-test leaves no scratch behind",
                  sorted(p.name for p in nested_tmp.iterdir()) == [
                      "inner timings.tsv", "outer selftest timings.tsv",
                      "outer timings.tsv", "pre marker.txt",
                      "selftest pre marker.txt"],
                  sorted(p.name for p in nested_tmp.iterdir()))

        print("inherited control variables are sanitized by the helper")
        os.environ["QUALITY_TIMINGS"] = str(nested_tmp / "leaked timings.tsv")
        try:
            result = run_gate([], catalogue=passing, tmpdir=tmp)
        finally:
            del os.environ["QUALITY_TIMINGS"]
        check("an inherited QUALITY_TIMINGS never reaches the gate uninvited",
              result.returncode == 0
              and not (nested_tmp / "leaked timings.tsv").exists(),
              (result.returncode, result.stdout))
        os.environ["UNIO_QUALITY_GATE_CATALOGUE"] = str(single)
        try:
            result = run_gate(["--list"])
        finally:
            del os.environ["UNIO_QUALITY_GATE_CATALOGUE"]
        check("an inherited catalogue override never reaches the gate uninvited",
              result.returncode == 0 and "only\ttrue" not in result.stdout
              and "bash-n-unio-install" in result.stdout,
              (result.returncode, result.stdout[:80]))

        print("termination signals clean up the fixture and the owned child")

        def probe_pid(marker):
            argument = marker.encode()
            try:
                names = os.listdir("/proc")
            except OSError:
                return None
            for name in names:
                if not name.isdigit():
                    continue
                try:
                    cmdline = Path("/proc", name, "cmdline").read_bytes()
                except OSError:
                    continue
                # A shell's command text can mention the marker before exec.
                if argument in cmdline.split(b"\0"):
                    return int(name)
            return None

        def termination_case(name, send):
            case_tmp = root / f"term {name} tmp"
            case_tmp.mkdir()
            owned_marker = f"unio-gate-owned-{name.lower()}-{fixture_id}"
            sentinel_marker = f"unio-gate-sentinel-{name.lower()}-{fixture_id}"
            sentinel = subprocess.Popen(
                ["bash", "-c", f"exec -a {sentinel_marker} sleep 300"])
            catalogue = root / f"term {name} catalogue.json"
            catalogue.write_text(json.dumps({
                "format": 1, "lanes": ["alpha"],
                "commands": [
                    {"id": "t0", "argv": ["touch", str(case_tmp / "started marker.txt")],
                     "lanes": ["alpha"]},
                    {"id": "t1", "lanes": ["alpha"], "needs_fixture": True,
                     "argv": ["bash", "-c", f"exec -a {owned_marker} sleep 300"]},
                ],
            }))
            env = dict(os.environ)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["TMPDIR"] = str(case_tmp)
            env.pop("QUALITY_TIMINGS", None)
            env["UNIO_QUALITY_GATE_CATALOGUE"] = str(catalogue)
            proc = subprocess.Popen(GATE, env=env, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 30
                while not (case_tmp / "started marker.txt").exists():
                    if time.monotonic() > deadline or proc.poll() is not None:
                        break
                    time.sleep(0.05)
                while probe_pid(owned_marker) is None:
                    if time.monotonic() > deadline or proc.poll() is not None:
                        break
                    time.sleep(0.05)
                observed = probe_pid(owned_marker) is not None
                send(proc)
                code = proc.wait(timeout=60)
                owned_alive = probe_pid(owned_marker) is not None
                sentinel_alive = (sentinel.poll() is None
                                  and probe_pid(sentinel_marker) is not None)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                if sentinel.poll() is None:
                    sentinel.terminate()
                    sentinel.wait()
            leftovers = [p.name for p in case_tmp.iterdir()
                         if p.name.startswith("quality-check-")]
            check(f"{name} probe observed the owned child before signalling", observed)
            return code, leftovers, owned_alive, sentinel_alive

        code, leftovers, owned_alive, sentinel_alive = termination_case(
            "SIGTERM", subprocess.Popen.terminate)
        check("SIGTERM exits 128+15 with the fixture directory removed",
              code == 143 and not leftovers, (code, leftovers))
        check("SIGTERM leaves no owned child behind", not owned_alive)
        check("an unrelated process survives SIGTERM handling", sentinel_alive)

        code, leftovers, owned_alive, sentinel_alive = termination_case(
            "SIGHUP", lambda p: p.send_signal(signal.SIGHUP))
        check("SIGHUP exits 128+1 with the fixture directory removed",
              code == 129 and not leftovers, (code, leftovers))
        check("SIGHUP leaves no owned child behind", not owned_alive)
        check("an unrelated process survives SIGHUP handling", sentinel_alive)

        print("an inherited ignored SIGHUP (nohup) keeps the gate running")

        def ignored_hup_case(label, exit_code):
            case_tmp = root / f"nohup {label} tmp"
            case_tmp.mkdir()
            go = case_tmp / "go"
            ran = case_tmp / "ran marker.txt"
            marker = f"unio-gate-nohup-{label}-{fixture_id}"
            script = (f'while [ ! -e "$1" ]; do sleep 0.05; done; '
                      f'touch "$2"; exit {exit_code}')
            catalogue = root / f"nohup {label} catalogue.json"
            catalogue.write_text(json.dumps({
                "format": 1, "lanes": ["alpha"],
                "commands": [{"id": "h1", "lanes": ["alpha"], "needs_fixture": True,
                              "argv": ["bash", "-c", script, marker, str(go), str(ran)]}],
            }))
            env = dict(os.environ)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["TMPDIR"] = str(case_tmp)
            env.pop("QUALITY_TIMINGS", None)
            env["UNIO_QUALITY_GATE_CATALOGUE"] = str(catalogue)
            proc = subprocess.Popen(
                GATE, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
            try:
                deadline = time.monotonic() + 30
                while probe_pid(marker) is None:
                    if time.monotonic() > deadline or proc.poll() is not None:
                        break
                    time.sleep(0.05)
                observed = probe_pid(marker) is not None
                proc.send_signal(signal.SIGHUP)
                time.sleep(0.3)
                alive_after_hup = proc.poll() is None
                go.touch()
                code = proc.wait(timeout=60)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            leftovers = [p.name for p in case_tmp.iterdir()
                         if p.name.startswith("quality-check-")]
            return observed, alive_after_hup, code, ran.exists(), leftovers

        observed, alive, code, ran, leftovers = ignored_hup_case("pass", 0)
        check("nohup case observed the owned command before SIGHUP", observed)
        check("an ignored SIGHUP does not stop the gate", alive, code)
        check("under an ignored SIGHUP the owned command completes and the gate exits 0",
              code == 0 and ran and not leftovers, (code, ran, leftovers))
        observed, alive, code, ran, leftovers = ignored_hup_case("fail", 3)
        check("an ignored SIGHUP keeps the owned command's own nonzero exit",
              observed and alive and code == 3 and ran and not leftovers,
              (observed, alive, code, ran, leftovers))

        print("bad runner inputs")
        broken = root / "broken catalogue.json"
        broken.write_text("{not json")
        result = run_gate([], catalogue=broken, tmpdir=tmp)
        check("an invalid catalogue fails without a pass claim",
              result.returncode not in (0,) and SUCCESS not in result.stdout
              and "Traceback" not in result.stderr,
              (result.returncode, result.stderr))
        result = run_gate([], catalogue=root / "absent catalogue.json", tmpdir=tmp)
        check("a missing catalogue fails cleanly",
              result.returncode not in (0,) and "Traceback" not in result.stderr,
              (result.returncode, result.stderr))
        bad_lane = root / "bad lane catalogue.json"
        bad_lane.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [{"id": "n1", "argv": ["bash", "-c", "exit 0"],
                          "lanes": ["not-a-lane"]}],
        }))
        result = run_gate([], catalogue=bad_lane, tmpdir=tmp)
        check("a command with an unknown lane is rejected",
              result.returncode not in (0,) and "Traceback" not in result.stderr,
              (result.returncode, result.stderr))
        dup_id = root / "duplicate id catalogue.json"
        dup_id.write_text(json.dumps({
            "format": 1, "lanes": ["alpha"],
            "commands": [
                {"id": "same", "argv": ["bash", "-c", "exit 0"], "lanes": ["alpha"]},
                {"id": "same", "argv": ["bash", "-c", "exit 0"], "lanes": ["alpha"]},
            ],
        }))
        result = run_gate([], catalogue=dup_id, tmpdir=tmp)
        check("duplicate command ids are rejected",
              result.returncode not in (0,) and "Traceback" not in result.stderr,
              (result.returncode, result.stderr))
    finally:
        import shutil
        shutil.rmtree(root, ignore_errors=True)

    print()
    print(f"quality-gate selftest: {ok_count} ok, {fail_count} failed")
    return 1 if fail_count else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Offline regression for the Source ledger diagnostic in dispatch_sha.

A selected-function harness runs the actual installed engine text (the
QUALITY_PY block of unio-install.sh) against disposable synthetic
fixtures. It demonstrates the four ledger cases that matter for the
damaged-ledger diagnostic:

* valid history (including run records for other tasks) stays passable;
* invalid JSON syntax midfile fails closed naming the project-relative
  journal and the exact physical row, never the row's contents;
* valid JSON that is not an object record fails closed the same way;
* undecodable bytes fail closed the same way;
* a valid record that proves a Source existed still refuses legacy
  manual verification without bound evidence.

The recovery-plan block exercises the read-only comparison helpers and
the recovery-stage block exercises the private verified recovery package:
byte-identical copies of both originals, a receipt bound to hashes,
counts and time, and refusals (wrong, stale, changed, missing or unsafe
inputs) that never touch existing packages or the original files.

Every case asserts the fixture journal is byte-identical afterwards (no
ledger mutation) and a subprocess guard proves zero provider launches.
No real ledger row content is used: all fixture rows are synthetic. One
end-to-end check replays the exact `quality dispatch-sha` invocation the
bash engine performs (python3 - with the engine text on stdin), plus the
exact `quality ledger-recovery-stage` entry.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent.parent
INSTALLER = (SOURCE / 'unio-install.sh').read_text()
QUALITY = INSTALLER.split("<<'QUALITY_PY'\n", 1)[1].split('\nQUALITY_PY', 1)[0]
DEFINITIONS = QUALITY.split('\ntry:\n    cmd,*a=sys.argv[1:]', 1)[0]

JOURNAL = 'coord/reports/ledger.jsonl'
WORKER = 'mock'
TASK = 'ledger-fixture-task'
OTHER = 'other-fixture-task'
HEX = '0' * 64

checks = 0


def check(label, condition, detail=None):
    global checks
    if not condition:
        raise AssertionError(f'{label}: {detail}')
    checks += 1
    print('  ok ' + label, flush=True)


class NoProviders:
    """Any subprocess use inside the harness is a provider launch."""

    def __getattr__(self, name):
        raise AssertionError('provider launch attempted: ' + name)


def engine():
    ns = {'__name__': 'unio_ledger_diagnostic_fixture'}
    exec(compile(DEFINITIONS, 'QUALITY_PY', 'exec'), ns)
    ns['subprocess'] = NoProviders()
    return ns


def fixture(root, rows):
    """Write a synthetic ledger; rows are bytes or (str|bytes) lines."""
    reports = root / 'coord' / 'reports'
    reports.mkdir(parents=True, exist_ok=True)
    (root / 'coord' / 'results').mkdir(parents=True, exist_ok=True)
    (root / 'wt' / WORKER).mkdir(parents=True, exist_ok=True)
    ledger = reports / 'ledger.jsonl'
    ledger.write_bytes(b'\n'.join(rows) + (b'\n' if rows else b''))
    return ledger


def event(task, kind):
    return json.dumps({'task': task, 'event': kind, 'worker': WORKER,
                       'run_id': 'f' * 32}).encode()


def tree_state(root, skip=()):
    state = {}
    for path in sorted(root.rglob('*')):
        if any(str(path.relative_to(root)).startswith(part) for part in skip):
            continue
        if path.is_file():
            state[str(path.relative_to(root))] = path.read_bytes()
    return state


def call(ns, root, task=TASK, d=None):
    return ns['dispatch_sha'](str(root), WORKER, task, d)


def expect_refusal(ns, root, ledger, task, needle, row, label, body):
    before = ledger.read_bytes()
    state_before = tree_state(root)
    try:
        call(ns, root, task)
    except ValueError as exc:
        message = str(exc)
        check(label + ' names the journal', JOURNAL in message, message)
        check(label + ' names the exact physical row', f'row {row}' in message, message)
        check(label + ' names the failure class', needle in message, message)
        check(label + ' carries actionable wording',
              'inspect that row' in message and 'never skip, repair or rewrite ledger history' in message,
              message)
        check(label + ' hides the row contents', body not in message, message)
    else:
        raise AssertionError(label + ' accepted a damaged ledger')
    check(label + ' leaves the ledger byte-identical', ledger.read_bytes() == before)
    check(label + ' mutates nothing else', tree_state(root) == state_before)


def check_recovery_plan(ns, root):
    plan = ns["ledger_recovery_plan"]
    marker = b"ROW_CONTENT_MUST_NOT_BE_ECHOED"

    def setup(name, rows):
        case_root = root / name
        ledger = fixture(case_root, rows)
        backup = ledger.with_name(ledger.name + ".bak")
        return case_root, ledger, backup

    def run_unchanged(case_root, ledger, backup):
        before = (ledger.read_bytes(), backup.read_bytes() if backup.exists() else None)
        result = plan(str(case_root), str(backup) if backup.exists() else None)
        after = (ledger.read_bytes(), backup.read_bytes() if backup.exists() else None)
        check("contents_unchanged", before == after)
        return result

    valid = b'{"id":1}'
    second = b'{"id":2}'
    clean_root, clean_ledger, clean_backup = setup("clean", [valid, second])
    clean = run_unchanged(clean_root, clean_ledger, clean_backup)
    check("clean_state", clean["state"] == "clean")
    check("clean_not_recovery_candidate", plan(str(clean_root), str(clean_ledger))["state"] == "backup_rejected")
    check("plan_fields", all(key in clean for key in (
        "state", "original_sha256", "bad_rows", "bad_rows_total",
        "final_record_terminated"
    )))

    damaged = [valid, marker, second]
    repaired = b'{"id":3}'
    case_root, ledger, backup = setup("repaired", damaged)
    backup.write_bytes(valid + b"\n" + repaired + b"\n" + second + b"\n")
    accepted = run_unchanged(case_root, ledger, backup)
    check("damaged_two_rows", accepted["bad_rows_total"] == 1 and len(accepted["bad_rows"]) == 1)
    check("backup_matches_intact_history", accepted["state"] == "backup_matches_intact_history")
    check("backup_sha256_when_read", "backup_sha256" in accepted)

    altered_root, altered_ledger, altered_backup = setup("altered", damaged)
    altered_backup.write_bytes(b'{"id":99}\n' + repaired + b"\n" + second + b"\n")
    altered = run_unchanged(altered_root, altered_ledger, altered_backup)
    check("altered_intact_row_rejected", altered["state"] != "backup_matches_intact_history")

    short_root, short_ledger, short_backup = setup("short", damaged)
    short_backup.write_bytes(valid + b"\n" + repaired + b"\n")
    short = run_unchanged(short_root, short_ledger, short_backup)
    check("shorter_candidate_rejected", short["state"] != "backup_matches_intact_history")

    final_root, final_ledger, final_backup = setup("unterminated", [valid, second])
    final_ledger.write_bytes(valid + b"\n" + second)
    final_backup.write_bytes(valid + b"\n" + second + b"\n")
    final = run_unchanged(final_root, final_ledger, final_backup)
    check("final_record_unterminated", final["final_record_terminated"] is False)
    check("final_dict_may_gain_lf", final["state"] == "backup_matches_intact_history")

    symlink_root, symlink_ledger, symlink_backup = setup("symlink", damaged)
    outside = symlink_root / "outside-backup"
    outside.write_bytes(valid + b"\n" + repaired + b"\n" + second + b"\n")
    if symlink_backup.exists() or symlink_backup.is_symlink():
        symlink_backup.unlink()
    symlink_backup.symlink_to(outside)
    symlink = run_unchanged(symlink_root, symlink_ledger, symlink_backup)
    check("symlink_backup_refused", symlink_backup.is_symlink() and symlink["state"] != "backup_matches_intact_history")

    dense_count = 6000
    repair_index = 2048
    dense_rows = [b'{"id":%d}' % i for i in range(dense_count)]
    dense_rows[repair_index] = marker
    dense_root, dense_ledger, dense_backup = setup("dense", dense_rows)

    candidate_rows = list(dense_rows)
    candidate_rows[repair_index] = b'{"id":6000}'
    candidate_rows[repair_index + 1] = b'{"id":6001}'
    dense_payload = b"\n".join(candidate_rows) + b"\n"
    dense_backup.write_bytes(dense_payload)
    dense = run_unchanged(dense_root, dense_ledger, dense_backup)
    expected_digest = hashlib.sha256(dense_payload).hexdigest()
    check("dense_physical_row_count", dense["counts"] == {
        "total": dense_count, "valid": dense_count - 1, "malformed": 1,
    })
    check("dense_single_repairable_row", dense["bad_rows"] == [
        {"row": repair_index + 1, "reason": "invalid_json"},
    ])
    check("dense_backup_digest_recalculated", dense.get("backup_sha256") == expected_digest)
    check("dense_changed_later_row_rejected", dense["state"] == "backup_rejected" and dense["reason"] == "backup_does_not_match")

    output = json.dumps([clean, accepted, altered, short, final, symlink, dense])
    check("selection_does_not_echo_rows", marker.decode("ascii") not in output and repaired.decode("ascii") not in output)

def check_recovery_stage(ns, root):
    stage = ns["ledger_recovery_stage"]
    plan = ns["ledger_recovery_plan"]
    marker = b"ROW_CONTENT_MUST_NOT_BE_ECHOED"

    def setup(name, rows):
        case_root = root / name
        ledger = fixture(case_root, rows)
        backup = ledger.with_name("trusted-backup.jsonl")
        return case_root, ledger, backup

    def confirmed(case_root, backup, payload):
        backup.write_bytes(payload)
        current = plan(str(case_root), str(backup))
        check("stage fixture plan confirmed",
              current["state"] == "backup_matches_intact_history", json.dumps(current))
        return current["original_sha256"], current["backup_sha256"]

    def packages(case_root):
        parent = case_root / "coord" / "ledger-recoveries"
        return sorted(p.name for p in parent.iterdir()) if parent.is_dir() else []

    def expect_refusal(label, case_root, backup, expect_ledger, expect_backup,
                       reasons, originals=None):
        entries_before = packages(case_root)
        state_before = tree_state(case_root)
        result = stage(str(case_root), str(backup), expect_ledger, expect_backup)
        check(label + " refused", result["state"] == "refused", json.dumps(result))
        check(label + " names a reason", result.get("reason") in reasons, json.dumps(result))
        check(label + " returns no package identity", result.get("package_id") is None)
        check(label + " preserves existing packages", packages(case_root) == entries_before)
        check(label + " mutates nothing", tree_state(case_root) == state_before)
        if originals is not None:
            check(label + " preserves the original inputs", originals())
        return result

    # 1. Successful package: a damaged ledger plus a matching backup, both
    #    digests confirmed from the current plan, stage byte-exact copies
    #    in one new private package with a bound receipt.
    damaged = [b'{"id":1}', marker, b'{"id":2}']
    payload = b'{"id":1}\n{"id":3}\n{"id":2}\n'
    case_root, ledger, backup = setup("stage-ok", damaged)
    ledger_sha256, backup_sha256 = confirmed(case_root, backup, payload)
    originals = lambda: (ledger.read_bytes(), backup.read_bytes())
    expected_originals = originals()
    outside_before = tree_state(case_root, skip=("coord/ledger-recoveries",))
    result = stage(str(case_root), str(backup), ledger_sha256, backup_sha256)
    check("stage reports staged", result["state"] == "staged", json.dumps(result))
    package = case_root / result["package_path"]
    check("stage returns the package identity",
          result["package_id"] == package.name and package.is_dir(), json.dumps(result))
    check("stage package dir is private 0700",
          stat.S_IMODE(package.stat().st_mode) == 0o700)
    for name in ("ledger.jsonl", "backup.jsonl", "receipt.json"):
        check("stage file " + name + " is private 0600",
              stat.S_IMODE((package / name).stat().st_mode) == 0o600)
    check("stage ledger copy is byte-identical",
          (package / "ledger.jsonl").read_bytes() == expected_originals[0])
    check("stage backup copy is byte-identical",
          (package / "backup.jsonl").read_bytes() == expected_originals[1])
    receipt = json.loads((package / "receipt.json").read_text())
    check("receipt binds both digests",
          receipt["archived"]["ledger"]["sha256"] == ledger_sha256
          and receipt["archived"]["backup"]["sha256"] == backup_sha256)
    check("receipt binds counts",
          receipt["plan"]["counts"] == {"total": 3, "valid": 2, "malformed": 1})
    check("receipt binds time", receipt["created_at"] == result["created_at"])
    check("receipt marks the package not applied", receipt["applied"] is False)
    check("stage output hides row contents",
          marker.decode("ascii") not in json.dumps(result) + (package / "receipt.json").read_text()
          and b'{"id":3}' not in json.dumps(result).encode())
    check("stage preserves the original inputs", originals() == expected_originals)
    check("stage mutates nothing outside the destination",
          tree_state(case_root, skip=("coord/ledger-recoveries",)) == outside_before)

    # 2. Existing sibling packages stay untouched; a second confirmed stage
    #    adds one package and never rewrites the first.
    first_package = tree_state(package)
    ledger_sha256, backup_sha256 = confirmed(case_root, backup, payload)
    second = stage(str(case_root), str(backup), ledger_sha256, backup_sha256)
    check("second stage reports staged", second["state"] == "staged", json.dumps(second))
    check("second stage makes a new package", second["package_id"] != result["package_id"])
    check("first package survives byte-identical",
          tree_state(case_root / result["package_path"]) == first_package)
    check("exactly two packages exist", len(packages(case_root)) == 2)

    # 3. Wrong or malformed digests refuse before any copy.
    expect_refusal("wrong ledger digest", case_root, backup, "0" * 64, backup_sha256,
                   ("stale_ledger_digest",), originals)
    expect_refusal("wrong backup digest", case_root, backup, ledger_sha256, "1" * 64,
                   ("stale_backup_digest",), originals)
    expect_refusal("uppercase digest", case_root, backup, ledger_sha256.upper(), backup_sha256,
                   ("invalid_expected_ledger_digest",), originals)
    expect_refusal("short digest", case_root, backup, ledger_sha256, backup_sha256[:63],
                   ("invalid_expected_backup_digest",), originals)
    expect_refusal("spaced digest value", case_root, backup,
                   ledger_sha256, backup_sha256 + " --json",
                   ("invalid_expected_backup_digest",), originals)

    # 4. Changed inputs refuse: the plan is recomputed, so a changed ledger
    #    or backup no longer matches the operator-confirmed digests.
    changed = b'{"id":1}\n{"id":3}\n{"id":2}\n{"id":4}\n'
    ledger.write_bytes(changed)
    expect_refusal("changed ledger", case_root, backup, ledger_sha256, backup_sha256,
                   ("stale_ledger_digest", "plan_not_confirmed"))
    ledger.write_bytes(expected_originals[0])
    backup.write_bytes(b'{"id":1}\n{"id":9}\n{"id":2}\n')
    expect_refusal("changed backup", case_root, backup, ledger_sha256, backup_sha256,
                   ("stale_backup_digest", "plan_not_confirmed"))
    backup.write_bytes(expected_originals[1])
    check("changed-input probes restore the originals", originals() == expected_originals)

    # 5. Missing inputs refuse.
    backup.unlink()
    expect_refusal("missing backup", case_root, backup, ledger_sha256, backup_sha256,
                   ("plan_not_confirmed",))
    backup.write_bytes(expected_originals[1])
    empty_root = root / "stage-empty"
    empty_root.mkdir()
    expect_refusal("absent ledger", empty_root, backup, ledger_sha256, backup_sha256,
                   ("plan_not_confirmed",))

    # 6. Clean, rejected or unsafe comparisons refuse: staging is only for
    #    a currently damaged ledger with a matching backup.
    clean_root, clean_ledger, clean_backup = setup("stage-clean", [b'{"id":1}', b'{"id":2}'])
    clean_backup.write_bytes(clean_ledger.read_bytes())
    clean_plan = plan(str(clean_root), str(clean_backup))
    expect_refusal("clean ledger", clean_root, clean_backup,
                   clean_plan["original_sha256"], clean_plan["original_sha256"],
                   ("plan_not_confirmed",))
    reject_root, reject_ledger, reject_backup = setup("stage-reject", damaged)
    reject_backup.write_bytes(b'{"id":9}\n{"id":3}\n{"id":2}\n')
    reject_plan = plan(str(reject_root), str(reject_backup))
    expect_refusal("rejected backup", reject_root, reject_backup,
                   reject_plan["original_sha256"], "2" * 64,
                   ("plan_not_confirmed",))
    unsafe_root, unsafe_ledger, unsafe_backup = setup("stage-unsafe", damaged)
    unsafe_outside = unsafe_root / "outside-backup"
    unsafe_outside.write_bytes(payload)
    unsafe_backup.symlink_to(unsafe_outside)
    unsafe_plan = plan(str(unsafe_root), str(unsafe_backup))
    expect_refusal("symlink backup", unsafe_root, unsafe_backup,
                   unsafe_plan["original_sha256"], "3" * 64,
                   ("plan_not_confirmed",))

    # 7. End-to-end: replay the exact `quality ledger-recovery-stage` entry
    #    the bash engine performs, including explicit option parsing.
    ledger.write_bytes(expected_originals[0])
    backup.write_bytes(expected_originals[1])
    current = plan(str(case_root), str(backup))
    env = {k: v for k, v in os.environ.items() if not k.startswith("UNIO_")}
    env["UNIO_QUALITY_CONF"] = str(root / "conf")
    before = originals()
    done = subprocess.run(
        [sys.executable, "-", "ledger-recovery-stage", str(case_root),
         "--backup", str(backup),
         "--expect-ledger-sha256", current["original_sha256"],
         "--expect-backup-sha256", current["backup_sha256"], "--json"],
        input=QUALITY, capture_output=True, text=True, env=env, timeout=120)
    check("engine stage entry succeeds", done.returncode == 0, done.stderr)
    staged = json.loads(done.stdout)
    check("engine stage prints staged JSON",
          staged["state"] == "staged" and staged["package_id"]
          and (case_root / staged["package_path"]).is_dir(), done.stdout)
    check("engine stage hides row contents", marker.decode("ascii") not in done.stdout + done.stderr)
    refused = subprocess.run(
        [sys.executable, "-", "ledger-recovery-stage", str(case_root),
         "--backup", str(backup), "--bogus"],
        input=QUALITY, capture_output=True, text=True, env=env, timeout=120)
    check("engine stage rejects unknown options", refused.returncode == 2, refused.stdout)
    check("engine refusal prints JSON",
          json.loads(refused.stdout)["reason"] == "invalid_options", refused.stdout)
    duplicated = subprocess.run(
        [sys.executable, "-", "ledger-recovery-stage", str(case_root),
         "--backup", str(backup), "--backup", str(backup),
         "--expect-ledger-sha256", current["original_sha256"],
         "--expect-backup-sha256", current["backup_sha256"]],
        input=QUALITY, capture_output=True, text=True, env=env, timeout=120)
    check("engine stage rejects duplicate options", duplicated.returncode == 2, duplicated.stdout)
    check("engine duplicate refusal prints JSON",
          json.loads(duplicated.stdout)["reason"] == "invalid_options", duplicated.stdout)
    check("engine stage run preserves the original inputs", originals() == before)

def main():
    print('ledger diagnostic: selected-function harness against the installed engine')
    ns = engine()
    with tempfile.TemporaryDirectory(prefix='unio-ledger-diagnostic-') as temporary:
        root = Path(temporary)

        # 1. Valid history: object records, run evidence for another task,
        #    and an empty non-object-free journal all stay passable. The
        #    no-provider semantics are intact: absence of Source permits
        #    machine-only checks (empty binding), never a fabricated SHA.
        ledger = fixture(root, [event(OTHER, 'run_start'),
                                 event(OTHER, 'run'),
                                 event(TASK, 'queued')])
        before = ledger.read_bytes()
        check('valid history yields no binding', call(ns, root) is None)
        check('valid history leaves the ledger untouched', ledger.read_bytes() == before)
        ledger.unlink()
        check('absent ledger yields no binding', call(ns, root) is None)

        # 2. Invalid JSON syntax midfile: row 3 of 5 is malformed.
        bad = b'{"event": "run_start"'  # truncated object, synthetic
        sentinel = 'TRUNCATED-SYNTAX-SENTINEL'
        ledger = fixture(root, [event(OTHER, 'run_start'), event(OTHER, 'run'),
                                bad + sentinel.encode(), event(OTHER, 'run'),
                                event(OTHER, 'run_start')])
        expect_refusal(ns, root, ledger, TASK, 'not valid JSON', 3,
                       'invalid syntax midfile', sentinel)

        # 3. Valid JSON that is not an object record: row 2 is an array.
        ledger = fixture(root, [event(OTHER, 'run_start'), b'[1, 2, 3]'])
        expect_refusal(ns, root, ledger, TASK, 'not a JSON object record', 2,
                       'valid JSON non-object', '[1, 2, 3]')

        # 4. Undecodable bytes: row 2 is not valid text at all.
        ledger = fixture(root, [event(OTHER, 'run_start'), b'\x80\x81\x82 not text'])
        expect_refusal(ns, root, ledger, TASK, 'not decodable text', 2,
                       'undecodable bytes', 'not text')

        # 5. Actual Source evidence: a valid run_start record for this
        #    exact task still refuses legacy manual verification without
        #    bound dispatch evidence. The ledger itself is healthy.
        ledger = fixture(root, [event(OTHER, 'run_start'),
                                event(TASK, 'run_start'),
                                event(OTHER, 'run')])
        before = ledger.read_bytes()
        try:
            call(ns, root)
        except ValueError as exc:
            check('recorded Source refuses unbound verification',
                  'dispatch binding unavailable for recorded Source' in str(exc), str(exc))
        else:
            raise AssertionError('recorded Source accepted without bound evidence')
        check('Source refusal leaves the ledger untouched', ledger.read_bytes() == before)

        # 6. Original runs stay intact: a persisted result with a bound
        #    dispatch revision returns its task SHA without reading the
        #    ledger at all.
        rev = {'candidate_commit': HEX, 'base_commit': HEX,
               'task_sha256': 'a' * 64, 'worktree_sha256': HEX}
        d = ns['fresh'](WORKER, TASK)
        d['process'] = dict(state='succeeded', exit_code=0, revision=rev)
        d['dispatch_revision'] = rev
        check('bound original run returns its task SHA',
              call(ns, root, d=d) == 'a' * 64)

        # 7. End-to-end: replay the exact `quality dispatch-sha` entry the
        #    bash engine performs and check the surfaced operator error.
        ledger = fixture(root, [event(OTHER, 'run_start'),
                                b'{"event": "run_start"' + b'ENDTOEND-SYNTAX-SENTINEL',
                                event(OTHER, 'run')])
        before = ledger.read_bytes()
        env = {k: v for k, v in os.environ.items() if not k.startswith('UNIO_')}
        env['UNIO_QUALITY_CONF'] = str(root / 'conf')
        result = subprocess.run([sys.executable, '-', 'dispatch-sha', str(root), WORKER, TASK],
                               input=QUALITY, capture_output=True, text=True, env=env,
                               timeout=120)
        check('engine entry fails closed', result.returncode == 2, str(result.returncode))
        check('engine error carries the quality prefix and row',
              result.stderr.startswith('unio quality: malformed Source ledger: ')
              and f'{JOURNAL} row 2' in result.stderr, result.stderr)
        check('engine error hides the row contents',
              'ENDTOEND-SYNTAX-SENTINEL' not in result.stderr, result.stderr)
        check('engine run leaves the ledger byte-identical', ledger.read_bytes() == before)

        check_recovery_plan(ns, root / 'recovery')
        check_recovery_stage(ns, root / 'recovery-stage')

    print(f'unio-ledger-diagnostic: {checks} checks passed')


if __name__ == '__main__':
    main()

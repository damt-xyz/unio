#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Disposable regression for the managed Source-ledger writer lease.

Every managed append to ``coord/reports/ledger.jsonl`` — the engine's
``ledger_add`` and the stock post-merge hook — must serialize through one
private lease lock (``coord/.locks/ledger-writer.lock``, a regular file
owned by the current user, mode 0600) whose identity is independent of
the journal's inode, so a later recovery can replace the journal without
breaking writer exclusion. Both writers embed the exact same shared
module (``tools/ledger-writer.py``, injected byte-identically by
``tools/embed-ledger-writer.py``), so hook and engine cannot diverge on
the lock path or the lease rules; merge events are encoded by a real
JSON serializer, so subjects with Windows paths, quotes or tabs
round-trip as one complete valid JSON object.

This suite runs the exact installed script text (functions and hook
heredoc extracted from unio-install.sh, never retyped) against synthetic
TASK-local fixtures under the task's own TMPDIR:

* both normal append paths (engine row and stock merge row) log exactly
  one complete JSON object per event and preserve prior rows;
* concurrent writers under real contention produce only whole rows;
* a held lease gives a clean, bounded, graceful refusal: explicit
  "NOT logged" evidence, nonzero exit for the engine, exit 0 for the
  hook (a completed merge is never undone or falsely reported);
* a held legacy-mode (0644) lease refuses without appending or
  repairing: the lease is tightened only under the acquired exclusive
  lease, never chmod'ed through a holder, and a repair that cannot
  establish privacy refuses;
* a refused post-run append never replaces the Source's real exit: the
  engine's exact installed run tail returns the genuine nonzero exit
  (exit 17 stays 17, not errexit's 1) with the actual ledger refusal
  preserved on stderr and in the report, and a successful Source with
  a refused append returns the distinct bookkeeping status while the
  report keeps the real exit 0;
* unsafe lock paths (symlink lock, symlink directory, non-regular
  lock, hard-linked lock, invalid or excessive wait value, unsafe
  root) are refused without a write;
* the lease stays a private owned single-link file, and a legacy
  group-readable lock is tightened rather than trusted;
* the wait is bounded and configurable (whole seconds 0-600,
  default 10; 0 is non-blocking; invalid or excessive values are
  refused immediately);
* a journal replaced under a recovery (new inode) keeps the same lease;
* a legacy/custom post-merge hook is left untouched by the installer,
  and stays outside the locking guarantee.

No real project ledger is read, written or inspected: every fixture is
created under this run's own temporary directory.
"""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parent.parent
INSTALLER = (SOURCE / 'unio-install.sh').read_text()

JOURNAL = 'coord/reports/ledger.jsonl'
LEASE = 'coord/.locks/ledger-writer.lock'
PAD = 'P' * 3000

checks = 0
TASK_TMP = None


def check(label, condition, detail=None):
    global checks
    if not condition:
        raise AssertionError(f'{label}: {detail}')
    checks += 1
    print('  ok ' + label, flush=True)


def extract_bash(name):
    """Exact installed text of one bash function (column-0 closing brace)."""
    match = re.search(rf'^{re.escape(name)}\(\) \{{', INSTALLER, re.M)
    if match is None:
        raise AssertionError(f'function not found in installer: {name}')
    end = INSTALLER.index('\n}\n', match.end())
    return INSTALLER[match.start():end + 2]  # include the closing brace line


def stock_hook_text():
    """Exact installed text of the stock post-merge hook heredoc."""
    return INSTALLER.split("<<'HOOK_MERGE_EOF'\n", 1)[1].split('\nHOOK_MERGE_EOF', 1)[0]


def run_tail_text():
    """Exact installed text of cmd_run's final ledger block.

    From the post-run ledger_add (``local ledger_rc``) through
    ``return "$verify_rc"`` — the code that must keep the Source's real
    exit when the final append is refused.
    """
    start = INSTALLER.index('  local ledger_rc=0 ledger_refusal=""\n')
    end = INSTALLER.index('  return "$verify_rc"\n', start) + len('  return "$verify_rc"\n')
    return INSTALLER[start:end]


def child_env(**unio):
    env = {k: v for k, v in os.environ.items() if not k.startswith('UNIO_')}
    env['TMPDIR'] = str(TASK_TMP)
    for key, value in unio.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    return env


class Driver:
    """Bash driver assembling the exact installed function texts."""

    def __init__(self, base):
        # ledger_add embeds the shared writer module (tools/ledger-writer.py)
        # as a python3 heredoc; extracting the function text carries it along.
        body = '\n'.join([
            '#!/usr/bin/env bash',
            'set -euo pipefail',
            'die() { echo "die: $*" >&2; exit 1; }',
            'remote_guard() { return 0; }',
            extract_bash('ledger_add'),
            extract_bash('is_unio_guard'),
            extract_bash('install_guard_hooks'),
            'cmd="$1"; shift',
            'case "$cmd" in',
            '  add) ledger_add "$@" ;;',
            '  install-hooks) install_guard_hooks "$1" ;;',
            '  *) echo "unknown driver command: $cmd" >&2; exit 2 ;;',
            'esac',
            '',
        ])
        self.path = base / 'driver.bash'
        self.path.write_text(body)
        self.hook = base / 'post-merge'
        self.hook.write_text(stock_hook_text())
        os.chmod(self.hook, 0o755)
        # A second driver around cmd_run's exact final ledger block: the
        # same errexit setting as the engine, the exact installed ledger_add
        # and json_str_encode, and a cmd_verify stub that fails the test if
        # automatic verification runs from a refused append.
        self.tail = base / 'run-tail.bash'
        self.tail.write_text('\n'.join([
            '#!/usr/bin/env bash',
            'set -euo pipefail',
            extract_bash('json_str_encode'),
            extract_bash('ledger_add'),
            'cmd_verify() { echo "UNEXPECTED: cmd_verify ran in the fixture" >&2; return 9; }',
            'run_tail() {',
            '  local root="$1" task="$2" worker="$3" agent="$4" rc="$5" report="$6"',
            '  local dur=1 wallsec=1 suspended=0 snap_failed=0 ref_failed=0 record_failed=0',
            '  local ref_status="ok" ref_observed="agent/$worker" wall=0',
            '  local commits=0 files=0 ins=0 dels=0 unc=0',
            run_tail_text(),
            '}',
            'run_tail "$@"',
            '',
        ]))

    def run_tail(self, root, task, worker, agent, rc, report, wait=None, timeout=120):
        env = child_env()
        if wait is not None:
            env['UNIO_LEDGER_LOCK_WAIT'] = str(wait)
        return subprocess.run(['bash', str(self.tail), str(root), task, worker, agent,
                               str(rc), str(report)],
                              capture_output=True, text=True, env=env, timeout=timeout)

    def run(self, *args, wait=None, timeout=120):
        env = child_env()
        if wait is not None:
            env['UNIO_LEDGER_LOCK_WAIT'] = str(wait)
        return subprocess.run(['bash', str(self.path), *args],
                              capture_output=True, text=True, env=env, timeout=timeout)

    def add(self, root, row, wait=None):
        return self.run('add', str(root), row, wait=wait)

    def spawn_add(self, root, row, wait=None):
        env = child_env()
        if wait is not None:
            env['UNIO_LEDGER_LOCK_WAIT'] = str(wait)
        return subprocess.Popen(['bash', str(self.path), 'add', str(root), row],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env)

    def spawn_hook(self, cwd):
        return subprocess.Popen([str(self.hook)], cwd=str(cwd),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=child_env())

    def hook_run(self, cwd, wait=None, timeout=120):
        env = child_env()
        if wait is not None:
            env['UNIO_LEDGER_LOCK_WAIT'] = str(wait)
        return subprocess.run([str(self.hook)], cwd=str(cwd),
                              capture_output=True, text=True, env=env, timeout=timeout)


def ledger(root):
    return root / JOURNAL


def lease(root):
    return root / LEASE


def make_project(name, rows=()):
    root = TASK_TMP / name
    reports = root / 'coord' / 'reports'
    reports.mkdir(parents=True)
    if rows:
        ledger(root).write_bytes(b''.join(row + b'\n' for row in rows))
    return root


def make_merge_repo(name, subject='merge ledger-writer fixture', reports=True, rows=()):
    """Fixture repo whose HEAD is a real merge of agent/mock into main."""
    root = TASK_TMP / name
    repo = root / 'repo'
    repo.mkdir(parents=True)
    if reports:
        make_project(name, rows)  # coord/reports under the same root
    (repo / 'tracked').write_text('fixture\n')
    run_git(repo, 'init', '-q')
    run_git(repo, 'checkout', '-q', '-b', 'main')
    run_git(repo, 'add', 'tracked')
    run_git(repo, 'commit', '-q', '-m', 'base')
    run_git(repo, 'checkout', '-q', '-b', 'agent/mock')
    (repo / 'worker-file').write_text('worker change\n')
    run_git(repo, 'add', 'worker-file')
    run_git(repo, 'commit', '-q', '-m', 'worker work')
    run_git(repo, 'checkout', '-q', 'main')
    run_git(repo, 'merge', '--no-ff', '-q', 'agent/mock', '-m', subject)
    return root, repo


def run_git(cwd, *args):
    env = child_env()
    env.update({
        'GIT_AUTHOR_NAME': 'fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.invalid',
        'GIT_COMMITTER_NAME': 'fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.invalid',
    })
    result = subprocess.run(['git', *args], cwd=str(cwd), capture_output=True,
                            text=True, env=env, timeout=60)
    if result.returncode != 0:
        raise AssertionError(f'git {args[0]} failed: {result.stderr}')
    return result


def hold_lease(root, seconds):
    """Hold the writer lease from an external process; returns (proc, ready)."""
    lease(root).parent.mkdir(parents=True, exist_ok=True)
    ready = TASK_TMP / f'ready-{time.monotonic_ns()}.flag'
    code = (
        'import fcntl, os, sys, time\n'
        'fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n'
        'fcntl.flock(fd, fcntl.LOCK_EX)\n'
        'open(sys.argv[2], "w").close()\n'
        'time.sleep(float(sys.argv[3]))\n'
        'os.close(fd)\n'
    )
    proc = subprocess.Popen([sys.executable, '-c', code, str(lease(root)),
                             str(ready), str(seconds)], env=child_env())
    for _ in range(500):
        if ready.exists():
            return proc, ready
        if proc.poll() is not None:
            raise AssertionError('lease holder exited before holding')
        time.sleep(0.01)
    raise AssertionError('lease holder never signaled readiness')


def rows_of(root):
    data = ledger(root).read_bytes()
    check('journal ends with a newline', data == b'' or data.endswith(b'\n'), data[-40:])
    return [json.loads(line) for line in data.decode().splitlines()]


def engine_append_cases(driver):
    print('[engine ledger_add]')
    root = make_project('append', [b'{"event":"run_start","worker":"old","task":"historic"}'])
    row = '{"event":"run","ts":"2026-12-04T00:00:00+00:00","task":"t1","worker":"mock","exit":0}'
    result = driver.add(root, row)
    check('normal engine append exits 0', result.returncode == 0, result.stderr)
    lines = ledger(root).read_text().splitlines()
    check('engine append preserves the historical row',
          lines[0] == '{"event":"run_start","worker":"old","task":"historic"}', lines)
    check('engine append writes exactly one complete JSON object',
          lines[1:] == [row], lines[1:])
    check('engine append creates the private lease file', lease(root).is_file())
    check('lease path is beside other locks, not the journal inode',
          lease(root) == root / LEASE)

    broken = '{"event":"run"' + '\n' + '"task":"t2"}'
    before = ledger(root).read_bytes()
    result = driver.add(root, broken)
    check('multi-line row refused nonzero', result.returncode != 0, str(result.returncode))
    check('multi-line refusal has explicit evidence',
          'NOT logged' in result.stderr and 'one complete JSON object' in result.stderr,
          result.stderr)
    check('multi-line refusal leaves the journal byte-identical',
          ledger(root).read_bytes() == before)

    empty = make_project('empty-root')
    result = driver.add(empty, '')
    check('empty row refused', result.returncode != 0 and 'NOT logged' in result.stderr,
          result.stderr)
    check('empty row leaves no journal behind', not ledger(empty).exists())
    result = driver.add('', '{"event":"run","worker":"mock"}')
    check('unsafe (empty) root refused',
          result.returncode != 0 and 'unsafe ledger root' in result.stderr, result.stderr)

    rel = make_project('rel-root')
    result = driver.run('add', 'coord/relative', row)
    check('relative root refused', result.returncode != 0 and 'unsafe ledger root' in result.stderr,
          result.stderr)


def refusal_cases(driver):
    print('[graceful refusal under a held lease]')
    root = make_project('refusal', [b'{"event":"verify","worker":"old"}'])
    before = ledger(root).read_bytes()
    holder, ready = hold_lease(root, 3.0)
    try:
        started = time.monotonic()
        result = driver.add(root, '{"event":"review","worker":"mock"}', wait=1)
        elapsed = time.monotonic() - started
        check('held lease refuses nonzero', result.returncode != 0, str(result.returncode))
        check('refusal is bounded (waits the configured wait, no longer)',
              0.9 <= elapsed < 2.9, f'{elapsed:.2f}s')
        check('refusal names the lease and the missing append',
              'ledger-writer.lock' in result.stderr and 'NOT logged' in result.stderr,
              result.stderr)
        check('refusal is actionable',
              'retry' in result.stderr, result.stderr)
        check('refused append leaves the journal byte-identical',
              ledger(root).read_bytes() == before)
    finally:
        holder.wait()
        ready.unlink()

    holder, ready = hold_lease(root, 1.5)
    try:
        started = time.monotonic()
        result = driver.add(root, '{"event":"review","worker":"mock"}', wait=10)
        elapsed = time.monotonic() - started
        check('writer waits for a lease that frees in time', result.returncode == 0,
              result.stderr)
        check('waiting writer observed the held interval', elapsed >= 1.0,
              f'{elapsed:.2f}s')
        rows = rows_of(root)
        check('waited append lands as one complete object',
              [r.get('event') for r in rows] == ['verify', 'review'],
              [r.get('event') for r in rows])
    finally:
        holder.wait()
        ready.unlink()


def unsafe_path_cases(driver):
    print('[unsafe lock paths]')
    row = '{"event":"run","worker":"mock"}'
    root = make_project('symlink-lock', [b'{"event":"run_start","worker":"old"}'])
    lease(root).parent.mkdir(parents=True)
    target = root / 'coord' / 'outside.txt'
    target.write_text('must stay untouched\n')
    os.symlink(target, lease(root))
    before = ledger(root).read_bytes()
    result = driver.add(root, row)
    check('symlink lease refused', result.returncode != 0 and 'NOT logged' in result.stderr,
          result.stderr)
    check('symlink refusal names the lock path', 'ledger-writer.lock' in result.stderr,
          result.stderr)
    check('symlink target untouched', target.read_text() == 'must stay untouched\n')
    check('symlink refusal leaves the journal byte-identical',
          ledger(root).read_bytes() == before)

    root = make_project('dir-lock', [b'{"event":"run_start","worker":"old"}'])
    lease(root).mkdir(parents=True)
    before = ledger(root).read_bytes()
    result = driver.add(root, row)
    check('non-regular lease refused', result.returncode != 0 and 'NOT logged' in result.stderr,
          result.stderr)
    check('non-regular refusal leaves the journal byte-identical',
          ledger(root).read_bytes() == before)

    root = make_project('locks-symlink', [b'{"event":"run_start","worker":"old"}'])
    elsewhere = root / 'elsewhere'
    elsewhere.mkdir()
    os.symlink(elsewhere, root / 'coord' / '.locks')
    before = ledger(root).read_bytes()
    result = driver.add(root, row)
    check('symlinked lock directory refused',
          result.returncode != 0 and 'NOT logged' in result.stderr, result.stderr)
    check('lock-directory refusal leaves the journal byte-identical',
          ledger(root).read_bytes() == before)

    root = make_project('bad-wait')
    result = driver.add(root, row, wait='abc')
    check('invalid wait refused', result.returncode != 0 and 'NOT logged' in result.stderr,
          result.stderr)
    check('invalid wait names the setting',
          'UNIO_LEDGER_LOCK_WAIT' in result.stderr, result.stderr)
    check('invalid wait leaves no journal', not ledger(root).exists())


def lease_privacy_cases(driver):
    print('[private owned lease]')
    row = '{"event":"run","worker":"mock"}'
    root = make_project('private-lock')
    result = driver.add(root, row)
    check('fresh project: engine append exits 0', result.returncode == 0, result.stderr)
    st = lease(root).stat()
    check('lease is a private regular file (mode 0600)',
          stat.S_IMODE(st.st_mode) == 0o600 and stat.S_ISREG(st.st_mode), oct(st.st_mode))
    check('lease is owned by the current user', st.st_uid == os.geteuid(), st.st_uid)
    check('lease has exactly one link', st.st_nlink == 1, st.st_nlink)
    locks_mode = stat.S_IMODE((root / 'coord' / '.locks').stat().st_mode)
    check('lock directory created private (mode 0700)', locks_mode == 0o700,
          oct(locks_mode))

    legacy = make_project('legacy-lock')
    lease(legacy).parent.mkdir(parents=True)
    lease(legacy).write_text('')
    os.chmod(lease(legacy), 0o644)   # what the pre-hardening lease created
    result = driver.add(legacy, row)
    check('legacy 0644 lock: append still exits 0', result.returncode == 0,
          result.stderr)
    check('legacy lock tightened to mode 0600',
          stat.S_IMODE(lease(legacy).stat().st_mode) == 0o600,
          oct(lease(legacy).stat().st_mode))

    linked = make_project('hardlink-lock', [b'{"event":"run_start","worker":"old"}'])
    lease(linked).parent.mkdir(parents=True)
    lease(linked).write_text('')
    os.link(lease(linked), lease(linked).parent / 'extra-link.lock')
    before = ledger(linked).read_bytes()
    result = driver.add(linked, row)
    check('hard-linked lease refused', result.returncode != 0 and 'NOT logged' in result.stderr,
          result.stderr)
    check('hard-link refusal leaves the journal byte-identical',
          ledger(linked).read_bytes() == before)


def wait_bound_cases(driver):
    print('[bounded configurable wait]')
    root = make_project('wait-bound', [b'{"event":"run_start","worker":"old"}'])
    before = ledger(root).read_bytes()
    for bad in ('601', '999999999999', '1.5', '-1', ' 5', '0x10', 'abc'):
        result = driver.add(root, '{"event":"run","worker":"mock"}', wait=bad)
        check('invalid or excessive wait refused immediately: %r' % bad,
              result.returncode != 0 and 'UNIO_LEDGER_LOCK_WAIT' in result.stderr
              and 'NOT logged' in result.stderr, result.stderr)
    check('refused wait values leave the journal byte-identical',
          ledger(root).read_bytes() == before)
    result = driver.add(root, '{"event":"run","worker":"mock","wait":600}', wait=600)
    check('upper bound 600 accepted', result.returncode == 0, result.stderr)

    root = make_project('wait-zero')
    holder, ready = hold_lease(root, 2.0)
    try:
        started = time.monotonic()
        result = driver.add(root, '{"event":"run","worker":"mock"}', wait=0)
        elapsed = time.monotonic() - started
        check('wait 0 with a held lease refuses', result.returncode != 0,
              str(result.returncode))
        check('wait 0 refusal is immediate (non-blocking)', elapsed < 0.9,
              f'{elapsed:.2f}s')
        check('wait 0 refusal names the lease and the missing append',
              'ledger-writer.lock' in result.stderr and 'NOT logged' in result.stderr,
              result.stderr)
    finally:
        holder.wait()
        ready.unlink()

    root = make_project('wait-default')
    result = driver.add(root, '{"event":"run","worker":"mock"}')
    check('unset wait uses the normal default (10s)', result.returncode == 0,
          result.stderr)


def inode_independence_cases(driver):
    print('[lease survives journal replacement]')
    root = make_project('inode', [b'{"event":"run_start","worker":"old"}'])
    driver.add(root, '{"event":"run","worker":"mock","exit":0}')
    old_inode = ledger(root).stat().st_ino
    lease_inode = lease(root).stat().st_ino
    replaced = root / 'coord' / 'reports' / '.ledger-replaced'
    replaced.write_bytes(ledger(root).read_bytes())
    os.replace(replaced, ledger(root))
    check('journal really has a new inode', ledger(root).stat().st_ino != old_inode)
    check('lease keeps its inode across the replacement',
          lease(root).stat().st_ino == lease_inode)
    result = driver.add(root, '{"event":"verify","worker":"mock","verdict":"PASS"}')
    check('append after journal replacement still serializes', result.returncode == 0,
          result.stderr)
    rows = rows_of(root)
    check('replaced history plus new row all intact',
          [r.get('event') for r in rows] == ['run_start', 'run', 'verify'],
          [r.get('event') for r in rows])


def contention_cases(driver):
    print('[serialization under real contention]')
    root = make_project('contention')
    writers, expected = [], set()
    for w in range(12):
        for seq in range(6):
            row = json.dumps({'event': 'race', 'worker': f'w{w}', 'seq': seq, 'pad': PAD})
            expected.add((f'w{w}', seq))
            writers.append((row, driver.spawn_add(root, row, wait=15)))
    results = [(row, proc.communicate(), proc.returncode) for row, proc in writers]
    check('all 72 concurrent appends succeed',
          all(rc == 0 for _, _, rc in results),
          [err for _, (_, err), rc in results if rc != 0][:1])
    rows = rows_of(root)
    check('contention journal holds exactly 72 rows', len(rows) == 72, len(rows))
    seen = {(r['worker'], r['seq']) for r in rows}
    check('every row landed intact (no interleave, no loss, no duplication)',
          seen == expected and len(rows) == len(expected),
          f'{len(seen)} unique of {len(expected)}')
    check('every contended row is a complete JSON object with its payload',
          all(r.get('pad') == PAD for r in rows))

    merged_root, repo = make_merge_repo('contention-merge')
    procs = []
    for w in range(6):
        for seq in range(3):
            row = json.dumps({'event': 'run', 'worker': f'w{w}', 'seq': seq, 'pad': PAD})
            procs.append(driver.spawn_add(merged_root, row, wait=15))
    for _ in range(4):
        procs.append(driver.spawn_hook(repo))
    outcomes = [(proc.communicate(), proc.returncode) for proc in procs]
    check('mixed engine/hook contention all succeeds',
          all(rc == 0 for _, rc in outcomes),
          [err for (_, err), rc in outcomes if rc != 0][:1])
    rows = rows_of(merged_root)
    check('mixed contention journal holds exactly 22 rows', len(rows) == 22, len(rows))
    check('mixed contention: 18 engine rows and 4 merge rows',
          sum(1 for r in rows if r.get('event') == 'run') == 18
          and sum(1 for r in rows if r.get('event') == 'merge') == 4,
          [r.get('event') for r in rows])
    check('merge rows keep their normal fields',
          all(set(r) == {'event', 'ts', 'worker', 'subject'} and r['worker'] == 'mock'
              for r in rows if r.get('event') == 'merge'),
          [r for r in rows if r.get('event') == 'merge'][:1])


def hook_cases(driver):
    print('[stock post-merge hook]')
    root, repo = make_merge_repo('hook', subject='merge "quoted" subject')
    result = driver.hook_run(repo)
    check('hook exits 0 on a normal owner merge', result.returncode == 0, result.stderr)
    rows = rows_of(root)
    check('hook logs exactly one merge row', len(rows) == 1, rows)
    check('merge row keeps normal fields',
          set(rows[0]) == {'event', 'ts', 'worker', 'subject'}, rows[0])
    check('merge row names the merged worker', rows[0]['worker'] == 'mock', rows[0])
    check('merge row preserves double quotes in the subject',
          rows[0]['subject'] == 'merge "quoted" subject', rows[0])
    check('merge row carries a timestamp', bool(rows[0]['ts']), rows[0])
    check('merge row timestamp is ISO-8601 with an offset',
          re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}',
                       rows[0]['ts']) is not None, rows[0])
    check('hook used the same private lease as the engine', lease(root).is_file())

    tricky = 'Check D:\\work\\notes "quoted" and\ttab'
    tricky_root, tricky_repo = make_merge_repo('hook-fidelity', subject=tricky)
    result = driver.hook_run(tricky_repo)
    check('tricky subject: hook exits 0', result.returncode == 0, result.stderr)
    data = ledger(tricky_root).read_bytes()
    check('tricky subject: exactly one single-line row', data.count(b'\n') == 1, data)
    check('tricky subject row is a complete JSON object that round-trips',
          rows_of(tricky_root)[0]['subject'] == tricky, rows_of(tricky_root))
    check('tricky subject row keeps the event schema',
          set(rows_of(tricky_root)[0]) == {'event', 'ts', 'worker', 'subject'},
          rows_of(tricky_root)[0])

    worker_root, worker_repo = make_merge_repo('hook-worker')
    (worker_repo / '.unio-worker').write_text('mock\n')
    before = ledger(worker_root).read_bytes() if ledger(worker_root).exists() else b''
    result = driver.hook_run(worker_repo)
    check('hook exits 0 in a worker worktree', result.returncode == 0, result.stderr)
    check('worker merge is not ledger-logged',
          (ledger(worker_root).read_bytes() if ledger(worker_root).exists() else b'') == before)

    bare_root, bare_repo = make_merge_repo('hook-no-reports', reports=False)
    result = driver.hook_run(bare_repo)
    check('hook exits 0 without coord/reports', result.returncode == 0, result.stderr)
    check('hook creates no ledger without coord/reports', not ledger(bare_root).exists())
    check('hook creates no lock directory without coord/reports',
          not (bare_root / 'coord' / '.locks').exists())

    flat_root, flat_repo = make_merge_repo('hook-no-merge', reports=False)
    run_git(flat_repo, 'checkout', '-q', 'main~1')
    result = driver.hook_run(flat_repo)
    check('hook exits 0 when HEAD is not a merge', result.returncode == 0, result.stderr)
    check('non-merge commit writes nothing', not ledger(flat_root).exists())


def hook_refusal_cases(driver):
    print('[hook refusal keeps a completed merge intact]')
    old_row = (b'{"event":"merge","worker":"old"}',)
    root, repo = make_merge_repo('hook-busy', rows=old_row)
    holder, ready = hold_lease(root, 3.0)
    try:
        before = ledger(root).read_bytes()
        started = time.monotonic()
        result = driver.hook_run(repo, wait=1)
        elapsed = time.monotonic() - started
        check('busy lease: hook still exits 0 (merge stays done)',
              result.returncode == 0, str(result.returncode))
        check('busy lease refusal is bounded', 0.9 <= elapsed < 2.9, f'{elapsed:.2f}s')
        check('busy lease refusal says the merge was NOT logged',
              'merge completed but NOT logged' in result.stderr, result.stderr)
        check('busy lease refusal names the journal',
              JOURNAL in result.stderr, result.stderr)
        check('busy lease refusal leaves the journal byte-identical',
              ledger(root).read_bytes() == before)
    finally:
        holder.wait()
        ready.unlink()

    root, repo = make_merge_repo('hook-symlink', rows=old_row)
    lease(root).parent.mkdir(parents=True, exist_ok=True)
    target = root / 'coord' / 'outside.txt'
    target.write_text('must stay untouched\n')
    os.symlink(target, lease(root))
    before = ledger(root).read_bytes()
    result = driver.hook_run(repo)
    check('unsafe lock path: hook exits 0 with NOT-logged evidence',
          result.returncode == 0 and 'NOT logged' in result.stderr
          and 'unsafe lock path' in result.stderr, result.stderr)
    check('unsafe lock path refusal leaves journal and target untouched',
          ledger(root).read_bytes() == before and target.read_text() == 'must stay untouched\n')

    root, repo = make_merge_repo('hook-append-fail')
    ledger(root).mkdir(parents=True)
    result = driver.hook_run(repo)
    check('append failure: hook exits 0 (merge stays done)', result.returncode == 0,
          str(result.returncode))
    check('append failure says the merge was NOT logged',
          'append failed' in result.stderr and 'NOT logged' in result.stderr,
          result.stderr)

    root, repo = make_merge_repo('hook-bad-wait', rows=old_row)
    before = ledger(root).read_bytes()
    result = driver.hook_run(repo, wait='x')
    check('invalid wait: hook exits 0 with NOT-logged evidence',
          result.returncode == 0 and 'NOT logged' in result.stderr
          and 'UNIO_LEDGER_LOCK_WAIT' in result.stderr, result.stderr)
    check('invalid wait leaves the journal byte-identical',
          ledger(root).read_bytes() == before)


def legacy_hook_cases(driver):
    print('[legacy and custom post-merge hooks]')
    root, repo = make_merge_repo('legacy')
    hooks = repo / '.git' / 'hooks'
    custom = hooks / 'post-merge'
    custom.write_text('#!/bin/sh\necho custom merge hook ran\n')
    result = driver.run('install-hooks', str(repo))
    check('installer exits 0 with a custom hook present', result.returncode == 0,
          result.stderr)
    check('installer says the custom hook is left untouched (merges not ledger-logged)',
          'existing post-merge hook left untouched' in result.stderr
          and 'merges will not be ledger-logged' in result.stderr, result.stderr)
    check('custom hook byte-identical after install',
          custom.read_text() == '#!/bin/sh\necho custom merge hook ran\n')

    guard = hooks / 'post-merge'
    guard.write_text('#!/bin/sh\n# unio guard — old stock hook\necho old\n')
    result = driver.run('install-hooks', str(repo))
    check('installer replaces an owned legacy hook', result.returncode == 0, result.stderr)
    check('replacement is the exact current stock hook',
          guard.read_text() == stock_hook_text() + '\n' or guard.read_text() == stock_hook_text(),
          guard.read_text()[:80])
    check('current stock hook uses the shared writer lease',
          'ledger-writer.lock' in guard.read_text())
    result = driver.hook_run(repo)
    rows = rows_of(root)
    check('installed hook logs the merge through the lease',
          result.returncode == 0 and len(rows) == 1 and rows[0]['worker'] == 'mock', rows)


def held_legacy_lease_cases(driver):
    print('[held legacy-mode lease refuses without appending]')
    row = '{"event":"run","worker":"mock"}'
    root = make_project('held-legacy', [b'{"event":"run_start","worker":"old"}'])
    before = ledger(root).read_bytes()
    lease(root).parent.mkdir(parents=True)
    lease(root).write_text('')
    os.chmod(lease(root), 0o644)   # what the pre-hardening lease created
    holder, ready = hold_lease(root, 3.0)
    try:
        result = driver.add(root, row, wait=1)
        check('held 0644 lease: engine refuses instead of repairing and appending',
              result.returncode != 0, f'{result.returncode} {result.stderr}')
        check('held 0644 lease refusal is the bounded busy refusal with evidence',
              'NOT logged' in result.stderr and 'busy' in result.stderr
              and 'ledger-writer.lock' in result.stderr, result.stderr)
        check('held 0644 lease refusal leaves the journal byte-identical',
              ledger(root).read_bytes() == before)
        check('held 0644 lease is not repaired without acquiring it',
              stat.S_IMODE(lease(root).stat().st_mode) == 0o644,
              oct(stat.S_IMODE(lease(root).stat().st_mode)))
    finally:
        holder.wait()
        ready.unlink()
    result = driver.add(root, row, wait=5)
    check('released 0644 lease: append succeeds under the lease',
          result.returncode == 0, result.stderr)
    check('released 0644 lease tightened to mode 0600',
          stat.S_IMODE(lease(root).stat().st_mode) == 0o600,
          oct(stat.S_IMODE(lease(root).stat().st_mode)))
    rows = rows_of(root)
    check('released 0644 lease: exactly the new row landed',
          [r.get('event') for r in rows] == ['run_start', 'run'],
          [r.get('event') for r in rows])

    merged_root, repo = make_merge_repo('held-legacy-hook',
                                        rows=(b'{"event":"merge","worker":"old"}',))
    before = ledger(merged_root).read_bytes()
    lease(merged_root).parent.mkdir(parents=True, exist_ok=True)
    lease(merged_root).write_text('')
    os.chmod(lease(merged_root), 0o644)
    holder, ready = hold_lease(merged_root, 3.0)
    try:
        result = driver.hook_run(repo, wait=1)
        check('held 0644 lease: hook still exits 0 (merge stays done)',
              result.returncode == 0, f'{result.returncode} {result.stderr}')
        check('held 0644 lease: hook refusal is warning-only with evidence',
              'merge completed but NOT logged' in result.stderr, result.stderr)
        check('held 0644 lease: hook leaves the journal byte-identical',
              ledger(merged_root).read_bytes() == before)
    finally:
        holder.wait()
        ready.unlink()


def post_run_exit_cases(driver):
    print('[post-run ledger refusal preserves the real run exit]')
    root = make_project('exit17-held', [b'{"event":"run_start","worker":"old"}'])
    report = root / 'coord' / 'reports' / 't17.md'
    report.write_text('## run 2026-12-05T00:00:00+00:00 — worker=mock agent=mock exit=17 duration=1s\n')
    before = ledger(root).read_bytes()
    holder, ready = hold_lease(root, 3.0)
    try:
        result = driver.run_tail(root, 't17', 'mock', 'mock', 17, report, wait=1)
        check('exit 17 with a refused final append still returns 17',
              result.returncode == 17, f'{result.returncode} {result.stderr}')
        check('refused final append keeps the actual ledger refusal on stderr',
              'NOT logged' in result.stderr and 'busy' in result.stderr
              and 'ledger-writer.lock' in result.stderr, result.stderr)
        check('refused final append reports the preserved run exit',
              'run exit=17 recorded' in result.stderr, result.stderr)
        check('the run summary still carries the real exit',
              'exit=17' in result.stdout, result.stdout)
        check('refused final append leaves the journal byte-identical',
              ledger(root).read_bytes() == before)
        text = report.read_text()
        check('report retains the real run exit',
              'exit=17' in text, text)
        check('report includes the actual ledger refusal',
              '!! post-run ledger append refused' in text
              and 'run exit=17 recorded' in text and 'NOT logged' in text, text)
        check('no automatic verify runs from a refused append',
              'UNEXPECTED: cmd_verify ran' not in result.stderr, result.stderr)
    finally:
        holder.wait()
        ready.unlink()

    root = make_project('exit0-held', [b'{"event":"run_start","worker":"old"}'])
    report = root / 'coord' / 'reports' / 't0.md'
    report.write_text('## run 2026-12-05T00:00:00+00:00 — worker=mock agent=mock exit=0 duration=1s\n')
    before = ledger(root).read_bytes()
    holder, ready = hold_lease(root, 3.0)
    try:
        result = driver.run_tail(root, 't0', 'mock', 'mock', 0, report, wait=1)
        check('exit 0 with a refused final append returns the distinct bookkeeping status',
              result.returncode == 2, f'{result.returncode} {result.stderr}')
        check('successful run keeps the real exit 0 in the report',
              'exit=0' in report.read_text(), report.read_text())
        check('successful run refusal says NOT logged with the real exit',
              'NOT logged' in result.stderr and 'run exit=0 recorded' in result.stderr,
              result.stderr)
        check('refused append for a successful run leaves the journal byte-identical',
              ledger(root).read_bytes() == before)
        check('no automatic verify runs from a refused append (exit 0)',
              'UNEXPECTED: cmd_verify ran' not in result.stderr, result.stderr)
    finally:
        holder.wait()
        ready.unlink()

    root = make_project('exit17-free', [b'{"event":"run_start","worker":"old"}'])
    report = root / 'coord' / 'reports' / 't17f.md'
    report.write_text('## run 2026-12-05T00:00:00+00:00 — worker=mock agent=mock exit=17 duration=1s\n')
    result = driver.run_tail(root, 't17f', 'mock', 'mock', 17, report, wait=5)
    check('exit 17 with a logged final append still returns 17',
          result.returncode == 17, f'{result.returncode} {result.stderr}')
    rows = rows_of(root)
    check('logged run row records the real exit',
          len(rows) == 2 and rows[1].get('event') == 'run'
          and rows[1].get('exit') == 17 and rows[1].get('worker') == 'mock', rows)
    check('logged control keeps the report free of NOT-logged noise',
          'NOT logged' not in report.read_text(), report.read_text())


def main():
    global TASK_TMP
    if shutil.which('flock') is None:
        raise AssertionError('flock(1) is required for the ledger writer lease')
    if shutil.which('git') is None:
        raise AssertionError('git is required for the merge-hook fixtures')
    TASK_TMP = Path(tempfile.mkdtemp(prefix='unio-ledger-writers-'))
    os.environ['TMPDIR'] = str(TASK_TMP)  # TASK-local TMPDIR for every child
    try:
        driver = Driver(TASK_TMP)
        engine_append_cases(driver)
        refusal_cases(driver)
        unsafe_path_cases(driver)
        lease_privacy_cases(driver)
        wait_bound_cases(driver)
        inode_independence_cases(driver)
        contention_cases(driver)
        hook_cases(driver)
        hook_refusal_cases(driver)
        legacy_hook_cases(driver)
        held_legacy_lease_cases(driver)
        post_run_exit_cases(driver)
    finally:
        shutil.rmtree(TASK_TMP, ignore_errors=True)
    print(f'unio-ledger-writers: {checks} checks passed')


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
# Unio — Copyright (C) 2026 Daniel Mitev
# Public attribution: Daniel Mevit (@danielmevit)
# Original project: https://github.com/danielmevit/unio
# SPDX-License-Identifier: AGPL-3.0-only
# See LICENSE and NOTICE for attribution and warranty terms.
"""Real-process tests for the Rust worker-supervisor pilot.

Exercises the crate's synthetic scenarios as real local child processes,
records a before/after comparison against equivalent local subprocess
observations, and proves the installed CLI wiring with one isolated Unio
install. Synthetic local cases only: no provider, no model, no work result.
The Cargo build target stays outside the source tree in a per-run scratch
directory. No global speed gain is asserted; wall times are measured
evidence with local scope only.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

source = Path(__file__).resolve().parent.parent
crate = source / 'rust' / 'worker-supervisor'
scenarios = ('fast-success', 'fast-failure', 'nested', 'missing-exit-evidence')

checks = 0
def check(label, condition=True):
    global checks
    assert condition, label
    checks += 1
    print('  supervisor: ' + label, flush=True)

def run(cmd, cwd=None, env=None, timeout=120):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True,
                          text=True, timeout=timeout)

wall_started = time.monotonic()
with tempfile.TemporaryDirectory(prefix='unio-rust-supervisor-') as scratch_name:
    scratch = Path(scratch_name)
    target = scratch / 'target'  # build output outside the source tree
    build = run(['cargo', 'build', '--release', '--target-dir', str(target)], cwd=crate)
    check('cargo build (release, scratch target dir) succeeds', build.returncode == 0)
    helper = (target / 'release' / 'unio-worker-supervisor').resolve()
    check('built helper exists and is executable', helper.is_file() and os.access(helper, os.X_OK))

    # --- direct scenario runs: real child processes ----------------------
    p = run([str(helper), 'fast-success'])
    check('fast-success: helper exit 0', p.returncode == 0)
    obs = json.loads(p.stdout)
    check('fast-success: exact child exit evidence code 0',
          obs['exit'] == {'kind': 'code', 'code': 0})
    check('fast-success: launch success, legitimate fast exit observed',
          obs['launch'] == 'success' and obs['state'] == 'observed-exit')

    p = run([str(helper), 'fast-failure'])
    check('fast-failure: helper preserves the exact nonzero child exit 3',
          p.returncode == 3)
    obs = json.loads(p.stdout)
    check('fast-failure: evidence keeps the exact code 3',
          obs['exit'] == {'kind': 'code', 'code': 3} and obs['state'] == 'observed-exit')

    t0 = time.monotonic()
    p = run([str(helper), 'nested'])
    nested_wall = time.monotonic() - t0
    check('nested: helper exit 0', p.returncode == 0)
    obs = json.loads(p.stdout)
    check('nested: direct owned child exit code 0 observed',
          obs['exit'] == {'kind': 'code', 'code': 0})
    desc = obs['descendant']
    check('nested: descendant launch success', desc['launch'] == 'success')
    check('nested: descendant bounded kill of the owned fixture (SIGKILL evidence, no fabricated status)',
          desc['state'] == 'killed-after-deadline'
          and desc['exit'] == {'kind': 'signal', 'signal': 9}
          and desc['cleanup'] == {'killed_owned_child': True})
    check('nested: bounded runtime (small deadline, not the 30s fixture budget)',
          nested_wall < 15)

    t0 = time.monotonic()
    p = run([str(helper), 'missing-exit-evidence'])
    missing_wall = time.monotonic() - t0
    check('missing-exit-evidence: distinct explicit exit 4', p.returncode == 4)
    obs = json.loads(p.stdout)
    check('missing-exit-evidence: exit is null (never fabricated)',
          obs['exit'] is None and obs['state'] == 'no-exit-evidence')
    check('missing-exit-evidence: cleanup killed and reaped only the owned child',
          obs['cleanup']['killed_owned_child'] is True
          and obs['cleanup']['reap_exit'] == {'kind': 'signal', 'signal': 9})
    check('missing-exit-evidence: bounded runtime', missing_wall < 15)

    p = run([str(helper), 'not-a-scenario'])
    check('helper refuses unknown scenario (exit 2, no JSON on stdout)',
          p.returncode == 2 and p.stdout.strip() == '')
    p = run([str(helper)])
    check('helper refuses empty arguments (exit 2)', p.returncode == 2)

    # --- before/after comparison ----------------------------------------
    # BEFORE (baseline): the same synthetic fixtures launched and waited by
    # equivalent local subprocess calls, as authorized mock runtime
    # observations. AFTER: the Rust supervisor scenario. Observable contract
    # compared; wall time recorded as measured evidence. No global speed
    # claim is made or asserted.
    before, after = {}, {}
    for name, code in (('fast-success', 0), ('fast-failure', 3)):
        t0 = time.monotonic()
        b = run([str(helper), '--child', name])
        before[name] = (time.monotonic() - t0, b.returncode)
        check('baseline subprocess %s: exit %d matches the fixture contract'
              % (name, code), b.returncode == code)
    for name in ('fast-success', 'fast-failure'):
        t0 = time.monotonic()
        p = run([str(helper), name])
        after[name] = (time.monotonic() - t0, p.returncode)
    print('  before/after (one run each; local measured evidence only, no speed claim):')
    for name in ('fast-success', 'fast-failure'):
        b_ms, b_code = before[name][0] * 1000, before[name][1]
        a_ms, a_code = after[name][0] * 1000, after[name][1]
        print('    %s: before %.1f ms (exit %d) -> after %.1f ms (exit %d)'
              % (name, b_ms, b_code, a_ms, a_code))
        check('%s: observable exit contract unchanged (before == after)' % name,
              b_code == a_code)

    # --- installed CLI wiring (isolated install, no system tool touched) --
    env = dict(os.environ,
               UNIO_BIN_DIR=str(scratch / 'bin'),
               UNIO_CONF_DIR=str(scratch / 'conf'),
               UNIO_COMPLETION_DIR=str(scratch / 'completion'))
    install = run(['bash', str(source / 'unio-install.sh')], env=env)
    check('isolated unio install succeeds', install.returncode == 0)
    unio = str(scratch / 'bin' / 'unio')
    cwd = str(scratch)  # not a Unio project: proves independence of admission

    p = run([unio, 'supervisor', 'pilot', str(helper), 'fast-success'], cwd=cwd, env=env)
    check('installed CLI: unio supervisor pilot fast-success exit 0', p.returncode == 0)
    obs = json.loads(p.stdout)
    check('installed CLI: observation JSON passes through unchanged',
          obs['scenario'] == 'fast-success'
          and obs['exit'] == {'kind': 'code', 'code': 0})
    p = run([unio, 'supervisor', 'pilot', str(helper), 'fast-failure'], cwd=cwd, env=env)
    check('installed CLI preserves the helper exit (3)', p.returncode == 3)
    p = run([unio, 'supervisor', 'pilot', str(helper), 'nested'], cwd=cwd, env=env)
    check('installed CLI nested scenario exit 0', p.returncode == 0)
    p = run([unio, 'supervisor', 'pilot', str(helper), 'missing-exit-evidence'],
            cwd=cwd, env=env)
    check('installed CLI preserves the distinct no-evidence exit (4)', p.returncode == 4)
    check('pilot creates no native work result (no coord/ under cwd)',
          not (scratch / 'coord').exists())
    p = run([unio, 'help'], cwd=cwd, env=env)
    check('help stays available and documents the pilot compactly',
          p.returncode == 0 and 'unio supervisor pilot' in p.stdout)

    p = run([unio, 'supervisor', 'pilot', 'relative/path', 'fast-success'], cwd=cwd, env=env)
    check('CLI refuses relative helper path (exit 2, clear message)',
          p.returncode == 2 and 'absolute' in p.stderr)
    p = run([unio, 'supervisor', 'pilot', str(scratch / 'no-such-binary'), 'fast-success'],
            cwd=cwd, env=env)
    check('CLI refuses missing helper (exit 2, clear message)',
          p.returncode == 2 and 'missing' in p.stderr)
    noexec = scratch / 'not-executable'
    noexec.write_text('#!/bin/sh\nexit 0\n')
    p = run([unio, 'supervisor', 'pilot', str(noexec), 'fast-success'], cwd=cwd, env=env)
    check('CLI refuses non-executable helper (exit 2, clear message)',
          p.returncode == 2 and 'executable' in p.stderr)
    p = run([unio, 'supervisor', 'pilot', str(helper), 'nonsense--name'], cwd=cwd, env=env)
    check('CLI refuses malformed scenario (exit 2, clear message)',
          p.returncode == 2 and 'scenario' in p.stderr)
    p = run([unio, 'supervisor'], cwd=cwd, env=env)
    check('CLI refuses bare supervisor (exit 2)', p.returncode == 2)
    p = run([unio, 'supervisor', 'pilot'], cwd=cwd, env=env)
    check('CLI refuses bare pilot (exit 2)', p.returncode == 2)
    p = run([unio, 'supervisor', 'other', str(helper), 'fast-success'], cwd=cwd, env=env)
    check('CLI refuses unknown subcommand (exit 2)', p.returncode == 2)
    p = run([unio, 'supervisor', 'pilot', str(helper), 'fast-success', 'extra'],
            cwd=cwd, env=env)
    check('CLI refuses extra arguments (exit 2)', p.returncode == 2)

wall = time.monotonic() - wall_started
print('supervisor pilot: %d checks passed in %.1fs (real local processes; no provider call)'
      % (checks, wall))

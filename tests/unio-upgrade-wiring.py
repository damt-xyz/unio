#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Generated upgrade wiring: embed helper, dispatch, awareness, work lock.

Everything runs on synthetic copies: the embed helper regenerates a private
copy of the real installer inside a temp root whose paths contain spaces,
driven by two fake sibling modules (never the real upgrade helpers), and the
generated installer is installed into a private fake HOME and shellchecked
like the quality gate. The fake CLI module only prints the wiring it
received — including a notice that, like the real helper's, goes only to
stderr. A synthetic project with a mock provider then proves the shared
maintenance lock: real-work commands hold a nonblocking SHARED flock on
$CONF_DIR/.unio-maintenance.lock (an external EXCLUSIVE holder is refused
at once and no provider starts, a concurrent reader never blocks work, and
the lock stays held for a background run's whole lifetime), unsafe lock
paths refuse, and read-only commands never touch the lock. Every holder a
test starts — lock holder, foreground run, detached background session —
is reaped as a whole process group and the lock is proven free afterwards,
so no child is left behind. The save guard is regression-tested with and
without contention: `unio save usage --json` and every other non-continue
save subcommand pass through with explicit success (never a silent set -e
kill) while `save continue` alone takes the lock. No network, no global
destination, no real upgrade, no rollback, no release.
"""
import os
import pty
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]

STUB_CLI = '''#!/usr/bin/env python3
"""Fake upgrade CLI for wiring tests; prints the wiring it received."""
import argparse
import sys


def main():
    parser = argparse.ArgumentParser(prog='unio upgrade')
    parser.add_argument('--conf', required=True)
    parser.add_argument('--bin', required=True)
    parser.add_argument('--completion', required=True)
    parser.add_argument('--current', required=True)
    parser.add_argument('--root')
    parser.add_argument('command', choices=['upgrade', 'rollback', 'notice'])
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if args.command == 'notice':
        # Like the real helper: the available-version notice is printed
        # ONLY to stderr, so the wiring must pass stderr through.
        print('upgrade-notice current=%s' % args.current, file=sys.stderr)
        return 0
    print('fake-upgrade command=%s check=%s conf=%s bin=%s completion=%s current=%s root=%s'
          % (args.command, args.check, args.conf, args.bin, args.completion,
             args.current, args.root))
    return 0


if __name__ == '__main__':
    sys.exit(main())
'''

STUB_FILES = '''"""Fake upgrade transaction module for wiring tests."""
import pathlib
from typing import Optional


def upgrade(installer: pathlib.Path, *, conf: pathlib.Path, binary: pathlib.Path,
            completion: pathlib.Path, current: str, target: str,
            root: Optional[pathlib.Path]) -> str:
    raise RuntimeError('fake upgrade refuses: test stub')


def rollback(*, conf: pathlib.Path, binary: pathlib.Path, completion: pathlib.Path,
             current: str, root: Optional[pathlib.Path]) -> str:
    raise RuntimeError('fake rollback refuses: test stub')
'''

REGION_NAMES = ('EMBEDDED UPGRADE', 'EMBEDDED UPGRADE WIRING',
                'EMBEDDED UPGRADE WORK LOCK', 'EMBEDDED UPGRADE AWARENESS',
                'EMBEDDED UPGRADE DISPATCH',
                'EMBEDDED UPGRADE COMPLETION CMDS',
                'EMBEDDED UPGRADE COMPLETION OPTIONS')
DISPATCH_ARM = '  rollback) shift; cmd_rollback "$@";;\n'
UPDATE_ARM = '  update)   shift; cmd_update "$@";;\n'
UPDATE_CLIS_ANCHOR = '  unio update clis [--check] [--json] [agents...]\n'
HELP_FIRST_LINE = '  unio upgrade [--check]\n'
HELP_BLOCK = ('  unio upgrade [--check]\n'
              '                                     self-update the unio CLI: explicit,\n'
              '                                     never automatic; --check is read-only\n'
              '  unio rollback\n'
              '                                     restore the previously installed release\n')
MAINTENANCE_LOCK = '.unio-maintenance.lock'
CONTENTION = ('an upgrade or rollback is in progress; no work was started')
UNSAFE_LOCK = 'refusing unsafe maintenance lock path'


def run(argv, timeout=300, **kwargs):
    return subprocess.run(argv, capture_output=True, text=True,
                          timeout=timeout, **kwargs)


def run_tty(argv, env, cwd, timeout=90, stderr_path=None):
    """Run on a pty; stderr joins the pty unless stderr_path names a file."""
    master, slave = pty.openpty()
    try:
        if stderr_path is None:
            proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave,
                                    env=env, cwd=str(cwd), close_fds=True)
        else:
            with open(stderr_path, 'wb') as sink:
                proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=sink,
                                        env=env, cwd=str(cwd), close_fds=True)
    finally:
        os.close(slave)
    chunks = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ready, _, _ = select.select([master], [], [], 0.5)
        if not ready:
            if proc.poll() is not None:
                break
            continue
        try:
            data = os.read(master, 65536)
        except OSError:
            break
        if not data:
            break
        chunks.append(data)
    os.close(master)
    return proc.poll(), b''.join(chunks).decode('utf-8', 'replace')


def enclosing_project(path):
    """Nearest enclosing coord+wt project directory, or '' (find_root's fact)."""
    current = Path(path).resolve()
    while str(current) != os.sep:
        if (current / 'coord').is_dir() and (current / 'wt').is_dir():
            return str(current)
        current = current.parent
    return ''


def main():
    with tempfile.TemporaryDirectory(prefix='unio upgrade wiring ') as directory:
        base = Path(directory)
        work = base / 'work tree with spaces'
        (work / 'tools' / 'runtime').mkdir(parents=True)
        installer = work / 'unio-install.sh'
        installer.write_bytes((SOURCE / 'unio-install.sh').read_bytes())
        generator = work / 'tools' / 'embed-upgrade.py'
        generator.write_bytes((SOURCE / 'tools' / 'embed-upgrade.py').read_bytes())
        cli_stub = work / 'tools' / 'runtime' / 'unio_upgrade.py'
        files_stub = work / 'tools' / 'runtime' / 'unio_upgrade_files.py'
        cli_stub.write_text(STUB_CLI)
        files_stub.write_text(STUB_FILES)
        embed = [sys.executable, '-B', str(generator)]

        # Generation: repeatable, idempotent, self-verifying.
        first = run(embed)
        assert first.returncode == 0, first.stderr
        generated = installer.read_bytes()
        assert run(embed).returncode == 0
        assert installer.read_bytes() == generated, 'regeneration must be idempotent'
        checked = run(embed + ['--check'])
        assert checked.returncode == 0, checked.stderr
        assert 'byte-identical' in checked.stdout, checked.stdout
        text = generated.decode('utf-8')
        for name in REGION_NAMES:
            assert text.count('# BEGIN ' + name + '\n') == 1, name
            assert text.count('# END ' + name + '\n') == 1, name
        assert text.count(HELP_FIRST_LINE) == 1
        assert 'cmds="$cmds upgrade rollback"' in text
        assert MAINTENANCE_LOCK in text and 'flock -s -n 8' in text
        # The guard runs in the real shell dispatch, before the case arms.
        assert text.index('unio_work_guard "$@"\n') < text.index('case "${1:-help}" in\n')
        # The notice passes stderr through only while stderr is a tty.
        assert '[ -t 2 ]; then' in text
        assert 'notice 2>/dev/null || true' in text
        assert run(['bash', '-n', str(installer)]).returncode == 0

        def heals(tampered, expected):
            installer.write_text(tampered)
            failed = run(embed + ['--check'])
            assert failed.returncode != 0, 'stale installer must fail --check'
            assert expected in failed.stderr, failed.stderr
            assert run(embed).returncode == 0, failed.stderr
            assert installer.read_bytes() == generated, \
                'run mode must restore the canonical installer'

        # --check detects a stale embedded helper and a stale shell dispatch.
        heals(text.replace('fake upgrade refuses: test stub', 'tampered helper'),
              'EMBEDDED UPGRADE: stale')
        heals(text.replace(DISPATCH_ARM, ''), 'EMBEDDED UPGRADE DISPATCH: stale')
        heals(text.replace('  unio_upgrade_notice || true\n', ''),
              'EMBEDDED UPGRADE AWARENESS: stale')
        missing_wiring = re.sub(r'# BEGIN EMBEDDED UPGRADE WIRING\n.*?'
                                r'# END EMBEDDED UPGRADE WIRING\n', '', text,
                                count=1, flags=re.S)
        assert missing_wiring != text
        heals(missing_wiring, 'EMBEDDED UPGRADE WIRING: missing')
        # The help lines carry no markers (they print from the help heredoc):
        # a partial edit is detected and run mode restores a passing state.
        installer.write_text(text.replace(HELP_FIRST_LINE, '', 1))
        failed = run(embed + ['--check'])
        assert failed.returncode != 0, 'a partial help edit must fail --check'
        assert 'UPGRADE HELP: missing' in failed.stderr, failed.stderr
        assert run(embed).returncode == 0
        assert run(embed + ['--check']).returncode == 0
        installer.write_bytes(generated)

        # --check also names regions whose content is intact but which sit
        # in the wrong place, and duplicated regions. Run mode moves a
        # misplaced region back to its anchor, and refuses to guess between
        # two copies of a marked region.
        wiring_block = re.search(r'# BEGIN EMBEDDED UPGRADE WIRING\n.*?'
                                 r'# END EMBEDDED UPGRADE WIRING\n', text,
                                 flags=re.S).group(0)
        moved = (text.replace(wiring_block, '', 1).replace(
            '# BEGIN EMBEDDED UPGRADE COMPLETION CMDS\n',
            wiring_block + '# BEGIN EMBEDDED UPGRADE COMPLETION CMDS\n', 1))
        assert moved != text
        heals(moved, 'EMBEDDED UPGRADE WIRING: misplaced')
        heals(text.replace(HELP_BLOCK, '', 1).replace(
                  UPDATE_CLIS_ANCHOR, UPDATE_CLIS_ANCHOR + HELP_BLOCK, 1),
              'UPGRADE HELP: misplaced')
        heals(text.replace(HELP_BLOCK, HELP_BLOCK * 2, 1),
              'UPGRADE HELP: duplicate')
        duplicated = text.replace(wiring_block, wiring_block * 2, 1)
        installer.write_text(duplicated)
        failed = run(embed + ['--check'])
        assert failed.returncode != 0, 'a duplicated region must fail --check'
        assert 'duplicate' in failed.stderr, failed.stderr
        refused = run(embed)
        assert refused.returncode != 0, 'run mode must refuse a duplicated region'
        assert installer.read_bytes() == duplicated.encode('utf-8'), \
            'a refused generation must not write'
        installer.write_text(text)

        # An ambiguous anchor fails loudly and writes nothing.
        no_dispatch = re.sub(r'# BEGIN EMBEDDED UPGRADE DISPATCH\n.*?'
                             r'# END EMBEDDED UPGRADE DISPATCH\n', '', text,
                             count=1, flags=re.S)
        assert no_dispatch != text
        installer.write_text(no_dispatch.replace(UPDATE_ARM, UPDATE_ARM * 2, 1))
        before = installer.read_bytes()
        ambiguous = run(embed)
        assert ambiguous.returncode != 0, 'ambiguous anchor must fail'
        assert 'ambiguous' in ambiguous.stderr, ambiguous.stderr
        assert installer.read_bytes() == before, 'a failed generation must not write'

        # A tree without the sibling source modules refuses to generate.
        cli_stub.unlink()
        refused = run(embed + ['--check'])
        assert refused.returncode != 0, 'missing source modules must fail --check'
        assert 'unio_upgrade.py' in refused.stderr, refused.stderr
        assert installer.read_bytes() == before, 'refusal must not write'
        cli_stub.write_text(STUB_CLI)
        installer.write_bytes(generated)

        # Install the generated build into a private fake HOME with spaces.
        home = base / 'fake home with spaces'
        bin_dir = base / 'bin dir'
        conf = base / 'conf dir'
        completion_dir = home / '.local' / 'share' / 'bash-completion' / 'completions'
        completion_dir.mkdir(parents=True)
        env = {key: value for key, value in os.environ.items()
               if not key.startswith('UNIO_')}
        env.update(HOME=str(home), UNIO_BIN_DIR=str(bin_dir),
                   UNIO_CONF_DIR=str(conf), UNIO_COMPLETION_DIR=str(completion_dir))
        installed = run(['bash', str(installer)], env=env, cwd=str(base))
        assert installed.returncode == 0, installed.stderr
        assert 'Unio installed' in installed.stdout, installed.stdout
        assert (conf / 'lib' / 'unio_upgrade.py').read_bytes() == cli_stub.read_bytes()
        assert (conf / 'lib' / 'unio_upgrade_files.py').read_bytes() == files_stub.read_bytes()
        unio = bin_dir / 'unio'
        version = re.search(r'UNIO_VERSION="([^"]+)"', text).group(1)
        default_completion = 'completion=%s/unio' % completion_dir
        # The generated engine must stay shellcheck-clean, as the quality
        # gate requires of an installed engine.
        assert shutil.which('shellcheck'), 'shellcheck is required (quality gate dependency)'
        linted = run(['shellcheck', '-S', 'warning', str(unio)], timeout=300)
        assert linted.returncode == 0, linted.stdout + linted.stderr

        def unio_call(*args, cwd=base, extra=None, tty=False, stderr_path=None):
            call_env = dict(env)
            call_env.update(extra or {})
            argv = [str(unio)] + list(args)
            if tty:
                return run_tty(argv, call_env, cwd, stderr_path=stderr_path)
            return run(argv, env=call_env, cwd=str(cwd))

        # Command wiring: exact flags, real paths, find_root's project fact.
        done = unio_call('upgrade', '--check')
        assert done.returncode == 0, done.stderr
        assert 'fake-upgrade command=upgrade check=True' in done.stdout, done.stdout
        assert 'conf=%s' % conf in done.stdout, done.stdout
        assert 'bin=%s' % unio in done.stdout, done.stdout
        assert default_completion in done.stdout, done.stdout
        assert 'current=%s' % version in done.stdout, done.stdout
        assert done.stdout.rstrip().split('root=')[-1] == enclosing_project(base), \
            done.stdout
        done = unio_call('upgrade')
        assert 'command=upgrade check=False' in done.stdout, done.stdout
        done = unio_call('rollback')
        assert done.returncode == 0, done.stderr
        assert 'command=rollback check=False' in done.stdout, done.stdout
        # A symlinked invocation still reports the actual running executable.
        link = base / 'link dir' / 'unio'
        link.parent.mkdir()
        link.symlink_to(unio)
        done = run([str(link), 'upgrade', '--check'], env=env, cwd=str(base))
        assert 'bin=%s' % unio in done.stdout, done.stdout
        # Inside a synthetic project the optional root is passed through.
        project = base / 'project area'
        (project / 'coord').mkdir(parents=True)
        (project / 'wt').mkdir()
        done = unio_call('upgrade', '--check', cwd=project)
        assert done.stdout.rstrip().split('root=')[-1] == str(project), done.stdout
        # An overridden completion file wins over the default location.
        override = base / 'alt completion dir' / 'unio'
        done = unio_call('upgrade', '--check',
                         extra={'UNIO_COMPLETION_FILE': str(override)})
        assert 'completion=%s' % override in done.stdout, done.stdout
        # --help shows the real public usage in bash — never the helper's
        # private flags or its internal notice arm.
        for command, usage_line in (('upgrade', 'usage: unio upgrade [--check]'),
                                    ('rollback', 'usage: unio rollback')):
            for help_flag in ('--help', '-h'):
                done = unio_call(command, help_flag)
                assert done.returncode == 0, done.stderr
                assert usage_line in done.stdout, done.stdout
                for private in ('--conf', '--bin', '--completion', '--root',
                                'notice'):
                    assert private not in done.stdout, (private, done.stdout)
                assert 'fake-upgrade' not in done.stdout, done.stdout
        # Anything else is still a short usage error.
        done = unio_call('upgrade', '--bogus')
        assert done.returncode == 2 and 'usage: unio upgrade' in done.stderr, done.stdout
        assert 'fake-upgrade' not in done.stdout, done.stdout
        done = unio_call('rollback', '--check')
        assert done.returncode == 2 and 'usage: unio rollback' in done.stderr, done.stdout
        # A missing helper is refused with a short operator message, not a crash.
        helper = conf / 'lib' / 'unio_upgrade.py'
        hidden = helper.with_name('unio_upgrade.py.hidden')
        helper.rename(hidden)
        done = unio_call('upgrade', '--check')
        assert done.returncode == 2 and 'helper missing' in done.stderr, done.stdout
        # The public usage texts are plain bash and need no helper at all.
        done = unio_call('upgrade', '--help')
        assert done.returncode == 0, done.stderr
        assert 'usage: unio upgrade [--check]' in done.stdout, done.stdout
        done = unio_call('rollback', '--help')
        assert done.returncode == 0, done.stderr
        assert 'usage: unio rollback' in done.stdout, done.stdout
        hidden.rename(helper)

        # Notice gate: interactive tty only, silent in scripts, no effect on
        # the existing CLI-updates awareness line.
        done = unio_call()
        assert done.returncode == 0, done.stderr
        assert 'upgrade-notice' not in done.stdout and 'upgrade-notice' not in done.stderr, \
            done.stdout + done.stderr
        assert len([line for line in done.stdout.splitlines()
                    if line.startswith('cli-updates:')]) == 1, done.stdout
        cli_updates_helper = conf / 'lib' / 'cli-updates.py'
        stashed = conf / 'lib' / 'cli-updates.py.hidden'
        cli_updates_helper.rename(stashed)
        try:
            # The stub's notice goes only to stderr, like the real helper:
            # on a real tty (stdin/stdout/stderr all the pty) it must be
            # passed through and actually visible.
            code, merged = unio_call('help', tty=True)
            assert code == 0, merged
            assert 'upgrade-notice current=%s' % version in merged, merged
            code, merged = unio_call('help', tty=True,
                                     extra={'UNIO_CLI_UPDATES_OFF': '1'})
            assert code == 0, merged
            assert 'upgrade-notice' not in merged, merged
            assert 'cli-updates:' not in merged, merged
            # stderr not a tty (stdin/stdout still the pty): the notice
            # stays silenced exactly as before, switches retained.
            err_sink = base / 'notice stderr.log'
            code, merged = unio_call('help', tty=True, stderr_path=err_sink)
            assert code == 0, merged
            assert 'upgrade-notice' not in merged, merged
            assert 'upgrade-notice' not in err_sink.read_text(), \
                err_sink.read_text()
        finally:
            stashed.rename(cli_updates_helper)

        # Compatibility: help, version, unknown commands and the update arm.
        done = unio_call('help')
        assert done.returncode == 0, done.stderr
        assert 'unio update clis [--check] [--json] [agents...]' in done.stdout
        assert 'unio upgrade [--check]' in done.stdout
        assert 'unio rollback' in done.stdout
        done = unio_call('version')
        assert done.returncode == 0 and version in done.stdout, done.stdout
        done = unio_call('bogus')
        assert done.returncode != 0 and "unknown command 'bogus'" in done.stderr
        done = unio_call('update')
        assert done.returncode == 2 and 'usage: unio update clis' in done.stderr

        # Completion: upgrade and rollback complete with their options.
        completion = (completion_dir / 'unio').read_text()
        assert 'cmds="$cmds upgrade rollback"' in completion
        script = f'''
source "{completion_dir / 'unio'}"
COMP_WORDS=(unio "") COMP_CWORD=1
_unio
echo "TOP: ${{COMPREPLY[*]}}"
COMP_WORDS=(unio upgr) COMP_CWORD=1
_unio
echo "PREFIX: ${{COMPREPLY[*]}}"
COMP_WORDS=(unio upgrade "") COMP_CWORD=2
_unio
echo "UPGRADE: ${{COMPREPLY[*]}}"
COMP_WORDS=(unio rollback "") COMP_CWORD=2
_unio
echo "ROLLBACK: ${{COMPREPLY[*]}}"
'''
        completed = run(['bash', '-euo', 'pipefail', '-c', script], env=env, cwd=str(base))
        assert completed.returncode == 0, completed.stderr
        lines = completed.stdout.splitlines()
        assert 'upgrade' in lines[0].split()[1:] and 'rollback' in lines[0].split()[1:], lines
        assert lines[1] == 'PREFIX: upgrade', lines
        assert lines[2] == 'UPGRADE: --check --help', lines
        assert lines[3] == 'ROLLBACK: --help', lines

        # Shared maintenance lock: a synthetic project with a mock provider
        # proves the guard on the real shell dispatch.
        assert shutil.which('flock'), 'the lock checks need flock'
        lock = conf / MAINTENANCE_LOCK
        project = base / 'lock project area'
        repo = project / 'repo'
        repo.mkdir(parents=True)
        work_env = dict(env)
        work_env.update(UNIO_AUTO_VERIFY='0', UNIO_AUTO_OFF='0', UNIO_AUTO_SYNC='0',
                        UNIO_TIMEOUT='30', GIT_AUTHOR_NAME='mock', GIT_COMMITTER_NAME='mock',
                        GIT_AUTHOR_EMAIL='mock@example.invalid',
                        GIT_COMMITTER_EMAIL='mock@example.invalid')

        def git_project(*args):
            subprocess.run(['git', *args], cwd=repo, env=work_env, check=True,
                           capture_output=True)

        def work_call(*args, timeout=120):
            return run([str(unio), *args], env=work_env, cwd=str(repo), timeout=timeout)

        def kill_group(pgid):
            """SIGKILL a whole process group; a group that already ended
            is not an error (children inherit the locked fd, so a parent-
            only kill would leave the lock held and a child behind)."""
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

        def stop_work(proc):
            """Reap a work process's whole group and drain its output."""
            try:
                pgid = os.getpgid(proc.pid)
            except (ProcessLookupError, PermissionError):
                pgid = proc.pid
            kill_group(pgid)
            try:
                return proc.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                return '', ''

        def holding(mode, seconds=60):
            """A background process holding the lock in `mode`; returns it."""
            holder = subprocess.Popen(['flock', mode, str(lock), 'sleep', str(seconds)],
                                      start_new_session=True)
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    # An exclusive probe is refused while any holder is active.
                    if run(['flock', '-e', '-n', str(lock), 'true']).returncode != 0:
                        break
                    time.sleep(0.05)
                else:
                    raise AssertionError('holder never took the %s lock' % mode)
            except BaseException:
                release(holder)
                raise
            return holder

        def release(holder):
            """Kill the holder's whole group (sleep children inherit the
            locked fd) and wait until the lock is provably free."""
            try:
                os.killpg(os.getpgid(holder.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            holder.wait()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if run(['flock', '-e', '-n', str(lock), 'true']).returncode == 0:
                    return
                time.sleep(0.05)
            raise AssertionError('the lock never freed')

        git_project('init', '-q', '-b', 'main')
        (repo / 'tracked').write_text('base\n')
        git_project('add', 'tracked')
        git_project('commit', '-qm', 'base')
        inited = work_call('init', 'mock-worker', 'mock-again')
        assert inited.returncode == 0, inited.stderr
        coord = repo.parent / 'coord'
        for worker in ('mock-worker', 'mock-again'):
            (coord / 'tasks' / (worker + '.md')).write_text(
                '# Maintenance lock fixture\n')
        calls = base / 'provider calls.log'
        provider = base / 'lock provider.py'
        provider.write_text(
            'from pathlib import Path\n'
            'import time\n'
            'Path(%r).open("a").write("called\\n")\n'
            'print("provider-only")\n'
            'time.sleep(5)\n'
            'raise SystemExit(23)\n' % str(calls))
        (conf / 'agents.conf').write_text(
            'mock=python3 -B %s\n' % shlex.quote(str(provider)))
        resumed = work_call('resume')
        assert resumed.returncode == 0, resumed.stderr
        assert not lock.exists(), 'setup must not touch the maintenance lock'
        done = work_call('version')
        assert done.returncode == 0 and version in done.stdout, done.stderr
        assert not lock.exists(), 'read-only commands must not touch the lock'

        # Save guard regression (UPGRADE-SAVE-GUARD): every non-continue
        # save subcommand is an explicit pass-through success — the guard
        # must never kill a normal save command under set -e. `usage` is
        # the reported casualty; `create` is another non-continue action.
        for argv, wanted in ((['save', 'usage', '--json'], '"active_saves"'),
                             (['save', 'usage'], 'Save usage:'),
                             (['save', 'create', 'mock-worker', 'mock-worker'],
                              'saved ')):
            done = work_call(*argv, timeout=60)
            assert done.returncode == 0, (argv, done.stdout, done.stderr)
            assert wanted in done.stdout, (argv, done.stdout)
        assert not lock.exists(), \
            'non-continue save commands must not touch the lock'

        # Unsafe lock paths (symlink, nonregular) refuse before any work.
        lock.symlink_to(base / 'missing lock target')
        refused = work_call('run', 'mock-worker', 'mock-worker')
        assert refused.returncode == 1 and UNSAFE_LOCK in refused.stderr, refused.stderr
        lock.unlink()
        lock.mkdir()
        refused = work_call('run', 'mock-worker', 'mock-worker')
        assert refused.returncode == 1 and UNSAFE_LOCK in refused.stderr, refused.stderr
        done = work_call('version')
        assert done.returncode == 0 and version in done.stdout, done.stderr
        lock.rmdir()

        # EXCLUSIVE held: every real-work command refuses at once, no
        # provider starts, and read-only commands are unaffected.
        holder = holding('-e')
        try:
            started = time.monotonic()
            for argv in (['run', 'mock-worker', 'mock-worker'],
                         ['run', '-b', 'mock-worker', 'mock-worker'],
                         ['race', 'mock-worker', 'mock-worker', 'mock-worker'],
                         ['sabotage'],
                         ['review', 'mock-worker'],
                         ['review-set'],
                         ['dispatch'],
                         ['smoke'],
                         ['save', 'continue', 's1', 'mock-worker', 'mock-worker'],
                         ['lead-session', 'run'],
                         ['lead-session', 'start'],
                         ['lead-session', 'recover'],
                         ['_continue-run', 's1', 'mock-worker', 'claim']):
                refused = work_call(*argv, timeout=30)
                assert refused.returncode == 1, (argv, refused.stdout, refused.stderr)
                assert CONTENTION in refused.stderr, (argv, refused.stderr)
            assert time.monotonic() - started < 25, 'refusal must be nonblocking'
            assert not calls.exists(), 'no provider may start on contention'
            # Non-continue save subcommands pass through with explicit
            # success even under contention: they never take the lock, so
            # an in-flight upgrade cannot block them and cannot be blocked
            # by them (only `save continue` starts real work).
            for argv, wanted in ((['save', 'usage', '--json'], '"active_saves"'),
                                 (['save', 'create', 'mock-again', 'mock-again'],
                                  'saved ')):
                fine = work_call(*argv, timeout=60)
                assert fine.returncode == 0, (argv, fine.stdout, fine.stderr)
                assert wanted in fine.stdout, (argv, fine.stdout)
            fine = work_call('version')
            assert fine.returncode == 0 and version in fine.stdout, fine.stderr
        finally:
            release(holder)

        # Another SHARED reader active: the guard takes SHARED too and the
        # work runs; while it runs an EXCLUSIVE taker is refused.
        reader = holding('-s')
        active = None
        try:
            # Own session: the run (and its provider child, which inherits
            # the locked fd) can always be reaped as one process group.
            active = subprocess.Popen([str(unio), 'run', 'mock-worker', 'mock-worker'],
                                      env=work_env, cwd=str(repo),
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True, start_new_session=True)
            started = time.monotonic()
            while time.monotonic() - started < 60 and not calls.exists():
                time.sleep(0.05)
            if not calls.exists():
                out, err = stop_work(active)
                raise AssertionError('provider never started: %r %r' % (out, err))
            blocked = run(['flock', '-e', '-n', str(lock), 'true'])
            assert blocked.returncode != 0, 'exclusive must be refused while work runs'
            allowed = run(['flock', '-s', '-n', str(lock), 'true'])
            assert allowed.returncode == 0, 'another reader must be allowed'
            out, err = active.communicate(timeout=60)
            assert active.returncode == 23, (active.returncode, out, err)
            assert calls.read_text().count('called') == 1, calls.read_text()
        finally:
            # No child left behind: a run still alive at an assertion
            # failure dies with its whole group, lock fd included.
            if active is not None and active.poll() is None:
                stop_work(active)
            release(reader)

        # run -b: the detached child keeps the inherited locked fd for its
        # whole lifetime; once it ends the lock is free again.
        started_bg = work_call('run', '-b', 'mock-again', 'mock-again', timeout=90)
        assert started_bg.returncode == 0, started_bg.stdout + started_bg.stderr
        assert 'started in background' in started_bg.stdout, started_bg.stdout
        # The acknowledgement names the detached session leader: even a
        # failed assertion reaps the whole background session (the provider
        # inherits its group and the locked fd), never only the parent.
        session = re.search(r'started in background \(session (\d+)\)',
                            started_bg.stdout)
        assert session, started_bg.stdout
        try:
            started = time.monotonic()
            while time.monotonic() - started < 60 \
                    and calls.read_text().count('called') < 2:
                time.sleep(0.1)
            assert calls.read_text().count('called') == 2, \
                'the background provider never started: %s' % calls.read_text()
            blocked = run(['flock', '-e', '-n', str(lock), 'true'])
            assert blocked.returncode != 0, 'background work must hold the shared lock'
            started = time.monotonic()
            while time.monotonic() - started < 90:
                if run(['flock', '-e', '-n', str(lock), 'true']).returncode == 0:
                    break
                time.sleep(0.5)
            else:
                raise AssertionError('the lock never freed after the background run')
        finally:
            kill_group(int(session.group(1)))

    print('upgrade wiring: all checks passed')


if __name__ == '__main__':
    main()

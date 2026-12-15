#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Generated upgrade wiring: embed helper, dispatch and awareness gate.

Everything runs on synthetic copies: the embed helper regenerates a private
copy of the real installer inside a temp root whose paths contain spaces,
driven by two fake sibling modules (never the real upgrade helpers), and the
generated installer is installed into a private fake HOME. The fake CLI
module only prints the wiring it received. No network, no global destination,
no real upgrade, no rollback, no release.
"""
import os
import pty
import re
import select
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
        print('upgrade-notice current=%s' % args.current)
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
                'EMBEDDED UPGRADE AWARENESS', 'EMBEDDED UPGRADE DISPATCH',
                'EMBEDDED UPGRADE COMPLETION CMDS',
                'EMBEDDED UPGRADE COMPLETION OPTIONS')
DISPATCH_ARM = '  rollback) shift; cmd_rollback "$@";;\n'
UPDATE_ARM = '  update)   shift; cmd_update "$@";;\n'
HELP_FIRST_LINE = '  unio upgrade [--check]\n'


def run(argv, timeout=300, **kwargs):
    return subprocess.run(argv, capture_output=True, text=True,
                          timeout=timeout, **kwargs)


def run_tty(argv, env, cwd, timeout=90):
    """Run with stdin, stdout and stderr on one pty; return (code, merged)."""
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave,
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

        def unio_call(*args, cwd=base, extra=None, tty=False):
            call_env = dict(env)
            call_env.update(extra or {})
            argv = [str(unio)] + list(args)
            if tty:
                return run_tty(argv, call_env, cwd)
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
        # --help is forwarded to the helper; anything else is a usage error.
        done = unio_call('upgrade', '--help')
        assert done.returncode == 0, done.stderr
        assert 'usage:' in done.stdout and '--conf' in done.stdout, done.stdout
        assert 'fake-upgrade' not in done.stdout, done.stdout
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
        hidden.rename(helper)

        # Notice gate: interactive tty only, silent in scripts, no effect on
        # the existing CLI-updates awareness line.
        done = unio_call()
        assert done.returncode == 0, done.stderr
        assert 'upgrade-notice' not in done.stdout, done.stdout
        assert len([line for line in done.stdout.splitlines()
                    if line.startswith('cli-updates:')]) == 1, done.stdout
        cli_updates_helper = conf / 'lib' / 'cli-updates.py'
        stashed = conf / 'lib' / 'cli-updates.py.hidden'
        cli_updates_helper.rename(stashed)
        try:
            code, merged = unio_call('help', tty=True)
            assert code == 0, merged
            assert 'upgrade-notice current=%s' % version in merged, merged
            code, merged = unio_call('help', tty=True,
                                     extra={'UNIO_CLI_UPDATES_OFF': '1'})
            assert code == 0, merged
            assert 'upgrade-notice' not in merged, merged
            assert 'cli-updates:' not in merged, merged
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

    print('upgrade wiring: all checks passed')


if __name__ == '__main__':
    main()

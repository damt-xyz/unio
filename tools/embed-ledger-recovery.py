#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Embed the ledger recovery-apply module into unio-install.sh's quality runtime.

Two sources are embedded into one QUALITY LEDGER RECOVERY APPLY block
inside the installer's QUALITY_PY heredoc, right before the quality
dispatch:

* tools/ledger-writer.py — byte-identically, into the private namespace
  ``ledger_writer_lease_ns``. This is the exact same shared source the
  engine's ledger_add and the stock post-merge hook embed (the two
  EMBEDDED LEDGER WRITER regions are untouched, and
  tools/embed-ledger-writer.py is not modified); exec'ing it here gives
  the recovery-apply path the actual managed writer lease — same lock
  file, ownership and identity checks, same bounded wait — instead of a
  second, divergent implementation.
* tools/ledger-recovery.py — the recovery-apply implementation, exec'd
  into ``ledger_recovery_ns`` together with the engine's existing
  ``ledger_recovery_plan``, ``safe`` and ``stamp`` helpers and the
  writer-lease namespace above.

Run without arguments to refresh the block; --check verifies byte
identity without writing. The thin glue outside the block (the quality
dispatch arm, the CLI case arm and the help entry) lives directly in
unio-install.sh, like the other embedded quality modules.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
installer_path = ROOT / 'unio-install.sh'
writer_source_path = ROOT / 'tools' / 'ledger-writer.py'
recovery_source_path = ROOT / 'tools' / 'ledger-recovery.py'
begin = '# BEGIN QUALITY LEDGER RECOVERY APPLY\n'
end = '# END QUALITY LEDGER RECOVERY APPLY\n'
marker = 'try:\n    cmd,*a=sys.argv[1:]\n'


def source_text(path):
    text = path.read_bytes().decode('utf-8')
    if not text.endswith('\n') or '\r' in text:
        raise SystemExit(str(path) + ' must be UTF-8 LF text with a final newline')
    for banned in (begin.rstrip('\n'), end.rstrip('\n')):
        if banned in text:
            raise SystemExit(str(path) + ' must not contain ' + banned)
    if 'QUALITY_PY' in text.splitlines():
        raise SystemExit(str(path) + ' must not contain a QUALITY_PY line')
    return text


def block_text(writer_source, recovery_source):
    lines = [begin,
             'ledger_writer_lease_ns = {"__name__": "unio_ledger_writer_lease"}\n',
             'exec(' + repr(writer_source) + ', ledger_writer_lease_ns)\n',
             'ledger_recovery_ns = {"__name__": "unio_ledger_recovery_apply"}\n',
             "for _helper in ('ledger_recovery_plan','safe','stamp'):\n",
             '    ledger_recovery_ns[_helper] = globals()[_helper]\n',
             "ledger_recovery_ns['writer_lease'] = ledger_writer_lease_ns\n",
             'exec(' + repr(recovery_source) + ', ledger_recovery_ns)\n',
             "ledger_recovery_apply = ledger_recovery_ns['ledger_recovery_apply']\n",
             end]
    return ''.join(lines)


def main():
    writer_source = source_text(writer_source_path)
    recovery_source = source_text(recovery_source_path)
    block = block_text(writer_source, recovery_source)
    installer = installer_path.read_text()
    if begin in installer:
        left, rest = installer.split(begin, 1)
        _, right = rest.split(end, 1)
        updated = left + block + right
    else:
        if installer.count(marker) < 1:
            raise SystemExit('quality dispatch marker missing')
        updated = installer.replace(marker, block + marker, 1)
    if sys.argv[1:] == ['--check']:
        if installer != updated:
            raise SystemExit('embedded ledger recovery apply differs; '
                             'run tools/embed-ledger-recovery.py')
        print('embedded ledger recovery apply: byte-identical')
    elif not sys.argv[1:]:
        if installer != updated:
            installer_path.write_text(updated)
        print('embedded ledger recovery apply: block updated')
    else:
        raise SystemExit('usage: embed-ledger-recovery.py [--check]')


if __name__ == '__main__':
    main()

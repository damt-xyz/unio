#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Embed the shared ledger writer byte-identically into unio-install.sh.

tools/ledger-writer.py is the single managed-writer implementation for
coord/reports/ledger.jsonl. unio-install.sh embeds its exact bytes TWICE
so the two managed writers provably share one lease and one lock path:

* inside the engine's ledger_add() shell function, which feeds it to
  python3 through a heredoc (append-row), and
* inside the stock post-merge hook heredoc, which does the same
  (append-merge).

Both regions sit between the same marker comments and are regenerated
from the one source file on every run, so the engine copy and the hook
copy can never diverge. The hook region must stay inside the
HOOK_MERGE_EOF heredoc; this tool refuses otherwise.

Run without arguments to refresh both regions; --check verifies that
BOTH embedded regions are byte-identical to tools/ledger-writer.py
without writing anything.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / 'tools' / 'ledger-writer.py'
INSTALLER = ROOT / 'unio-install.sh'
BEGIN = '# BEGIN EMBEDDED LEDGER WRITER\n'
END = '# END EMBEDDED LEDGER WRITER\n'
REGIONS = 2
HOOK_HEREDOC = "<<'HOOK_MERGE_EOF'\n"


def module_text():
    text = SOURCE.read_bytes().decode('utf-8')
    if not text.endswith('\n') or '\r' in text:
        raise SystemExit('ledger writer source must be UTF-8 LF text with a final newline')
    for banned in (BEGIN.rstrip('\n'), END.rstrip('\n'), 'UNIO_LEDGER_WRITER_PY',
                   'HOOK_MERGE_EOF'):
        if banned in text:
            raise SystemExit('ledger writer source must not contain ' + banned)
    if '\n}\n' in text:
        # tests/unio-ledger-writers.py extracts shell functions by the first
        # column-0 closing brace; a top-level one would truncate extraction
        raise SystemExit('ledger writer source must have no column-0 closing brace')
    return text


def replace_regions(installer, block):
    regions = []
    start = 0
    while True:
        begin = installer.find(BEGIN, start)
        if begin < 0:
            break
        end = installer.find(END, begin + len(BEGIN))
        if end < 0:
            raise SystemExit('unterminated ledger writer region')
        regions.append((begin, end + len(END)))
        start = end + len(END)
    if len(regions) != REGIONS:
        raise SystemExit('expected %d ledger writer regions in unio-install.sh, found %d'
                         % (REGIONS, len(regions)))
    hook_heredoc = installer.find(HOOK_HEREDOC)
    if not (regions[0][1] < hook_heredoc < regions[1][0]):
        raise SystemExit('ledger writer regions must be: engine first, then the '
                         'post-merge hook heredoc')
    if installer.find(HOOK_HEREDOC, hook_heredoc + 1) >= 0:
        raise SystemExit('more than one post-merge hook heredoc found')
    out = []
    cursor = 0
    for begin, end in regions:
        out.append(installer[cursor:begin])
        out.append(block)
        cursor = end
    out.append(installer[cursor:])
    return ''.join(out)


def main():
    args = sys.argv[1:]
    if args not in ([], ['--check']):
        raise SystemExit('usage: embed-ledger-writer.py [--check]')
    block = BEGIN + module_text() + END
    installer = INSTALLER.read_bytes().decode('utf-8')
    updated = replace_regions(installer, block)
    if args == ['--check']:
        if updated != installer:
            raise SystemExit('embedded ledger writer differs in one or both regions; '
                             'run tools/embed-ledger-writer.py')
        print('embedded ledger writer: byte-identical (%d regions)' % REGIONS)
        return
    if updated != installer:
        INSTALLER.write_bytes(updated.encode('utf-8'))
        print('embedded ledger writer: 2 regions updated')
    else:
        print('embedded ledger writer: up to date')


if __name__ == '__main__':
    main()

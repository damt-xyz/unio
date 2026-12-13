#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Keep the standalone installer's bounded review-context module byte-identical.

Embeds tools/review-context.py into the installer's quality runtime as a
QUALITY BOUNDED REVIEW CONTEXT block. The module is exec'd into a namespace
pre-populated with the engine's existing helpers, so the embedded copy reuses
them instead of shipping a second validator engine. Run without arguments to
refresh the embedded block; --check verifies byte identity.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
installer = ROOT / 'unio-install.sh'
begin = '# BEGIN QUALITY BOUNDED REVIEW CONTEXT\n'
end = '# END QUALITY BOUNDED REVIEW CONTEXT\n'
helpers = ("for _helper in ('fail','locations','snapshot','task_mode','changed','git'):\n"
           "    review_context_ns[_helper] = globals()[_helper]\n")
source = (ROOT / 'tools/review-context.py').read_text()
block = (begin + 'review_context_ns = {"__name__": "unio_review_context"}\n'
         + helpers + 'exec(' + repr(source) + ', review_context_ns)\n' + end)
old = installer.read_text()
if begin in old:
    left, rest = old.split(begin, 1)
    _, right = rest.split(end, 1)
    updated = left + block + right
else:
    marker = 'try:\n    cmd,*a=sys.argv[1:]\n'
    assert marker in old, 'quality dispatch marker missing'
    updated = old.replace(marker, block + marker, 1)
if sys.argv[1:] == ['--check']:
    if old != updated:
        raise SystemExit('embedded review context differs; run tools/embed-review-context.py')
    print('embedded review context: byte-identical')
elif not sys.argv[1:]:
    installer.write_text(updated)
else:
    raise SystemExit('usage: embed-review-context.py [--check]')

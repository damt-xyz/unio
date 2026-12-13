#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Keep the standalone installer's external-evidence module byte-identical.

Embeds tools/external-evidence.py into the installer's quality runtime as an
EXTERNAL EVIDENCE block. The module is exec'd into a namespace
pre-populated with the engine's existing helpers (locks, snapshot, safe
paths, native result observation), so the embedded copy reuses them instead
of shipping a second engine. Run without arguments to refresh the embedded
block; --check verifies byte identity.

The thin glue outside the block (quality dispatch arms, the review gate and
material hooks, cmd_external_evidence, the CLI case arm and the help entry)
lives directly in unio-install.sh, like the report-reviews wiring.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
installer = ROOT / 'unio-install.sh'
begin = '# BEGIN EXTERNAL EVIDENCE\n'
end = '# END EXTERNAL EVIDENCE\n'
helpers = ("for _helper in ('fail','ident','safe','git','snapshot','revision',"
           "'changed','load','current','locations','stamp'):\n"
           "    external_evidence_ns[_helper] = globals()[_helper]\n"
           "for _module in ('os','stat','json','hashlib','re','tempfile'):\n"
           "    external_evidence_ns[_module] = globals()[_module]\n")
source = (ROOT / 'tools/external-evidence.py').read_text()
block = (begin + 'external_evidence_ns = {"__name__": "unio_external_evidence"}\n'
         + helpers + 'exec(' + repr(source) + ', external_evidence_ns)\n' + end)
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
        raise SystemExit('embedded external evidence differs; run tools/embed-external-evidence.py')
    print('embedded external evidence: byte-identical')
elif not sys.argv[1:]:
    installer.write_text(updated)
else:
    raise SystemExit('usage: embed-external-evidence.py [--check]')

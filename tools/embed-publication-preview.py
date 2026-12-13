#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""Keep the standalone installer's publication preview byte-identical.

Embeds tools/publication-preview.py into unio-install.sh as a PUBLICATION
PREVIEW block: a publication_preview_source heredoc, a thin runner that
reuses the engine's existing embedded remote guard core (never a second
policy engine), and the compact `unio publish preview` dispatch. Also adds
the case arm and the help line.

Run without arguments to refresh; --check verifies byte identity.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
installer = ROOT / 'unio-install.sh'
helper = ROOT / 'tools' / 'publication-preview.py'

BEGIN = '# BEGIN EMBEDDED PUBLICATION PREVIEW\n'
END = '# END EMBEDDED PUBLICATION PREVIEW\n'
DELIM = 'UNIO_PUBLICATION_PREVIEW_PY'

source = helper.read_bytes().decode('utf-8')
if not source.endswith('\n') or '\r' in source or DELIM in source.splitlines():
    raise SystemExit('publication preview must be UTF-8 LF text ending in a newline without its delimiter')

block = (
    "publication_preview_source() {\n"
    "  cat <<'" + DELIM + "'\n"
    + source + DELIM + "\n}\n"
    "\n"
    "# The preview reuses the embedded remote guard core passed in argv; it\n"
    "# embeds no second policy engine and performs no write, network or provider\n"
    "# operation. `unio publish preview` is a read-only observation.\n"
    "publication_preview() {\n"
    "  local engine\n"
    "  engine=$(realpath -- \"${BASH_SOURCE[0]}\") || die \"cannot locate preview engine\"\n"
    "  python3 -B -c 'import sys\n"
    "guard_ns = {\"__name__\": \"unio_remote_guard_core\"}\n"
    "exec(compile(sys.argv.pop(1), \"<unio remote guard core>\", \"exec\"), guard_ns)\n"
    "preview_ns = dict(globals())\n"
    "preview_ns[\"REMOTE_GUARD_MODULE\"] = guard_ns\n"
    "exec(compile(sys.argv.pop(1), \"<unio publication preview>\", \"exec\"), preview_ns)' \\\n"
    "    \"$(remote_guard_source)\" \"$(publication_preview_source)\" \"$@\"\n"
    "}\n"
    "\n"
    "cmd_publish() {\n"
    "  if [ \"${1:-}\" = preview ]; then\n"
    "    shift\n"
    "    publication_preview preview \"$@\"\n"
    "  else\n"
    "    echo \"usage: unio publish preview --remote REMOTE --base OID --candidate OID --path PATH [--path PATH ...] [--json]\" >&2\n"
    "    [ $# -eq 0 ] || echo \"unknown publish subcommand '${1}'\" >&2\n"
    "    return 2\n"
    "  fi\n"
    "}\n"
)

old = installer.read_text()
if BEGIN in old:
    left, rest = old.split(BEGIN, 1)
    _, right = rest.split(END, 1)
    updated = left + BEGIN + block + END + right
else:
    marker = '# END EMBEDDED REMOTE GUARD CORE\n'
    assert marker in old, 'remote guard core marker missing'
    updated = old.replace(marker, marker + BEGIN + block + END, 1)

dispatch = '  publish)  shift; cmd_publish \"$@\";;\n'
dispatch_anchor = '  _remote-guard) shift; cmd_remote_guard \"$@\";;\n'
if dispatch not in updated:
    assert dispatch_anchor in updated, 'dispatch anchor missing'
    updated = updated.replace(dispatch_anchor, dispatch_anchor + dispatch, 1)

help_line = 'publish preview            offline read-only publication preview; never\n'
help_line2 = '                                     publishes; reuses the pinned remote policy\n'
help_anchor = 'remote-policy show|set|install-guard opt-in remote role and ref guard; default off\n'
if help_line not in updated:
    assert help_anchor in updated, 'help anchor missing'
    updated = updated.replace(help_anchor, help_anchor + help_line + help_line2, 1)

if sys.argv[1:] == ['--check']:
    if old != updated:
        raise SystemExit('embedded publication preview differs; run python3 -B tools/embed-publication-preview.py')
    print('embedded publication preview: byte-identical')
elif not sys.argv[1:]:
    installer.write_text(updated)
else:
    raise SystemExit('usage: embed-publication-preview.py [--check]')

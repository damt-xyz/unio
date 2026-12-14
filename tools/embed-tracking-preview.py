#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""Keep the standalone installer's tracking preview byte-identical.

Embeds tools/tracking-preview.py into unio-install.sh as a TRACKING PREVIEW
block: a tracking_preview_source heredoc, a thin runner, and the compact
`unio track preview` dispatch. Also adds the case arm and the help line.

Run without arguments to refresh; --check verifies byte identity.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
installer = ROOT / 'unio-install.sh'
helper = ROOT / 'tools' / 'tracking-preview.py'

BEGIN = '# BEGIN EMBEDDED TRACKING PREVIEW\n'
END = '# END EMBEDDED TRACKING PREVIEW\n'
DELIM = 'UNIO_TRACKING_PREVIEW_PY'

source = helper.read_bytes().decode('utf-8')
if not source.endswith('\n') or '\r' in source or DELIM in source.splitlines():
    raise SystemExit('tracking preview must be UTF-8 LF text ending in a newline without its delimiter')

USAGE = ('usage: unio track preview --repo OWNER/REPO --release TAG --issue NUMBER '
         '[--gate-revision FULL_SHA --passed N --total N] [--json]')
block = (
    "tracking_preview_source() {\n"
    "  cat <<'" + DELIM + "'\n"
    + source + DELIM + "\n}\n"
    "\n"
    "# Read-only GitHub issue status preview (first slice of issue #30). Its gh\n"
    "# calls are GET-only to github.com; it posts, edits, merges or closes nothing.\n"
    "tracking_preview() {\n"
    "  python3 -B -c 'import sys\n"
    "preview_ns = {\"__name__\": \"unio_tracking_preview\"}\n"
    "exec(compile(sys.argv.pop(1), \"<unio tracking preview>\", \"exec\"), preview_ns)\n"
    "sys.exit(preview_ns[\"main\"]())' \\\n"
    "    \"$(tracking_preview_source)\" \"$@\"\n"
    "}\n"
    "\n"
    "cmd_track() {\n"
    "  if [ \"${1:-}\" = preview ]; then\n"
    "    shift\n"
    "    tracking_preview preview \"$@\"\n"
    "  else\n"
    "    echo \"" + USAGE + "\" >&2\n"
    "    [ $# -eq 0 ] || echo \"unknown track subcommand '${1}'\" >&2\n"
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
    marker = '# END EMBEDDED PUBLICATION PREVIEW\n'
    assert marker in old, 'publication preview block missing'
    updated = old.replace(marker, marker + BEGIN + block + END, 1)

dispatch = '  track)    shift; cmd_track "$@";;\n'
dispatch_anchor = '  publish)  shift; cmd_publish "$@";;\n'
if dispatch not in updated:
    assert dispatch_anchor in updated, 'dispatch anchor missing'
    updated = updated.replace(dispatch_anchor, dispatch_anchor + dispatch, 1)

help_line = ('track preview              read-only GitHub issue status preview; proposes\n'
             '                                     the marker edit in the issue\n'
             '                                     description; never posts, edits or closes\n')
help_old = ('track preview              read-only GitHub issue status preview; suggests\n'
            '                                     a bounded comment; never posts, edits or closes\n')
help_anchor = '                                     publishes; reuses the pinned remote policy\n'
if help_line not in updated:
    if help_old in updated:
        updated = updated.replace(help_old, help_line, 1)
    else:
        assert help_anchor in updated, 'help anchor missing'
        updated = updated.replace(help_anchor, help_anchor + help_line, 1)

if sys.argv[1:] == ['--check']:
    if old != updated:
        raise SystemExit('embedded tracking preview differs; run python3 -B tools/embed-tracking-preview.py')
    print('embedded tracking preview: byte-identical')
elif not sys.argv[1:]:
    installer.write_text(updated)
else:
    raise SystemExit('usage: embed-tracking-preview.py [--check]')

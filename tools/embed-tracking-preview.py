#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""Keep the standalone installer's tracking preview byte-identical.

Embeds tools/tracking-preview.py into unio-install.sh as a TRACKING PREVIEW
block: a tracking_preview_source heredoc, a thin runner, and the compact
`unio track preview`/`unio track apply`/`unio track mode` dispatch. Also
adds the case arm and the help lines.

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
USAGE_COMMENT = ('   or:  unio track preview --comment --repo OWNER/REPO --release TAG '
                 '--issue NUMBER '
                 '[--gate-revision FULL_SHA --passed N --total N] [--json]')
USAGE_APPLY = ('   or:  unio track apply --comment --repo OWNER/REPO --release TAG '
               '--issue NUMBER '
               '[--gate-revision FULL_SHA --passed N --total N] '
               '--confirm SHA256 --receipt PATH [--json]')
USAGE_MODE = ('   or:  unio track mode [off|lightweight|standard|full] '
              '[--repo OWNER/REPO] [--json]')
block = (
    "tracking_preview_source() {\n"
    "  cat <<'" + DELIM + "'\n"
    + source + DELIM + "\n}\n"
    "\n"
    "# Read-only GitHub issue status preview, the optional, explicitly\n"
    "# confirmed status-comment workflow and the project tracking mode\n"
    "# (issue #30). Preview GETs are read-only; apply performs at most\n"
    "# one confirmed POST or PATCH; mode manages only coord/tracking.json.\n"
    "# The project root is resolved here with find_root and passed to the\n"
    "# helper internally ('-' when no project surrounds the caller); the\n"
    "# helper never guesses a root and no option can choose one.\n"
    "tracking_preview() {\n"
    "  python3 -B -c 'import sys\n"
    "preview_ns = {\"__name__\": \"unio_tracking_preview\"}\n"
    "exec(compile(sys.argv.pop(1), \"<unio tracking preview>\", \"exec\"), preview_ns)\n"
    "sys.exit(preview_ns[\"main\"]())' \\\n"
    "    \"$(tracking_preview_source)\" \"$@\"\n"
    "}\n"
    "\n"
    "cmd_track() {\n"
    "  if [ \"${1:-}\" = preview ] || [ \"${1:-}\" = apply ]; then\n"
    "    local sub=\"$1\" root\n"
    "    shift\n"
    "    root=$(find_root 2>/dev/null) || root=\"\"\n"
    "    tracking_preview \"$sub\" \"${root:--}\" \"$@\"\n"
    "  elif [ \"${1:-}\" = mode ]; then\n"
    "    local root\n"
    "    shift\n"
    "    root=$(find_root) || { echo \"unio track mode: not inside a Unio project\" >&2; return 2; }\n"
    "    tracking_preview mode \"$root\" \"$@\"\n"
    "  else\n"
    "    echo \"" + USAGE + "\" >&2\n"
    "    echo \"" + USAGE_COMMENT + "\" >&2\n"
    "    echo \"" + USAGE_APPLY + "\" >&2\n"
    "    echo \"" + USAGE_MODE + "\" >&2\n"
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

help_extra = ('track preview --comment    optional status-comment preview: the same\n'
              '                                     read-only facts plus the managed comment\n'
              '                                     check; no writes, apply is a separate\n'
              '                                     explicit step\n'
              'track apply --comment      explicit status-comment apply: requires the\n'
              '                                     preview confirmation digest and a new\n'
              '                                     receipt file; at most one confirmed\n'
              '                                     write, never replayed\n'
              'track mode                 show or set the project tracking mode\n'
              '                                     (off|lightweight|standard|full); first\n'
              '                                     non-off set needs --repo, off clears it;\n'
              '                                     persisted only in coord/tracking.json;\n'
              '                                     unconfigured keeps the one-shot release\n'
              '                                     preview/apply, project work needs a\n'
              '                                     configured level; lightweight offers the\n'
              '                                     status work action, standard also issue,\n'
              '                                     draft, label, milestone, full also board\n'
              '                                     and the blocker, review, handoff, decision\n'
              '                                     comments; each work action runs only on\n'
              '                                     its matching explicit confirmation, never\n'
              '                                     in the background\n')


def strip_comment_help(text):
    'Remove the comment-workflow and mode help entries from the block that '\
    'directly follows the unique track preview help line, consuming only '\
    'those known entries and their own continuation lines.'
    lines = text.split('\n')
    head = help_line.splitlines()
    starts = ('track preview --comment', 'track apply --comment', 'track mode')
    for i in range(len(lines) - len(head) + 1):
        if lines[i:i + len(head)] != head:
            continue
        j = i + len(head)
        while j < len(lines) and lines[j].startswith(starts):
            j += 1
            while j < len(lines) and lines[j].startswith(' '):
                j += 1
        return '\n'.join(lines[:i + len(head)] + lines[j:])
    return text


updated = strip_comment_help(updated)
assert updated.count(help_line) == 1, 'track help line missing'
updated = updated.replace(help_line, help_line + help_extra, 1)

if sys.argv[1:] == ['--check']:
    if old != updated:
        raise SystemExit('embedded tracking preview differs; run python3 -B tools/embed-tracking-preview.py')
    print('embedded tracking preview: byte-identical')
elif not sys.argv[1:]:
    installer.write_text(updated)
else:
    raise SystemExit('usage: embed-tracking-preview.py [--check]')

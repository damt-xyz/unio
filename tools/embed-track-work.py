#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Keep the standalone installer's `unio track work` entry byte-identical.

Embeds tools/track-board.py and tools/track-work.py into unio-install.sh as
one TRACK WORK block that is separate from the TRACKING PREVIEW block and
outside onboarding: one source function per helper, one isolated python
runner that executes the already-embedded tracking preview source first,
then the board module, then the work engine, in one fresh namespace
(__name__ not "__main__"), and the exact `track work` bash intercept that
runs before the top-level dispatch. The existing cmd_track and its
main-case arm are never touched, so the tracking generator keeps its
authority over them. The runner reuses the existing
tracking_preview_source function; each embedded source travels as its own
distinct safely quoted argv entry below the Linux per-argument cap
(128 KiB). Interactive help and bash completion are added alongside.

Run without arguments to refresh; --check verifies byte identity.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
installer = ROOT / 'unio-install.sh'
helpers = (ROOT / 'tools' / 'track-board.py', ROOT / 'tools' / 'track-work.py')

BEGIN = '# BEGIN EMBEDDED TRACK WORK\n'
END = '# END EMBEDDED TRACK WORK\n'
DELIMS = ('UNIO_TRACK_BOARD_PY', 'UNIO_TRACK_WORK_PY')
MAX_EMBEDDED_BYTES = 120 * 1024

sources = []
for path, delim in zip(helpers, DELIMS):
    if not path.is_file():
        raise SystemExit(
            f'{path} is missing; this generator embeds both the board module '
            f'and the work engine and never guesses a source')
    source = path.read_bytes().decode('utf-8')
    if not source.endswith('\n') or '\r' in source or delim in source.splitlines():
        raise SystemExit(
            f'{path.name} must be UTF-8 LF text ending in a newline without '
            f'its delimiter')
    if len(source.encode('utf-8')) > MAX_EMBEDDED_BYTES:
        raise SystemExit(
            f'{path.name} exceeds the {MAX_EMBEDDED_BYTES} byte embed bound; '
            f'one argv entry is capped at 128 KiB on Linux')
    sources.append(source)

block = (
    "track_board_source() {\n"
    "  cat <<'" + DELIMS[0] + "'\n"
    + sources[0] + DELIMS[0] + "\n}\n"
    "\n"
    "track_work_source() {\n"
    "  cat <<'" + DELIMS[1] + "'\n"
    + sources[1] + DELIMS[1] + "\n}\n"
    "\n"
    "# Bounded project work on the GitHub project set by the project's\n"
    "# coord/tracking.json (issue #30). The runner executes the embedded\n"
    "# tracking preview source first, then the board module, then the work\n"
    "# engine, in one fresh namespace; each source travels as one distinct\n"
    "# quoted argv entry and the project root comes from find_root.\n"
    "track_work() {\n"
    "  local root=''\n"
    "  root=$(find_root) || root=''\n"
    "  python3 -B -c 'import sys\n"
    "args = sys.argv[1:]\n"
    "sources, root, argv = args[:3], args[3], args[4:]\n"
    "ns = {\"__name__\": \"unio_track_work\"}\n"
    "for name, source in zip((\"<unio tracking preview>\", \"<unio track board>\",\n"
    "                         \"<unio track work>\"), sources):\n"
    "    exec(compile(source, name, \"exec\"), ns)\n"
    "sys.exit(ns[\"work_main\"](argv, root, ns[\"board_plan\"]))' \\\n"
    "    \"$(tracking_preview_source)\" \"$(track_board_source)\" \\\n"
    "    \"$(track_work_source)\" \"$root\" \"$@\"\n"
    "}\n"
    "\n"
    "# Installed standalone 'unio track work ...' entry: the exact 'track'\n"
    "# and 'work' words are intercepted here, before the top-level\n"
    "# dispatch, without changing cmd_track or its main-case arm.\n"
    "if [ \"${1:-}\" = track ] && [ \"${2:-}\" = work ]; then\n"
    "  shift 2\n"
    "  track_work \"$@\"\n"
    "  exit $?\n"
    "fi\n"
)

old = installer.read_text()
if BEGIN in old:
    left, rest = old.split(BEGIN, 1)
    _, right = rest.split(END, 1)
    updated = left + BEGIN + block + END + right
else:
    marker = '# END EMBEDDED TRACKING PREVIEW\n'
    assert marker in old, 'tracking preview block missing'
    assert old.index(marker) < old.index('# BEGIN EMBEDDED ONBOARDING\n'), \
        'the track work block must stay outside onboarding'
    updated = old.replace(marker, marker + BEGIN + block + END, 1)

dispatch = '  track)    shift; cmd_track "$@";;\n'
assert updated.count(dispatch) == 1, 'the track dispatch arm must stay untouched'
assert updated.count('cmd_track() {\n') == 1, 'cmd_track must stay untouched'

help_anchor = ('track apply --comment      explicit status-comment apply: requires the\n'
               '                                     preview confirmation digest and a new\n'
               '                                     receipt file; at most one confirmed\n'
               '                                     write, never replayed\n')
help_line = ('track work                 bounded GitHub project work for the project set\n'
             '                                     in coord/tracking.json: preview shows the\n'
             '                                     exact plan; apply needs the printed digest\n'
             '                                     and a new receipt file; never creates or\n'
             '                                     deletes boards\n')
if help_line not in updated:
    assert help_anchor in updated, 'track help anchor missing'
    updated = updated.replace(help_anchor, help_anchor + help_line, 1)
assert updated.count(help_line) == 1, 'track work help line missing'

cmds_old = 'close-run version license help supervisor"'
cmds_new = 'close-run version license help supervisor track"'
if cmds_new not in updated:
    assert cmds_old in updated, 'completion commands anchor missing'
    updated = updated.replace(cmds_old, cmds_new, 1)

completion_anchor = ('    dashboard) COMPREPLY=( $(compgen -W "ensure status stop '
                     '--project --open-browser --json --help" -- "$cur") );;\n')
completion_line = (
    '    track)\n'
    '      if [ "$COMP_CWORD" -eq 2 ]; then COMPREPLY=( $(compgen -W "preview apply work" -- "$cur") )\n'
    '      elif [ "$COMP_CWORD" -eq 3 ] && [ "${COMP_WORDS[2]}" = work ]; then COMPREPLY=( $(compgen -W "preview apply" -- "$cur") ); fi;;\n'
)
if completion_line not in updated:
    assert completion_anchor in updated, 'completion anchor missing'
    updated = updated.replace(completion_anchor, completion_anchor + completion_line, 1)

if sys.argv[1:] == ['--check']:
    if old != updated:
        raise SystemExit('embedded track work differs; run python3 -B tools/embed-track-work.py')
    print('embedded track work: byte-identical')
elif not sys.argv[1:]:
    installer.write_text(updated)
else:
    raise SystemExit('usage: embed-track-work.py [--check]')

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

This generator owns the one track slice of the interactive help and of
the bash completion, and it keeps both stable whether or not the
complementary `track mode` work is merged. Every refresh first removes
the earlier work help entry and any track completion arm - its own or a
stale competing arm left by a bad merge - and then re-adds them, so
repeated regeneration and --check are byte-identical, never duplicate
stale blocks and never disturb tools/embed-tracking-preview.py --check.
The work help is placed after the `track mode` entry and its
continuation lines - preserved byte for byte - whenever that entry sits
right after the complete `track apply --comment` entry, and directly
after that apply entry otherwise. The one completion arm offers
mode/preview/apply/work: `track mode` completes off, lightweight,
standard and full; `track work` completes preview/apply and then the
action types; the legacy release option suggestions for
`track preview`/`track apply` are preserved. The public help carries a
usable example, the action list and the apply requirements; engineering
internals are never printed there.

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
help_bound = ('work saving (private local snapshots under coord/saves, '
              'unverified)\n')
work_help = (
    'track work                 bounded GitHub project work for the project set\n'
    '                                     in coord/tracking.json; actions: status,\n'
    '                                     board; preview shows the exact plan, e.g.\n'
    "                                     'unio track work preview status --issue N --text ...';\n"
    '                                     apply needs the printed digest plus\n'
    '                                     --confirm HEX --receipt FILE and is\n'
    '                                     never replayed\n')


def _entry_end(lines, start):
    """Index just past one column-zero help entry: its own entry line plus
    the indented continuation lines that belong to it."""
    end = start + 1
    while end < len(lines) and lines[end].startswith(' '):
        end += 1
    return end


def _place_work_help(text):
    """One work help entry, after the mode section when one is present.

    Earlier work help entries between the complete apply entry and the
    next help section are removed first, so a stale entry from a bad
    merge never duplicates or survives a refresh. When a `track mode`
    entry sits right after the apply entry, the work help is placed
    after that mode entry and its continuation lines, which are kept
    byte for byte; otherwise it follows the apply entry directly.
    """
    lines = text.split('\n')
    anchor = help_anchor.splitlines()
    starts = [i for i in range(len(lines) - len(anchor) + 1)
              if lines[i:i + len(anchor)] == anchor]
    assert len(starts) == 1, 'the track apply help anchor must occur once'
    bound = help_bound.rstrip('\n')
    assert bound in lines, 'the help section bound is missing'
    begin = starts[0] + len(anchor)
    stop = lines.index(bound)
    assert stop > begin, 'the help section bound must follow the apply entry'
    window = lines[begin:stop]
    kept = []
    i = 0
    while i < len(window):
        if window[i].startswith('track work'):
            i = _entry_end(window, i)
            continue
        kept.append(window[i])
        i += 1
    i = 0
    while i < len(kept) and kept[i].startswith('track mode'):
        i = _entry_end(kept, i)
    kept[i:i] = work_help.splitlines()
    lines[begin:stop] = kept
    placed = '\n'.join(lines)
    first = work_help.splitlines()[0]
    assert placed.count(first) == 1, 'the work help entry must occur once'
    assert placed.count(help_anchor) == 1, \
        'the apply help entry must stay unique'
    return placed


updated = _place_work_help(updated)

completion_anchor = ('    dashboard) COMPREPLY=( $(compgen -W "ensure status stop '
                     '--project --open-browser --json --help" -- "$cur") );;\n')
completion_arm = (
    '    track)\n'
    '      if [ "$COMP_CWORD" -eq 2 ]; then COMPREPLY=( $(compgen -W "mode preview apply work" -- "$cur") )\n'
    '      elif [ "$COMP_CWORD" -eq 3 ]; then\n'
    '        if [ "${COMP_WORDS[2]}" = mode ]; then COMPREPLY=( $(compgen -W "off lightweight standard full" -- "$cur") )\n'
    '        elif [ "${COMP_WORDS[2]}" = work ]; then COMPREPLY=( $(compgen -W "preview apply" -- "$cur") )\n'
    '        else COMPREPLY=( $(compgen -W "--repo --release --issue --gate-revision --passed --total --comment --confirm --receipt --json" -- "$cur") ); fi\n'
    '      elif [ "$COMP_CWORD" -eq 4 ] && [ "${COMP_WORDS[2]}" = work ]; then COMPREPLY=( $(compgen -W "status board" -- "$cur") ); fi;;\n')
MAX_COMPLETION_ARM_LINES = 32


def _strip_track_arms(text):
    """Remove every existing track completion arm: this generator owns the
    only one, and a stale competing arm from a bad merge is consumed
    through its own ';;' terminator so it never survives a refresh."""
    lines = text.split('\n')
    kept = []
    i = 0
    while i < len(lines):
        if not lines[i].startswith('    track)'):
            kept.append(lines[i])
            i += 1
            continue
        end = i
        while end < len(lines) and end - i < MAX_COMPLETION_ARM_LINES \
                and not lines[end].rstrip().endswith(';;'):
            end += 1
        assert end < len(lines) and end - i < MAX_COMPLETION_ARM_LINES, \
            'a track completion arm has no terminator'
        i = end + 1
    return '\n'.join(kept)


updated = _strip_track_arms(updated)
assert completion_anchor in updated, 'completion anchor missing'
updated = updated.replace(completion_anchor,
                          completion_anchor + completion_arm, 1)
assert updated.count('    track)\n') == 1, \
    'the track completion arm must occur once'

cmds_old = 'close-run version license help supervisor"'
cmds_new = 'close-run version license help supervisor track"'
assert cmds_old in updated or cmds_new in updated, \
    'completion commands anchor missing'
updated = updated.replace(cmds_old, cmds_new)
assert updated.count(cmds_new) == 1, \
    'the track main command must occur once'

if sys.argv[1:] == ['--check']:
    if old != updated:
        raise SystemExit('embedded track work differs; run python3 -B tools/embed-track-work.py')
    print('embedded track work: byte-identical')
elif not sys.argv[1:]:
    installer.write_text(updated)
else:
    raise SystemExit('usage: embed-track-work.py [--check]')

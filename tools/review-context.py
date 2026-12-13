#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Bounded surrounding committed source for review material
(docs/development/REVIEW-CONTEXT.md).

Opt-in context packets only (material protocol 3, requested explicitly
through `unio review-packet WORKER TASK --include-context`): for every
committed changed file of the exact frozen candidate, the committed source
surrounding each changed hunk — a fixed line radius around the hunks,
excluding the hunk lines the diff already carries — identified by exact
path, git blob and line range. The section is inside the hashed packet
material, so the packet's manifest binds exactly the bytes supplied.
Default review material (protocols 1 and 2) is untouched: this section
never enters the native review paths, so legacy receipts keep their exact
frozen hashes and stay current.

Offline guarantees: only the committed changed paths of the frozen
candidate are used, every file input is taken from git blob objects of
that frozen candidate commit — addressed through the snapshot's already
observed candidate Git SHA, never through a series of HEAD reads that
could mix commits — and never from worktree files, ignored files,
history sweeps or private configuration. The section hashes exactly the
bytes supplied, so the context packet's manifest binds the same material
regenerated from the same frozen candidate, and any revision drift across
packet generation refuses explicitly.
Secret-looking paths, symlinks, submodules, non-UTF-8 or oversized blobs,
malformed hunk headers and too many changed paths refuse explicitly with
an exact message; nothing is ever silently clipped. Input work stays
bounded per file (CONTEXT_BLOB_LIMIT) and in aggregate (CONTEXT_INPUT_TOTAL)
across the candidate's changed paths.

This module is embedded into the standalone installer by
tools/embed-review-context.py and exec'd into a namespace pre-populated
with the engine's existing helpers (fail, locations, snapshot, task_mode,
changed, git). It deliberately contains no second validator engine.
Importable standalone for inspection: engine names are resolved only
inside functions.
"""
import re

SCHEMA_VERSION = 1
CONTEXT_RADIUS = 15
CONTEXT_PATHS_MAX = 64
CONTEXT_BLOB_LIMIT = 8388608
CONTEXT_INPUT_TOTAL = 16777216
SECTION_END = b'END BOUNDED REVIEW CONTEXT\n'
# The native `unio init` secret pattern, applied case-insensitively.
SECRET_PATH = re.compile(r'(^|/)\.env(\.|$)|(^|/)id_(rsa|ed25519|ecdsa)($|\.'
                         r')|\.(pem|p12|pfx)$'
                         r'|(^|/)(credentials|secrets?)\.(json|ya?ml|toml|txt)$',
                         re.I)
HUNK = re.compile(rb'^@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@')
TREE_ENTRY = re.compile(rb'^([0-9]{6}) (blob|tree|commit) ([0-9a-f]{40}|[0-9a-f]{64})$')
REGULAR_MODES = ('100644', '100755')


def _fail(message):
    fail('bounded review context: ' + message)


def _section_header():
    return ('BOUNDED REVIEW CONTEXT schema %d radius %d\n'
            % (SCHEMA_VERSION, CONTEXT_RADIUS)).encode('utf-8')


def _path_label(path):
    if '\n' in path or '\r' in path:
        _fail('cannot represent the changed path: ' + repr(path))
    try:
        label = path.encode('utf-8')
    except UnicodeError:
        _fail('cannot encode the changed path: ' + repr(path))
    if SECRET_PATH.search(path):
        _fail('secret-looking changed path refused: ' + path)
    return label


def _head_entry(wt, commit, path, label):
    """Exact frozen-candidate tree entry of one changed path; None if deleted."""
    raw = git(wt, 'ls-tree', '-z', commit, '--', path)
    entries = [entry for entry in raw.split(b'\0') if entry]
    if not entries:
        return None
    if len(entries) != 1:
        _fail('unsupported committed tree state for: ' + path)
    meta, _, name = entries[0].partition(b'\t')
    match = TREE_ENTRY.match(meta)
    if match is None or name != label:
        _fail('unsupported committed tree entry for: ' + path)
    return match.group(1).decode('ascii'), match.group(2).decode('ascii'), match.group(3).decode('ascii')


def _hunk_lines(wt, rev, path):
    """New-side hunk line ranges of the exact frozen diff for one path."""
    diff = git(wt, 'diff', '--no-ext-diff', '--no-textconv', '--no-renames',
               '--unified=0', rev['base_commit'] + '...' + rev['candidate_commit'],
               '--', path)
    ranges = []
    for line in diff.split(b'\n'):
        if not line.startswith(b'@@'):
            continue
        match = HUNK.match(line)
        if match is None:
            _fail('unsupported diff hunk header for: ' + path)
        start = int(match.group(3))
        count = 1 if match.group(4) is None else int(match.group(4))
        ranges.append((start, start + count - 1))
    return ranges


def _context_spans(ranges, total):
    """Surrounding line spans: radius around each hunk, hunk lines excluded."""
    wanted = set()
    for start, end in ranges:
        wanted.update(range(max(1, start - CONTEXT_RADIUS), min(total, start - 1) + 1))
        wanted.update(range(max(1, end + 1), min(total, end + CONTEXT_RADIUS) + 1))
    for start, end in ranges:
        wanted.difference_update(range(start, end + 1))
    spans = []
    for number in sorted(wanted):
        if spans and number == spans[-1][1] + 1:
            spans[-1] = (spans[-1][0], number)
        else:
            spans.append((number, number))
    return spans


def _path_section(wt, rev, path, budget):
    label = _path_label(path)
    entry = _head_entry(wt, rev['candidate_commit'], path, label)
    if entry is None:
        return b'DELETED path ' + label + b'\n'
    mode, kind, oid = entry
    if kind != 'blob' or mode not in REGULAR_MODES:
        _fail('only regular committed files are supported, ' + path
              + ' is committed as mode ' + mode)
    size = git(wt, 'cat-file', '-s', oid).strip()
    if not re.fullmatch(rb'[0-9]{1,16}', size):
        _fail('unsupported committed blob size for: ' + path)
    if int(size) > CONTEXT_BLOB_LIMIT:
        _fail('committed changed file exceeds the %d-byte blob bound: %s; '
              'nothing was clipped' % (CONTEXT_BLOB_LIMIT, path))
    if int(size) > budget[0]:
        _fail('committed changed files exceed the %d-byte total input bound: '
              '%s; nothing was clipped' % (CONTEXT_INPUT_TOTAL, path))
    budget[0] -= int(size)
    blob = git(wt, 'cat-file', 'blob', oid)
    if len(blob) != int(size):
        _fail('committed blob changed during capture: ' + path)
    if b'\0' in blob:
        _fail('committed changed file is not reviewable text: ' + path)
    try:
        text = blob.decode('utf-8')
    except UnicodeError:
        _fail('committed changed file is not UTF-8 text: ' + path)
    lines = text.split('\n')
    if lines and lines[-1] == '':
        lines.pop()
    spans = _context_spans(_hunk_lines(wt, rev, path), len(lines))
    blocks = []
    for start, end in spans:
        chunk = b'\n'.join(line.encode('utf-8') for line in lines[start - 1:end]) + b'\n'
        blocks.append(b'CONTEXT path ' + label + b' blob ' + oid.encode('ascii')
                      + b' lines %d-%d of %d\n' % (start, end, len(lines))
                      + chunk + b'END CONTEXT\n')
    return b''.join(blocks)


def context_section(root, worker, task):
    """Deterministic bounded surrounding-source bytes for the review payload.

    Returns b'' when nothing surrounds the changed hunks (report-only tasks,
    no committed change, or changes the diff already carries completely).
    Unsupported, oversized or unstable inputs refuse explicitly; the caller
    keeps every existing material rule and bound unchanged. Blob input is
    bounded per file by CONTEXT_BLOB_LIMIT and across the candidate's changed
    paths by CONTEXT_INPUT_TOTAL.
    """
    if task_mode(root, worker, task) == 'report-only':
        return b''
    wt, _tf, _result = locations(root, worker, task)
    rev = snapshot(root, worker, task)
    paths = changed(root, worker, task)['committed']
    if not paths:
        return b''
    if len(paths) > CONTEXT_PATHS_MAX:
        _fail('at most %d committed changed paths are supported; this '
              'candidate changes %d' % (CONTEXT_PATHS_MAX, len(paths)))
    budget = [CONTEXT_INPUT_TOTAL]
    parts = [part for part in (_path_section(wt, rev, path, budget) for path in paths) if part]
    if not parts:
        return b''
    return b'\n' + _section_header() + b''.join(parts) + SECTION_END

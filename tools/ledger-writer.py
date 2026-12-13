#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""One private, owned writer lease for managed Source-ledger appends.

This module is the single shared implementation behind both managed
writers of ``coord/reports/ledger.jsonl``: the engine's ``ledger_add``
and the stock post-merge hook embed the exact same bytes
(``tools/embed-ledger-writer.py`` injects this file into
``unio-install.sh`` twice), so hook and engine appends serialize on one
private lease: ``coord/.locks/ledger-writer.lock`` — a separate regular
file owned by the current user, mode 0600, opened with O_NOFOLLOW and
validated (regular file, single link, owner, mode), with the open
descriptor's identity re-checked against the path, mirroring the
runtime lock pattern of the lead-session lease. A legacy
group/world-readable lease is repaired only under the acquired
exclusive lease, and only if the repair really establishes privacy —
a held legacy lease is refused like any held lease, never chmod'ed
through, and a repair that cannot make the lease private refuses the
append. The lease's identity is
independent of the journal's inode: a later recovery that replaces the
journal keeps the same lock file, so writer exclusion survives journal
replacement. Binaries installed before this lease existed, unmanaged
processes and custom hooks stay outside this guarantee.

Subcommands (argv after the program):

  append-row ROOT ROW                 engine append of one pre-serialized row
  append-merge ROOT WORKER SUBJECT    stock post-merge event, encoded here

``append-merge`` encodes the event with json.dumps, so valid subjects —
Windows paths, quotes, tabs, backslashes — round-trip exactly and every
row is one complete JSON object; event material never passes through
shell evaluation, it travels as argv. Appends happen whole, in one
write, under the lease. ``UNIO_LEDGER_LOCK_WAIT`` bounds the wait for
the lease: whole seconds, 0 (non-blocking) through 600, default 10;
invalid or excessively long values are refused immediately. Every
refusal prints explicit evidence on stderr (``NOT logged`` plus the
lease or journal path) and exits 1; the caller decides how that
surfaces — the engine takes the nonzero exit, the stock hook reports
``merge completed but NOT logged`` and still exits 0, so a journal
refusal never undoes a completed Git merge or pretends it was logged.
"""
import errno
import fcntl
import json
import os
import stat
import sys
import time
from datetime import datetime

DEFAULT_WAIT = 10
MAX_WAIT = 600
POLL_SECONDS = 0.05
BUSY = 'busy-wait'


def emit(text):
    sys.stderr.write(text + '\n')


def clean_text(value):
    # argv round-trips non-UTF-8 bytes through surrogateescape; keep the
    # engine's json_str_encode behavior: U+FFFD, never raw non-UTF-8 bytes.
    return value.encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')


def lock_path(root):
    return os.path.join(root, 'coord', '.locks', 'ledger-writer.lock')


def parse_wait():
    raw = os.environ.get('UNIO_LEDGER_LOCK_WAIT') or str(DEFAULT_WAIT)
    if not (raw.isascii() and raw.isdigit()):
        return None, ('UNIO_LEDGER_LOCK_WAIT must be a whole number of seconds'
                      " (0-%d), got '%s'" % (MAX_WAIT, raw))
    wait = int(raw)
    if wait > MAX_WAIT:
        return None, ('UNIO_LEDGER_LOCK_WAIT must be a whole number of seconds'
                      " (0-%d), got '%s'" % (MAX_WAIT, raw))
    return wait, None


def bounded_flock(fd, wait):
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno not in (errno.EAGAIN, errno.EACCES):
                raise
            if time.monotonic() >= deadline:
                return False
            time.sleep(POLL_SECONDS)


def unsafe_lock(reason):
    return 'unsafe lock path %s (%s)' % reason


def open_lease(root, wait):
    """Create, validate and acquire the private owned writer lease.

    Returns (fd, None) on success, or (None, reason) on refusal; the
    reason BUSY is expanded by the caller into the wait-aware message.
    """
    locks_dir = os.path.join(root, 'coord', '.locks')
    lock = lock_path(root)
    try:
        if os.path.lexists(locks_dir):
            st = os.lstat(locks_dir)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                return None, unsafe_lock((locks_dir, 'symlink or not a directory'))
        os.makedirs(locks_dir, mode=0o700, exist_ok=True)
        st = os.lstat(locks_dir)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return None, unsafe_lock((locks_dir, 'symlink or not a directory'))
    except OSError:
        return None, 'cannot use the lock directory %s' % locks_dir
    try:
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, unsafe_lock((lock, 'symlink'))
        return None, 'cannot open the writer lease at %s' % lock
    problem = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            problem = unsafe_lock((lock, 'not a regular file'))
        elif st.st_nlink != 1:
            problem = unsafe_lock((lock, 'multiple links'))
        elif st.st_uid != os.getuid():
            problem = unsafe_lock((lock, 'owned by another user'))
        elif not bounded_flock(fd, wait):
            problem = BUSY
        elif stat.S_IMODE(st.st_mode) != 0o600:
            # a legacy group/world-readable lease is repaired only after the
            # exclusive lease is acquired, and only if privacy is really
            # established: a repair that cannot make the lease private is a
            # refusal, never a tolerated group/world-readable lease
            os.fchmod(fd, 0o600)  # tighten a legacy group/world-readable lease
            if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
                problem = unsafe_lock((lock, 'cannot make the lease private'))
        if problem is None:
            # rebinding guard: while the lease is held, the open descriptor
            # must still be the file the path names (lead-lease pattern)
            fd_st = os.fstat(fd)
            path_st = os.lstat(lock)
            if path_st.st_ino != fd_st.st_ino or path_st.st_dev != fd_st.st_dev:
                problem = unsafe_lock((lock, 'rebound to a different file'))
    except OSError:
        problem = 'cannot use the writer lease at %s' % lock
    if problem is not None:
        os.close(fd)
        return None, problem
    return fd, None


def append_line(journal, row):
    """Append one row as a single write; returns a refusal reason or None."""
    try:
        fd = os.open(journal, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return 'unsafe journal path %s (symlink)' % journal
        return 'append to %s failed' % journal
    try:
        data = (row + '\n').encode('utf-8')
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        return None
    except OSError:
        return 'append to %s failed' % journal
    finally:
        os.close(fd)


def refuse(hook, detail, journal):
    if hook:
        emit('unio ledger: %s — merge completed but NOT logged to %s' % (detail, journal))
    else:
        emit('unio ledger: refusing append: %s — event NOT logged' % detail)
    return 1


def merge_row(worker, subject):
    return json.dumps({
        'event': 'merge',
        'ts': datetime.now().astimezone().isoformat(timespec='seconds'),
        'worker': clean_text(worker),
        'subject': clean_text(subject),
    }, ensure_ascii=True, separators=(',', ':'))


def main(argv):
    hook = bool(argv) and argv[0] == 'append-merge'
    if len(argv) == 3 and argv[0] == 'append-row':
        root, row = argv[1], argv[2]
    elif len(argv) == 4 and argv[0] == 'append-merge':
        root, row = argv[1], merge_row(argv[2], argv[3])
    else:
        emit('unio ledger: writer usage: append-row ROOT ROW | '
             'append-merge ROOT WORKER SUBJECT')
        return 2
    journal = os.path.join(root, 'coord', 'reports', 'ledger.jsonl')
    if not root or root == '/' or not os.path.isabs(root):
        return refuse(hook, "unsafe ledger root '%s'" % root, journal)
    wait, problem = parse_wait()
    if problem is not None:
        return refuse(hook, problem, journal)
    if not hook:
        if not row:
            return refuse(hook, 'empty event row — one complete JSON object per event', journal)
        if '\n' in row or '\r' in row:
            return refuse(hook, 'event row contains a line break — '
                          'one complete JSON object per event', journal)
    reports = os.path.join(root, 'coord', 'reports')
    try:
        if hook:
            if not os.path.isdir(reports):
                return refuse(hook, 'missing reports directory %s' % reports, journal)
        else:
            os.makedirs(reports, exist_ok=True)
    except OSError:
        return refuse(hook, "cannot use coordination directories under '%s'" % root, journal)
    fd, problem = open_lease(root, wait)
    if problem == BUSY:
        if hook:
            emit('unio ledger: writer lease busy after %ds (%s) — merge completed '
                 'but NOT logged to %s; append the merge row when the lease is free'
                 % (wait, lock_path(root), journal))
        else:
            emit('unio ledger: writer lease at %s busy after %ds — event NOT logged; '
                 'retry when the other writer finishes' % (lock_path(root), wait))
        return 1
    if problem is not None:
        return refuse(hook, problem, journal)
    try:
        problem = append_line(journal, row)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)
    if problem is not None:
        if hook and problem.startswith('append to'):
            return refuse(hook, 'append failed', journal)
        return refuse(hook, problem, journal)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

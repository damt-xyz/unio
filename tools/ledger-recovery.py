#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Apply one staged, digest-confirmed recovery package to the live ledger.

tools/embed-ledger-recovery.py execs this module into a private namespace
of the installer's quality runtime (QUALITY_PY), pre-populated with the
engine's own ``ledger_recovery_plan`` helper, ``safe`` and ``stamp``, and
with ``writer_lease``: a byte-identical embedded copy of
``tools/ledger-writer.py`` (the same source the engine's ledger_add and
the stock post-merge hook embed), so this apply path shares the actual
managed writer lease — same lock file, ownership and identity checks,
same bounded ``UNIO_LEDGER_LOCK_WAIT``.

The lease is held for revalidation, the atomic replacement and the
durable audit. The command refuses unless the project STOP file is set:
applying a recovery is maintenance on a quiesced project, and the STOP
must be one regular file — a directory, symlink or any other
non-regular STOP is unsafe — whose lstat identity is captured before
the lease wait and rechecked after the lease is acquired, directly
before the replacement and directly before any reconciliation, so a
STOP that changes or disappears during the window refuses, cleans the
temporary file, preserves the ledger and reports that a durable
intent record exists. It never runs
on data outside this project's own ``coord/reports/ledger.jsonl`` and
only ever replaces it with the byte-exact archived backup from one
package under ``coord/ledger-recoveries/`` whose receipt was produced by
``ledger-recovery-stage``. Both SHA-256 digests are mandatory and must
still match a freshly recomputed plan (same plan logic as the stage),
so missing, stale, swapped, malformed, symlinked or hardlinked inputs
refuse without a write, and rows appended after staging are never
overwritten: a changed live ledger cannot confirm the plan.

The audit trail is one private ``apply.json`` in the package: a durable
``intent`` record is written (and fsynced) before the replacement, and
the success record replaces it only after the fsynced same-directory
temp has atomically replaced the journal and the journal's directory
sync has succeeded. If that directory sync fails, the result is
``applied_unverified`` and the intent record stays: a repeat reconciles
only after the sync succeeds, so a persistent fsync error can never be
re-reported as a verified success. The same honesty covers a recorded
success: ``already_applied`` is reported only after the package
directory sync confirms the success record is durable, so a persistent
package-dir sync failure keeps the repeat ``applied_unverified`` and
writes no bytes. An interruption between the
two leaves a truthful state: a repeat either reconciles (the journal
already hashes to the backup digest, after re-syncing the directory
and rechecking the STOP identity) or reports exactly what is known.
The staged receipt, the archived copies and the STOP file are never
modified. No ledger row content is ever disclosed; results carry
digests, counts and identities only. The bounded receipt and audit
reads use the same nonblocking, regular-file, private-file and
stable-identity checks as the verified stream reads, and malformed
deeply nested JSON refuses instead of crashing the parser.
"""
import fcntl
import hashlib
import json
import os
import re
import stat
import uuid

SCHEMA_VERSION = 1
PACKAGE_ID_RE = re.compile(r'[0-9a-f]{32}\Z')
SHA256_RE = re.compile(r'[0-9a-f]{64}\Z')
LIMIT = 64 * 1024 * 1024
CHUNK = 64 * 1024
RECEIPT_LIMIT = 64 * 1024
AUDIT_LIMIT = 64 * 1024
AUDIT_NAME = 'apply.json'
PACKAGE_FILES = ('receipt.json', 'ledger.jsonl', 'backup.jsonl')
OK_STATES = ('applied', 'already_applied')


def refuse(reason, package_id=None, **extra):
    result = {
        'schema_version': SCHEMA_VERSION,
        'state': 'refused',
        'reason': reason,
        'package_id': package_id,
    }
    result.update(extra)
    return result


def _identity(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns,
            st.st_ctime_ns, stat.S_IFMT(st.st_mode))


def _stop_identity(root):
    """Return (identity, reason) for the project STOP file.

    The identity belongs to the original regular, non-symlink STOP file;
    a directory, symlink or any other non-regular STOP is unsafe. The
    reason is the refusal reason, or None when the identity is valid.
    """
    try:
        st = os.lstat(os.path.join(root, 'coord', 'STOP'))
    except FileNotFoundError:
        return None, 'stop_not_set'
    except OSError:
        return None, 'unsafe_stop'
    if not stat.S_ISREG(st.st_mode):
        return None, 'unsafe_stop'
    return _identity(st), None


def _stop_unchanged(root, stop_identity):
    """True when STOP is still the same regular file it was first."""
    current, problem = _stop_identity(root)
    return problem is None and current == stop_identity


def _open_verified(path):
    """Open one regular, non-symlink, size-bounded file for verified reads."""
    try:
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) \
            | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0)
        fd = os.open(path, flags)
    except (OSError, ValueError, TypeError):
        return None
    try:
        pre_fd = os.fstat(fd)
        pre_path = os.lstat(path)
        if (stat.S_ISREG(pre_fd.st_mode) and pre_fd.st_size is not None
                and 0 <= pre_fd.st_size <= LIMIT
                and _identity(pre_fd) == _identity(pre_path)):
            return fd, pre_fd, pre_path
    except (OSError, ValueError):
        pass
    try:
        os.close(fd)
    except OSError:
        pass
    return None


def _read_verified(path):
    """Stream one file with pre/post identity checks.

    Returns (digest, bytes, identity) or None on an unsafe or unstable
    input; nothing about the content is exposed beyond its digest.
    """
    opened = _open_verified(path)
    if opened is None:
        return None
    fd, pre_fd, pre_path = opened
    try:
        hasher = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > LIMIT:
                return None
            hasher.update(chunk)
        post_fd = os.fstat(fd)
        post_path = os.lstat(path)
        if (_identity(pre_fd) != _identity(post_fd)
                or _identity(pre_path) != _identity(post_path)
                or _identity(post_fd) != _identity(post_path)
                or post_fd.st_size != total):
            return None
        return hasher.hexdigest(), total, _identity(post_path)
    except OSError:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _read_bounded(path, limit):
    """Read one small private file (receipt, audit) with verified reads.

    The same open discipline and stable-identity checks as
    ``_read_verified``, plus the private-file rules: a nonblocking open
    of one regular, non-symlink, size-bounded file whose identity is
    confirmed private (exactly one link, mode 0600) on the descriptor
    and on the path, and stable across the read.
    """
    try:
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) \
            | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0)
        fd = os.open(path, flags)
    except (OSError, ValueError, TypeError):
        return None
    try:
        pre_fd = os.fstat(fd)
        pre_path = os.lstat(path)
        if (not stat.S_ISREG(pre_fd.st_mode)
                or not _check_private_file(path, pre_fd)
                or not _check_private_file(path, pre_path)
                or _identity(pre_fd) != _identity(pre_path)):
            return None
        data = b''
        while len(data) <= limit:
            chunk = os.read(fd, min(CHUNK, limit + 1 - len(data)))
            if not chunk:
                break
            data += chunk
        post_fd = os.fstat(fd)
        post_path = os.lstat(path)
        if (len(data) > limit
                or _identity(pre_fd) != _identity(post_fd)
                or _identity(pre_path) != _identity(post_path)
                or _identity(post_fd) != _identity(post_path)
                or post_fd.st_size != len(data)):
            return None
        return data
    except (OSError, ValueError):
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _write_file(fd, data):
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _check_private_file(name, st):
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    if st.st_nlink != 1 or stat.S_IMODE(st.st_mode) != 0o600:
        return False
    return True


def _validate_package(package_dir, package_id, expect_ledger, expect_backup):
    """Structural validation of one staged package directory.

    Returns (receipt, reason); exactly one is None.
    """
    try:
        st = os.lstat(package_dir)
    except OSError:
        return None, 'missing_package'
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return None, 'unsafe_package_dir'
    if stat.S_IMODE(st.st_mode) != 0o700:
        return None, 'unsafe_package_dir'
    try:
        entries = {name: os.lstat(os.path.join(package_dir, name))
                   for name in os.listdir(package_dir)}
    except OSError:
        return None, 'unsafe_package_dir'
    allowed = set(PACKAGE_FILES) | {AUDIT_NAME}
    for name, entry in entries.items():
        if name in allowed or (name.startswith('.tmp-')
                               and stat.S_ISREG(entry.st_mode)):
            continue
        return None, 'unexpected_package_contents'
    for name in PACKAGE_FILES:
        if name not in entries:
            return None, 'incomplete_package'
        if not _check_private_file(name, entries[name]):
            return None, 'unsafe_package_file'
    if AUDIT_NAME in entries and not _check_private_file(AUDIT_NAME,
                                                         entries[AUDIT_NAME]):
        return None, 'unsafe_package_file'
    data = _read_bounded(os.path.join(package_dir, 'receipt.json'),
                         RECEIPT_LIMIT)
    if data is None:
        return None, 'receipt_unreadable'
    try:
        receipt = json.loads(data.decode('utf-8'))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, 'receipt_unreadable'
    reason = _validate_receipt(receipt, package_id, expect_ledger, expect_backup)
    if reason is not None:
        return None, reason
    return receipt, None


def _validate_receipt(receipt, package_id, expect_ledger, expect_backup):
    """Bind the staged receipt to this invocation's confirmed digests."""
    if not isinstance(receipt, dict) or receipt.get('schema_version') != 1:
        return 'receipt_not_staging'
    if (receipt.get('package_id') != package_id
            or receipt.get('action') != 'ledger-recovery-stage'
            or receipt.get('applied') is not False):
        return 'receipt_not_staging'
    expected = receipt.get('expected')
    plan = receipt.get('plan')
    archived = receipt.get('archived')
    if not isinstance(expected, dict) or not isinstance(plan, dict) \
            or not isinstance(archived, dict):
        return 'receipt_not_staging'
    if (expected.get('ledger_sha256') != expect_ledger
            or expected.get('backup_sha256') != expect_backup):
        return 'receipt_digest_mismatch'
    ledger = archived.get('ledger')
    backup = archived.get('backup')
    if not isinstance(ledger, dict) or not isinstance(backup, dict):
        return 'receipt_not_staging'
    if (ledger.get('sha256') != expect_ledger
            or backup.get('sha256') != expect_backup
            or ledger.get('path') != 'ledger.jsonl'
            or backup.get('path') != 'backup.jsonl'):
        return 'receipt_digest_mismatch'
    if not isinstance(ledger.get('bytes'), int) or ledger['bytes'] < 0 \
            or not isinstance(backup.get('bytes'), int) or backup['bytes'] < 0:
        return 'receipt_counts_malformed'
    if plan.get('state') != 'backup_matches_intact_history':
        return 'receipt_not_staging'
    if (plan.get('original_sha256') != expect_ledger
            or plan.get('backup_sha256') != expect_backup):
        return 'receipt_digest_mismatch'
    counts = plan.get('counts')
    if not isinstance(counts, dict):
        return 'receipt_counts_malformed'
    for key in ('total', 'valid', 'malformed'):
        value = counts.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return 'receipt_counts_malformed'
    if counts['total'] != counts['valid'] + counts['malformed']:
        return 'receipt_counts_malformed'
    bad = plan.get('bad_rows_total')
    if not isinstance(bad, int) or isinstance(bad, bool) or bad < 1:
        return 'receipt_counts_malformed'
    return None


def _read_audit(package_dir, package_id, expect_ledger, expect_backup):
    """Read this package's private apply audit, if one exists.

    Returns (audit, reason): (None, None) when no audit was started.
    """
    path = os.path.join(package_dir, AUDIT_NAME)
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, 'audit_unreadable'
    data = _read_bounded(path, AUDIT_LIMIT)
    if data is None:
        return None, 'audit_unreadable'
    try:
        audit = json.loads(data.decode('utf-8'))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, 'audit_unreadable'
    if (not isinstance(audit, dict) or audit.get('schema_version') != 1
            or audit.get('package_id') != package_id
            or audit.get('action') != 'ledger-recovery-apply'
            or audit.get('state') not in ('intent', 'applied')):
        return None, 'audit_unreadable'
    bound = audit.get('package')
    if (not isinstance(bound, dict)
            or bound.get('ledger_sha256') != expect_ledger
            or bound.get('backup_sha256') != expect_backup):
        return None, 'audit_digest_mismatch'
    if audit.get('state') == 'applied':
        replacement = audit.get('replacement')
        if (not isinstance(replacement, dict)
                or replacement.get('ledger_sha256_before') != expect_ledger
                or replacement.get('ledger_sha256_after') != expect_backup
                or not isinstance(audit.get('applied_at'), str)
                or not audit.get('applied_at')):
            return None, 'audit_unreadable'
    return audit, None


def _write_audit(package_dir, package_id, expect_ledger, expect_backup,
                 state, applied_at=None, reconciled=False, ledger_bytes=None,
                 created_at=None):
    """Atomically publish one private, fsynced apply audit record."""
    record = {
        'schema_version': SCHEMA_VERSION,
        'package_id': package_id,
        'action': 'ledger-recovery-apply',
        'state': state,
        'created_at': created_at or stamp(),
        'applied_at': applied_at,
        'reconciled': bool(reconciled),
        'package': {
            'ledger_sha256': expect_ledger,
            'backup_sha256': expect_backup,
        },
        'replacement': {
            'ledger_sha256_before': expect_ledger,
            'ledger_sha256_after': expect_backup,
            'ledger_bytes': ledger_bytes,
        },
    }
    data = json.dumps(record, indent=2, sort_keys=True,
                      ensure_ascii=True).encode('utf-8') + b'\n'
    tmp = os.path.join(package_dir, '.tmp-' + uuid.uuid4().hex)
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | getattr(os, 'O_CLOEXEC', 0), 0o600)
        try:
            os.fchmod(fd, 0o600)
            _write_file(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, os.path.join(package_dir, AUDIT_NAME))
        _fsync_dir(package_dir)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return None
    return record


def _copy_replacement(backup_copy, dest):
    """Stream the archived backup into one fsynced same-dir temp file.

    Returns (digest, bytes) or None; the temp write is verified against
    the source's identity before and after the copy.
    """
    opened = _open_verified(backup_copy)
    if opened is None:
        return None
    src_fd, pre_fd, pre_path = opened
    dest_fd = None
    try:
        dest_fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                          | getattr(os, 'O_CLOEXEC', 0), 0o600)
        os.fchmod(dest_fd, 0o600)
        hasher = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(src_fd, CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > LIMIT:
                return None
            hasher.update(chunk)
            _write_file(dest_fd, chunk)
        post_fd = os.fstat(src_fd)
        post_path = os.lstat(backup_copy)
        if (_identity(pre_fd) != _identity(post_fd)
                or _identity(pre_path) != _identity(post_path)
                or _identity(post_fd) != _identity(post_path)
                or post_fd.st_size != total):
            return None
        os.fsync(dest_fd)
        return hasher.hexdigest(), total
    except OSError:
        return None
    finally:
        try:
            os.close(src_fd)
        except OSError:
            pass
        if dest_fd is not None:
            try:
                os.close(dest_fd)
            except OSError:
                pass


def ledger_recovery_apply(root, package_id, expect_ledger_sha256,
                          expect_backup_sha256):
    """Replace the live ledger from one staged, revalidated package."""
    if not isinstance(expect_ledger_sha256, str) \
            or not SHA256_RE.fullmatch(expect_ledger_sha256):
        return refuse('invalid_expected_ledger_digest')
    if not isinstance(expect_backup_sha256, str) \
            or not SHA256_RE.fullmatch(expect_backup_sha256):
        return refuse('invalid_expected_backup_digest')
    if not isinstance(package_id, str) or not PACKAGE_ID_RE.fullmatch(package_id):
        return refuse('invalid_package_id')
    if not isinstance(root, str) or not root or root == '/' \
            or not os.path.isabs(root):
        return refuse('unsafe_ledger_root')

    stop_identity, problem = _stop_identity(root)
    if problem is not None:
        return refuse(problem, package_id)

    try:
        ledger_path = safe(root, 'coord', 'reports', 'ledger.jsonl')
        package_dir = safe(root, 'coord', 'ledger-recoveries', package_id)
    except (OSError, ValueError, TypeError):
        return refuse('unsafe_package_root', package_id)

    wait, problem = writer_lease['parse_wait']()
    if problem is not None:
        return refuse('invalid_lock_wait', package_id)
    lease_fd, problem = writer_lease['open_lease'](root, wait)
    if problem == writer_lease['BUSY']:
        return refuse('writer_lease_busy', package_id,
                      lock_wait_seconds=wait)
    if problem is not None:
        return refuse('unsafe_writer_lease', package_id, detail=problem)
    try:
        return _apply_under_lease(root, ledger_path, package_dir, package_id,
                                  expect_ledger_sha256, expect_backup_sha256,
                                  stop_identity)
    finally:
        try:
            fcntl.flock(lease_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(lease_fd)
        except OSError:
            pass


def _apply_under_lease(root, ledger_path, package_dir, package_id,
                       expect_ledger, expect_backup, stop_identity):
    if not _stop_unchanged(root, stop_identity):
        # STOP changed, disappeared or lost its regular type while the
        # lease was waited for: the quiesce the operator confirmed is
        # gone, so nothing is validated further, written or reconciled.
        return refuse('stop_changed', package_id)

    receipt, reason = _validate_package(package_dir, package_id,
                                        expect_ledger, expect_backup)
    if reason is not None:
        return refuse(reason, package_id)

    ledger_copy = os.path.join(package_dir, 'ledger.jsonl')
    backup_copy = os.path.join(package_dir, 'backup.jsonl')
    archived_ledger = _read_verified(ledger_copy)
    if archived_ledger is None:
        return refuse('unsafe_or_changed_package', package_id)
    archived_backup = _read_verified(backup_copy)
    if archived_backup is None:
        return refuse('unsafe_or_changed_package', package_id)
    ledger_copy_sha, ledger_copy_bytes, _ = archived_ledger
    backup_copy_sha, backup_copy_bytes, _ = archived_backup
    if ledger_copy_sha == expect_backup and backup_copy_sha == expect_ledger:
        return refuse('swapped_archive_files', package_id)
    if ledger_copy_sha != expect_ledger or backup_copy_sha != expect_backup:
        return refuse('archived_digest_mismatch', package_id)
    receipt_ledger = receipt['archived']['ledger']['bytes']
    receipt_backup = receipt['archived']['backup']['bytes']
    if receipt_ledger != ledger_copy_bytes or receipt_backup != backup_copy_bytes:
        return refuse('archived_bytes_mismatch', package_id)

    live = _read_verified(ledger_path)
    if live is None:
        try:
            os.lstat(ledger_path)
        except FileNotFoundError:
            return refuse('missing_ledger', package_id)
        except OSError:
            pass
        return refuse('unsafe_or_changed_ledger', package_id)
    live_sha, live_bytes, live_identity = live

    audit, reason = _read_audit(package_dir, package_id, expect_ledger,
                                expect_backup)
    if reason is not None:
        return refuse(reason, package_id)

    if audit is not None and audit.get('state') == 'applied':
        if live_sha == expect_backup:
            # The recorded success is only durable once the package
            # directory sync has succeeded: under a persistent sync
            # failure the repeat stays applied_unverified instead of
            # claiming already_applied, and no byte is rewritten.
            try:
                _fsync_dir(package_dir)
            except OSError:
                return {
                    'schema_version': SCHEMA_VERSION,
                    'state': 'applied_unverified',
                    'reason': 'audit_dir_sync_failed',
                    'package_id': package_id,
                }
            return {
                'schema_version': SCHEMA_VERSION,
                'state': 'already_applied',
                'package_id': package_id,
                'package_path': 'coord/ledger-recoveries/' + package_id,
                'ledger_sha256_before': expect_ledger,
                'ledger_sha256_after': expect_backup,
                'ledger_bytes': backup_copy_bytes,
                'reconciled': False,
                'applied_at': audit.get('applied_at'),
            }
        return refuse('ledger_changed_after_apply', package_id)

    if audit is not None and audit.get('state') == 'intent' \
            and live_sha == expect_backup:
        # The replacement happened but the success record was interrupted:
        # reconcile truthfully; the journal already matches the backup.
        if not _stop_unchanged(root, stop_identity):
            return refuse('stop_changed', package_id, intent_recorded=True,
                          ledger_sha256_after=expect_backup)
        try:
            _fsync_dir(os.path.dirname(ledger_path))
        except OSError:
            # The replacement content is still not durable: keep the
            # intent record and refuse to claim a verified success.
            return {
                'schema_version': SCHEMA_VERSION,
                'state': 'applied_unverified',
                'reason': 'replacement_fsync_failed',
                'package_id': package_id,
            }
        applied_at = stamp()
        record = _write_audit(package_dir, package_id, expect_ledger,
                              expect_backup, 'applied',
                              applied_at=applied_at, reconciled=True,
                              ledger_bytes=backup_copy_bytes,
                              created_at=audit.get('created_at'))
        if record is None:
            # The journal was replaced and synced but the durable record
            # of that fact is missing: this is unverified, not a refusal
            # that would claim nothing changed.
            return {
                'schema_version': SCHEMA_VERSION,
                'state': 'applied_unverified',
                'reason': 'audit_write_failed',
                'package_id': package_id,
            }
        return {
            'schema_version': SCHEMA_VERSION,
            'state': 'applied',
            'package_id': package_id,
            'package_path': 'coord/ledger-recoveries/' + package_id,
            'ledger_sha256_before': expect_ledger,
            'ledger_sha256_after': expect_backup,
            'ledger_bytes': backup_copy_bytes,
            'reconciled': True,
            'applied_at': applied_at,
        }

    if audit is not None and audit.get('state') == 'intent' \
            and live_sha != expect_ledger:
        # An intent exists and the journal matches neither digest: the
        # replacement may or may not have happened. Refuse; investigate.
        return refuse('unknown_after_interruption', package_id)

    # Fresh (or superseded-intent) apply: revalidate the live ledger and
    # the archived backup with the same plan logic as the stage.
    plan = ledger_recovery_plan(root, backup_copy)
    if plan.get('state') != 'backup_matches_intact_history':
        return refuse('plan_not_confirmed', package_id)
    if plan.get('original_sha256') != expect_ledger:
        return refuse('stale_ledger_digest', package_id)
    if plan.get('backup_sha256') != expect_backup:
        return refuse('stale_backup_digest', package_id)
    if plan.get('counts') != receipt['plan']['counts'] \
            or plan.get('bad_rows_total') != receipt['plan']['bad_rows_total']:
        return refuse('counts_mismatch', package_id)

    fresh = _read_verified(ledger_path)
    if fresh is None or fresh[0] != expect_ledger or fresh[2] != live_identity:
        return refuse('unsafe_or_changed_ledger', package_id)

    created_at = audit.get('created_at') if audit is not None else None
    intent = _write_audit(package_dir, package_id, expect_ledger,
                          expect_backup, 'intent', created_at=created_at)
    if intent is None:
        return refuse('audit_write_failed', package_id)

    reports_dir = os.path.dirname(ledger_path)
    tmp = os.path.join(reports_dir, '.ledger-apply-' + uuid.uuid4().hex)
    copied = _copy_replacement(backup_copy, tmp)
    if copied is None or copied[0] != expect_backup \
            or copied[1] != backup_copy_bytes:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return refuse('replacement_failed', package_id)
    try:
        current_st = os.lstat(ledger_path)
    except OSError:
        current_st = None
    if current_st is None or _identity(current_st) != live_identity:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return refuse('unsafe_or_changed_ledger', package_id)
    if not _stop_unchanged(root, stop_identity):
        # The quiesce ended while the replacement was copied: clean the
        # temp, preserve the ledger and report the recorded intent.
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return refuse('stop_changed', package_id, intent_recorded=True)
    try:
        os.replace(tmp, ledger_path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return refuse('replacement_failed', package_id)
    try:
        _fsync_dir(reports_dir)
    except OSError:
        # The replacement is not yet durable. Keep the intent record and
        # report an unverified apply: a repeat reconciles only after the
        # directory sync succeeds, so a persistent fsync error can never
        # be re-reported as a verified success.
        return {
            'schema_version': SCHEMA_VERSION,
            'state': 'applied_unverified',
            'reason': 'replacement_fsync_failed',
            'package_id': package_id,
        }
    applied_at = stamp()
    record = _write_audit(package_dir, package_id, expect_ledger,
                          expect_backup, 'applied', applied_at=applied_at,
                          ledger_bytes=backup_copy_bytes,
                          created_at=intent.get('created_at'))
    if record is None:
        return {
            'schema_version': SCHEMA_VERSION,
            'state': 'applied_unverified',
            'reason': 'audit_write_failed',
            'package_id': package_id,
        }
    return {
        'schema_version': SCHEMA_VERSION,
        'state': 'applied',
        'package_id': package_id,
        'package_path': 'coord/ledger-recoveries/' + package_id,
        'ledger_sha256_before': expect_ledger,
        'ledger_sha256_after': expect_backup,
        'ledger_bytes': backup_copy_bytes,
        'reconciled': False,
        'applied_at': applied_at,
    }

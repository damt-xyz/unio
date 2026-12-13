#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Current observation of native run records and operator close-run audit.

Edit this file, then run tools/embed-run-observation.py. See
docs/INTERRUPTED-RUNS.md. Observation entry points only read: they never create
locks, remove pid/ownership files, signal processes, rewrite records or call a
provider. A process that is absent is never reported as an exit code. Explicit
close_run() is a deliberate operator action that acquires the existing worker
lock and writes one separate, atomic, idempotent closure audit record for a
provably inactive previous-boot crashed attempt, keeping Source exit Unknown
and leaving original receipts, results, locks and retry counts untouched.
"""
import datetime
import errno
import fcntl
import hashlib
import json
import math
import os
import re
import stat
import sys
import time
import uuid

SCHEMA_VERSION = 1
DEFAULT_GRACE_SECONDS = 30
MAX_GRACE_SECONDS = 3600
FUTURE_SKEW_SECONDS = 5
RESULT_LIMIT = 4194304
OWNER_LIMIT = 4096
CLOSURE_LIMIT = 8192
RETRY_LIMIT = 262144
CLOSURE_REASON_LIMIT = 1000
MAX_WORKERS = 4096
MAX_RECORDS = 20000
MAX_OWNER_FILES = 4096
MAX_PROC_ENTRIES = 65536
MAX_PRINTED = 50
MAX_JSON_DEPTH = 64
BOOT = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
ATTEMPT_ID = re.compile(r'[0-9a-f]{32}')
SHA256_HEX = re.compile(r'[0-9a-f]{64}')
CLOSURE_KIND = 'operator_close_run'
CLOSURE_KEYS = {'schema_version', 'kind', 'worker', 'task', 'attempt_id', 'recorded_boot_id',
                'closed_boot_id', 'recorded_at', 'recorded_result_sha256', 'source_exit',
                'reason', 'closed_at'}
OWNER_KEYS = {'schema_version', 'boot_id', 'worker', 'task', 'shell_pid', 'shell_start', 'shell_sid',
              'provider_pid', 'provider_sid', 'provider_start'}
PROCESS_STATES = ('not_run', 'running', 'succeeded', 'failed')
DEAD_STATES = ('Z', 'X', 'x')
PROC_ROOT = '/proc'
# Owner evidence that proves the recorded identity no longer runs.
OWNER_GONE = ('absent', 'reused', 'previous_boot')
# Owner evidence from which nothing may be concluded.
OWNER_UNPROVED = ('malformed', 'unreadable', 'unproved', 'session_members')


class Evidence(Exception):
    """Unsafe or malformed evidence; the observation becomes Unknown."""


class CloseRefused(Exception):
    """Operator close-run refused on unsafe, live, ambiguous, or unbound evidence."""


def grace_seconds(environ=None):
    """Return (seconds, None), or (None, reason) for an invalid override."""
    raw = (os.environ if environ is None else environ).get('UNIO_ORPHAN_GRACE_SECONDS')
    if raw is None:
        return DEFAULT_GRACE_SECONDS, None
    if not re.fullmatch(r'[1-9][0-9]{0,3}', raw) or int(raw) > MAX_GRACE_SECONDS:
        return None, 'invalid UNIO_ORPHAN_GRACE_SECONDS (1..3600)'
    return int(raw), None


def _parse_pairs(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError('duplicate key: ' + str(k))
        d[k] = v
    return d


def _reject_constant(value):
    raise ValueError('nonfinite JSON constant')


def _finite_float(text):
    # 1e999 parses as infinity without passing through parse_constant.
    value = float(text)
    if not math.isfinite(value):
        raise ValueError('nonfinite JSON number')
    return value


def _check_depth(text, max_depth=MAX_JSON_DEPTH):
    depth = 0
    in_string = False
    escape = False
    for ch in text:
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if not in_string:
            if ch in ('{', '['):
                depth += 1
                if depth > max_depth:
                    raise ValueError('JSON depth exceeds limit')
            elif ch in ('}', ']'):
                depth -= 1


def _safe_json_loads(data):
    if isinstance(data, (bytes, bytearray)):
        try:
            data = data.decode('utf-8')
        except UnicodeError:
            raise ValueError('invalid UTF-8 encoding')
    elif not isinstance(data, str):
        raise ValueError('invalid JSON data type')
    _check_depth(data)
    try:
        return json.loads(data, object_pairs_hook=_parse_pairs, parse_constant=_reject_constant,
                          parse_float=_finite_float)
    except (ValueError, RecursionError) as exc:
        raise ValueError(str(exc)) from exc


def _ident(value):
    # Exactly the native quality ident() acceptance: no extra length or grammar
    # limit. An unsupported name (for example too long for the filesystem)
    # fails on the actual read and becomes Unknown there.
    return (isinstance(value, str) and bool(value) and value not in ('.', '..') and '..' not in value
            and not value.startswith('-')
            and not any(c.isspace() or ord(c) < 32 or c in '/\\' for c in value))


def _pid_ok(value):
    return type(value) is int and 1 < value <= 999999999


def _tick_ok(value):
    return type(value) is int and 0 <= value <= 2**63


def _plain_dirs(root, parts):
    """Refuse symlinked or special evidence directories below the project."""
    path = root
    for part in parts:
        path = os.path.join(path, part)
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode):
            raise Evidence('evidence directory is a symlink or special file')
    return path


def _read_evidence(path, limit):
    """Read one private-safe regular file; a raised OSError or Evidence is Unknown."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Evidence('evidence is a special or hardlinked file')
        if info.st_size > limit:
            raise Evidence('evidence exceeds its size limit')
        data = b''
        while len(data) <= limit:
            chunk = os.read(fd, limit + 1 - len(data))
            if not chunk:
                break
            data += chunk
        if len(data) > limit:
            raise Evidence('evidence exceeds its size limit')
        return info, data
    finally:
        os.close(fd)


def probe_lock(root, worker, holding=False):
    """Return free/held/unknown, without creating the worker lock."""
    try:
        directory = _plain_dirs(root, ('coord', '.locks'))
    except FileNotFoundError:
        return 'free'
    except (OSError, Evidence):
        return 'unknown'
    try:
        fd = os.open(os.path.join(directory, worker + '.lock'),
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return 'free'
    except OSError:
        return 'unknown'
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return 'unknown'
        if holding:  # This caller's own exclusive lock already excludes a run.
            return 'free'
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 'held'
        except OSError:
            return 'unknown'
        return 'free'
    finally:
        os.close(fd)


def current_boot():
    try:
        with open(os.path.join(PROC_ROOT, 'sys/kernel/random/boot_id'), 'rb') as handle:
            value = handle.read(64).decode('ascii').strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value if BOOT.fullmatch(value) else None


def proc_stat(pid):
    """Return a stat dict, None when absent, or 'unproved' when unreadable."""
    base = os.path.join(PROC_ROOT, str(pid))
    try:
        fd = os.open(os.path.join(base, 'stat'), os.O_RDONLY | os.O_CLOEXEC)
        try:
            raw = os.read(fd, 4096)
            uid = os.fstat(fd).st_uid
        finally:
            os.close(fd)
    except (FileNotFoundError, ProcessLookupError):
        return None
    except OSError:
        return 'unproved'
    end = raw.rfind(b')')
    fields = raw[end + 2:].split() if end >= 0 else []
    if len(fields) < 20:
        return 'unproved'
    try:
        return dict(pid=pid, state=fields[0].decode('ascii', 'replace'), sid=int(fields[3]),
                    start=int(fields[19]), uid=uid)
    except (ValueError, IndexError):
        return 'unproved'


class Scan:
    """One observation pass; shares a bounded process-table read across records."""

    def __init__(self):
        self.boot = current_boot()
        self.now = time.time()
        self.grace, self.grace_error = grace_seconds()
        self._sessions = None

    def sessions(self):
        """Map session id to members (uid-owned, alive), or None when unbounded."""
        if self._sessions is None:
            members = {}
            try:
                with os.scandir(PROC_ROOT) as entries:
                    for count, entry in enumerate(entries):
                        if count >= MAX_PROC_ENTRIES:
                            self._sessions = 'unproved'
                            return self._sessions
                        if not entry.name.isdigit():
                            continue
                        info = proc_stat(int(entry.name))
                        if (isinstance(info, dict) and info['uid'] == os.getuid()
                                and info['state'] not in DEAD_STATES):
                            members.setdefault(info['sid'], []).append(info)
            except OSError:
                self._sessions = 'unproved'
                return self._sessions
            self._sessions = members
        return self._sessions


def _valid_owner(doc):
    if (not isinstance(doc, dict) or set(doc) != OWNER_KEYS
            or type(doc['schema_version']) is not int or doc['schema_version'] != 1):
        return False
    if not isinstance(doc['boot_id'], str) or not BOOT.fullmatch(doc['boot_id']):
        return False
    if not _ident(doc['worker']) or not _ident(doc['task']):
        return False
    if not _pid_ok(doc['shell_pid']) or not _pid_ok(doc['shell_sid']) or not _tick_ok(doc['shell_start']):
        return False
    provider = (doc['provider_pid'], doc['provider_sid'], doc['provider_start'])
    if provider == (None, None, None):
        return True
    return (_pid_ok(provider[0]) and provider[0] == provider[1] and _tick_ok(provider[2])
            and provider[1] != doc['shell_sid'])


def _owner_files(root, worker, task):
    # Task-addressed controls exist only for background runs; the per-worker
    # record is authoritative whenever it is present.
    return (os.path.join(root, 'coord', 'reports', '.owners', worker, task + '.own'),
            os.path.join(root, 'coord', 'reports', task + '.own'))


def _read_owner_file(path, task, expected_worker=None):
    """Read one owner file strictly; returns (doc, digest, state)."""
    try:
        info, data = _read_evidence(path, OWNER_LIMIT)
    except FileNotFoundError:
        return None, None, 'missing'
    except (OSError, Evidence):
        return None, None, 'unreadable'
    digest = hashlib.sha256(data).hexdigest()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        return None, digest, 'unreadable'
    try:
        doc = _safe_json_loads(data)
    except (ValueError, RecursionError):
        return None, digest, 'malformed'
    if not _valid_owner(doc) or doc['task'] != task:
        return None, digest, 'malformed'
    if expected_worker is not None and doc['worker'] != expected_worker:
        return None, digest, 'malformed'
    return doc, digest, 'recorded'


def _read_worker_owner(root, worker, task):
    """Read only the per-worker owner file."""
    try:
        for parent in (('coord', 'reports'), ('coord', 'reports', '.owners'),
                       ('coord', 'reports', '.owners', worker)):
            _plain_dirs(root, parent)
    except FileNotFoundError:
        return None, None, 'missing'
    except (OSError, Evidence):
        return None, None, 'unreadable'
    path = os.path.join(root, 'coord', 'reports', '.owners', worker, task + '.own')
    return _read_owner_file(path, task, expected_worker=worker)


def _read_public_owner(root, task):
    """Read only the task-addressed public owner file (any valid worker)."""
    try:
        _plain_dirs(root, ('coord', 'reports'))
    except FileNotFoundError:
        return None, None, 'missing'
    except (OSError, Evidence):
        return None, None, 'unreadable'
    path = os.path.join(root, 'coord', 'reports', task + '.own')
    return _read_owner_file(path, task, expected_worker=None)


def _read_owner(root, worker, task):
    """Return (doc, digest, state); doc is only set for a well-formed record."""
    try:
        _plain_dirs(root, ('coord', 'reports'))
        for parent in (('coord', 'reports', '.owners'), ('coord', 'reports', '.owners', worker)):
            try:
                _plain_dirs(root, parent)
            except FileNotFoundError:
                break
    except FileNotFoundError:
        return None, None, 'missing'
    except (OSError, Evidence):
        return None, None, 'unreadable'
    for path in _owner_files(root, worker, task):
        doc, digest, state = _read_owner_file(path, task, expected_worker=worker)
        if state == 'missing':
            continue
        return doc, digest, state
    return None, None, 'missing'


def _identity(pid, start, sid):
    """live, reused (pid names another process), absent, or unproved."""
    if pid is None:
        return 'absent'
    info = proc_stat(pid)
    if info is None:
        return 'absent'
    if info == 'unproved':
        return 'unproved'
    if info['start'] != start:
        return 'reused'
    if info['state'] in DEAD_STATES:
        return 'absent'
    if info['uid'] != os.getuid() or info['sid'] != sid:
        return 'reused'
    return 'live'


def owner_state(doc, scan):
    """Classify recorded ownership; a PID number alone never establishes it."""
    if scan.boot is None:
        return 'unproved'
    if doc['boot_id'] != scan.boot:
        return 'previous_boot'
    shell = _identity(doc['shell_pid'], doc['shell_start'], doc['shell_sid'])
    provider = _identity(doc['provider_pid'], doc['provider_start'], doc['provider_sid'])
    if 'live' in (shell, provider):
        return 'live'
    if 'unproved' in (shell, provider):
        return 'unproved'
    # Descendants may outlive both leaders inside the owned sessions. A session
    # whose leader PID was reused has ended, because a PID cannot be reassigned
    # while its session exists; other members stay unproved, never owned.
    sessions = scan.sessions()
    if sessions == 'unproved':
        return 'unproved'
    # A foreground shell's session is the user's terminal, which is not owned.
    owned = [(doc['provider_sid'], provider)]
    if doc['shell_sid'] == doc['shell_pid']:
        owned.append((doc['shell_sid'], shell))
    for sid, status in owned:
        if sid is None or status == 'reused':
            continue
        if any(member['start'] >= doc['shell_start'] and member['pid'] != os.getpid()
               for member in sessions.get(sid, ())):
            return 'session_members'
    return 'reused' if 'reused' in (shell, provider) else 'absent'


def _other_live_owner(root, worker, task, scan):
    """A distinct task's proved owner explains a held worker lock."""
    directory = os.path.join(root, 'coord', 'reports', '.owners', worker)
    try:
        _plain_dirs(root, ('coord', 'reports', '.owners', worker))
        with os.scandir(directory) as entries:
            for count, entry in enumerate(entries):
                if count >= MAX_OWNER_FILES:
                    return False
                other = entry.name[:-4] if entry.name.endswith('.own') else ''
                if not other or other == task or not _ident(other):
                    continue
                doc, _, state = _read_owner(root, worker, other)
                if state == 'recorded' and owner_state(doc, scan) == 'live':
                    return True
    except (OSError, Evidence):
        return False
    return False


def _parse_iso_time(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed.timestamp() if parsed.tzinfo is not None else None


def _reason_ok(value):
    if not isinstance(value, str) or not value.strip():
        return False
    if any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value):
        return False
    try:
        encoded = value.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return len(encoded) <= CLOSURE_REASON_LIMIT


def _valid_closure(doc):
    if (not isinstance(doc, dict) or set(doc) != CLOSURE_KEYS
            or type(doc['schema_version']) is not int or doc['schema_version'] != SCHEMA_VERSION):
        return False
    if doc['kind'] != CLOSURE_KIND:
        return False
    if not _ident(doc['worker']) or not _ident(doc['task']):
        return False
    if not isinstance(doc['attempt_id'], str) or not ATTEMPT_ID.fullmatch(doc['attempt_id']):
        return False
    if not isinstance(doc['recorded_boot_id'], str) or not BOOT.fullmatch(doc['recorded_boot_id']):
        return False
    if not isinstance(doc['closed_boot_id'], str) or not BOOT.fullmatch(doc['closed_boot_id']):
        return False
    if doc['recorded_boot_id'] == doc['closed_boot_id']:
        return False
    if _parse_iso_time(doc['recorded_at']) is None or _parse_iso_time(doc['closed_at']) is None:
        return False
    if (not isinstance(doc['recorded_result_sha256'], str)
            or not SHA256_HEX.fullmatch(doc['recorded_result_sha256'])):
        return False
    if doc['source_exit'] is not None:
        return False
    return _reason_ok(doc['reason'])


def _closure_rel_path(worker, task, attempt_id):
    return os.path.join('coord', 'closures', worker, task, attempt_id + '.json')


def _read_closure(root, worker, task, attempt_id):
    """Read-only lookup of one attempt's closure audit record. Never creates directories."""
    if not _ident(worker) or not _ident(task) or not isinstance(attempt_id, str) or not ATTEMPT_ID.fullmatch(attempt_id):
        return None, None, 'unreadable'
    try:
        directory = _plain_dirs(root, ('coord', 'closures', worker, task))
    except FileNotFoundError:
        return None, None, 'missing'
    except (OSError, Evidence):
        return None, None, 'unreadable'
    path = os.path.join(directory, attempt_id + '.json')
    try:
        info, data = _read_evidence(path, CLOSURE_LIMIT)
    except FileNotFoundError:
        return None, None, 'missing'
    except (OSError, Evidence):
        return None, None, 'unreadable'
    digest = hashlib.sha256(data).hexdigest()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        return None, digest, 'unreadable'
    try:
        doc = _safe_json_loads(data)
    except (ValueError, RecursionError):
        return None, digest, 'malformed'
    if (not _valid_closure(doc) or doc['worker'] != worker
            or doc['task'] != task or doc['attempt_id'] != attempt_id):
        return None, digest, 'malformed'
    return doc, digest, 'recorded'


def _probe_receipt(root, worker, task, attempt_id):
    """Read-only check for an immutable terminal attempt receipt: missing/present/unreadable."""
    try:
        worker_dir = _plain_dirs(root, ('coord', 'results', worker))
    except FileNotFoundError:
        return 'missing'
    except (OSError, Evidence):
        return 'unreadable'
    attempts_dir = os.path.join(worker_dir, task + '.attempts')
    try:
        dinfo = os.lstat(attempts_dir)
    except FileNotFoundError:
        return 'missing'
    except OSError:
        return 'unreadable'
    if not stat.S_ISDIR(dinfo.st_mode):
        return 'unreadable'
    receipt_path = os.path.join(attempts_dir, attempt_id + '.json')
    try:
        rinfo = os.lstat(receipt_path)
    except FileNotFoundError:
        return 'missing'
    except OSError:
        return 'unreadable'
    if not stat.S_ISREG(rinfo.st_mode) or rinfo.st_nlink != 1:
        return 'unreadable'
    return 'present'


def _read_record(root, worker, task):
    """Return (doc, digest); doc is None and digest a reason on bad evidence."""
    try:
        directory = _plain_dirs(root, ('coord', 'results', worker))
        _, data = _read_evidence(os.path.join(directory, task + '.json'), RESULT_LIMIT)
    except (OSError, Evidence) as exc:
        return None, type(exc).__name__
    digest = hashlib.sha256(data).hexdigest()
    try:
        doc = _safe_json_loads(data)
    except (ValueError, RecursionError):
        return None, digest
    if not isinstance(doc, dict) or type(doc.get('schema_version')) is not int or doc['schema_version'] != 1:
        return None, digest
    if doc.get('worker') != worker or doc.get('task') != task:
        return None, digest
    attempt_id = doc.get('attempt_id')
    if attempt_id is not None and (not isinstance(attempt_id, str) or not ATTEMPT_ID.fullmatch(attempt_id)):
        return None, digest
    if 'boot_id' in doc and (not isinstance(doc['boot_id'], str) or not BOOT.fullmatch(doc['boot_id'])):
        return None, digest
    process = doc.get('process')
    if not isinstance(process, dict) or process.get('state') not in PROCESS_STATES:
        return None, digest
    code = process.get('exit_code')
    if code is not None and (type(code) is not int or code < 0):
        return None, digest
    if process['state'] == 'succeeded' and code != 0:
        return None, digest
    if process['state'] == 'failed' and code == 0:
        return None, digest
    if process['state'] in ('running', 'not_run') and code is not None:
        return None, digest
    return doc, digest


def _recorded_time(doc):
    return _parse_iso_time(doc.get('updated_at'))


def _closure_view(closure_doc):
    return dict(kind=closure_doc['kind'], attempt_id=closure_doc['attempt_id'],
                reason=closure_doc['reason'], closed_at=closure_doc['closed_at'],
                recorded_boot_id=closure_doc['recorded_boot_id'],
                closed_boot_id=closure_doc['closed_boot_id'],
                recorded_result_sha256=closure_doc['recorded_result_sha256'],
                source_exit=None)


def _apply_closure(out, root, worker, task, doc, record_digest, scan, owner, owner_boot,
                   closure_doc, receipt_state):
    """Validate closure audit record against current evidence; update out in place."""
    if receipt_state != 'missing':
        out['reasons'].append('closure audit conflicts with terminal receipt evidence')
        return
    if scan.boot is None:
        out['reasons'].append('current boot_id unavailable to verify closure')
        return
    boot_id = doc.get('boot_id')
    if not isinstance(boot_id, str) or boot_id == scan.boot:
        out['reasons'].append('closure audit conflicts with current or unbound boot_id')
        return
    when = _recorded_time(doc)
    if when is None or (scan.now - when) < -FUTURE_SKEW_SECONDS:
        out['reasons'].append('closure audit conflicts with invalid or future recorded time')
        return
    if (closure_doc['recorded_boot_id'] != boot_id
            or closure_doc['recorded_result_sha256'] != record_digest
            or closure_doc['recorded_at'] != doc.get('updated_at')):
        out['reasons'].append('closure audit does not match the recorded start result')
        return
    if owner not in ('missing', 'previous_boot') or (owner == 'previous_boot' and owner_boot != boot_id):
        out['reasons'].append('closure audit conflicts with ownership evidence')
        return
    pub_doc, _, pub_state = _read_public_owner(root, task)
    if pub_state in ('unreadable', 'malformed'):
        out['reasons'].append('public ownership evidence ' + pub_state)
        return
    if pub_state == 'recorded' and pub_doc['worker'] == worker:
        if owner_state(pub_doc, scan) != 'previous_boot' or pub_doc['boot_id'] != boot_id:
            out['reasons'].append('closure audit conflicts with public ownership evidence')
            return
    out.update(state='operator_closed', completion='unknown', interrupted=True, source_exit=None,
               blocks_readiness=True, closure=_closure_view(closure_doc))
    out['reasons'].append('closed by operator after previous-boot crash (reason: %s); Source exit remains Unknown'
                          % closure_doc['reason'])


def _sample(root, worker, task, scan, holding):
    doc, record_digest = _read_record(root, worker, task)
    if doc is None or doc['process']['state'] != 'running':
        return doc, record_digest, (record_digest,), 'free', 'not_applicable', None, None, 'none', 'none'
    lock = probe_lock(root, worker, holding)
    owner_doc, owner_digest, owner = _read_owner(root, worker, task)
    owner_boot = owner_doc['boot_id'] if owner == 'recorded' else None
    if owner == 'recorded':
        owner = owner_state(owner_doc, scan)
    attempt_id = doc.get('attempt_id')
    if isinstance(attempt_id, str) and ATTEMPT_ID.fullmatch(attempt_id):
        closure_doc, closure_digest, closure_state = _read_closure(root, worker, task, attempt_id)
        receipt_state = _probe_receipt(root, worker, task, attempt_id)
    else:
        closure_doc, closure_digest, closure_state = None, None, 'none'
        receipt_state = 'none'
    pub_sig = None
    if closure_state == 'recorded':
        pub_doc, pub_digest, pub_state = _read_public_owner(root, task)
        pub_class = owner_state(pub_doc, scan) if pub_state == 'recorded' and pub_doc['worker'] == worker else pub_state
        pub_sig = (pub_digest, pub_class)
    sig = (record_digest, lock, owner_digest, owner, closure_digest, closure_state, receipt_state, pub_sig)
    return doc, record_digest, sig, lock, owner, owner_boot, closure_doc, closure_state, receipt_state


def _base(worker, task, scan):
    return dict(schema_version=SCHEMA_VERSION, worker=worker, task=task, state='unknown',
                completion='unknown', interrupted=None, source_exit=None,
                recorded_process_state=None, recorded_at=None, recorded_revision=None,
                recorded_attempt_id=None, recorded_boot_id=None,
                worker_lock='not_applicable', owner='not_applicable', grace_seconds=scan.grace,
                detached_processes_ruled_out=False, blocks_readiness=True, closure=None, reasons=[],
                basis='current read-only observation; process.* stays the recorded fact')


def observe(root, worker, task, scan=None, holding=False):
    """Project the current observation. Inputs are never changed."""
    scan = scan or Scan()
    out = _base(worker, task, scan)
    if not _ident(worker) or not _ident(task):
        out['reasons'].append('invalid worker or task identifier')
        return out
    # A startup or exit can cross these reads. Only two identical samples count;
    # a record that became terminal is simply re-read as terminal.
    (doc, record_digest, first, lock, owner, owner_boot,
     closure_doc, closure_state, receipt_state) = _sample(root, worker, task, scan, holding)
    second = None
    for _ in range(3):
        (doc, record_digest, second, lock, owner, owner_boot,
         closure_doc, closure_state, receipt_state) = _sample(root, worker, task, scan, holding)
        if second == first:
            break
        first = second
        second = None
    if second is None:
        out['reasons'].append('evidence changed while observing')
        return out
    if doc is None:
        out['reasons'].append('record unreadable or malformed')
        return out
    process = doc['process']
    recorded = process['state']
    rev = process.get('revision') if isinstance(process.get('revision'), dict) else doc.get('revision')
    commit = rev.get('candidate_commit') if isinstance(rev, dict) else None
    out.update(recorded_process_state=recorded,
               recorded_at=doc.get('updated_at') if isinstance(doc.get('updated_at'), str) else None,
               recorded_revision=commit if isinstance(commit, str) else None,
               recorded_attempt_id=doc.get('attempt_id') if isinstance(doc.get('attempt_id'), str) else None,
               recorded_boot_id=doc.get('boot_id') if isinstance(doc.get('boot_id'), str) else None)
    if recorded != 'running':
        out.update(state='terminal' if recorded != 'not_run' else 'not_run',
                   completion='recorded' if recorded != 'not_run' else 'not_run',
                   source_exit=process.get('exit_code'), blocks_readiness=False, interrupted=False)
        return out
    out.update(worker_lock=lock, owner=owner)
    if lock == 'unknown':
        out['reasons'].append('worker lock unreadable or unsafe')
        return out
    if closure_state in ('unreadable', 'malformed'):
        out['reasons'].append('closure audit record ' + closure_state)
        return out
    if lock == 'held':
        if owner != 'live' and _other_live_owner(root, worker, task, scan):
            if closure_state == 'recorded':
                _apply_closure(out, root, worker, task, doc, record_digest, scan,
                               owner, owner_boot, closure_doc, receipt_state)
                return out
            out.update(state='completion_unknown', interrupted=True if owner in OWNER_GONE else None)
            out['reasons'].append('worker lock is held by another task; no completion recorded here')
            return out
        out.update(state='running', completion='in_progress')
        return out
    if owner == 'live':
        out.update(state='running', completion='in_progress')
        return out
    if owner in OWNER_UNPROVED:
        out['reasons'].append('ownership evidence ' + owner)
        return out
    if scan.grace is None:
        out['reasons'].append(scan.grace_error)
        return out
    when = _recorded_time(doc)
    if when is None:
        out['reasons'].append('recorded time missing or invalid')
        return out
    age = scan.now - when
    if age < -FUTURE_SKEW_SECONDS:
        out['reasons'].append('recorded time is in the future')
        return out
    if closure_state == 'recorded':
        _apply_closure(out, root, worker, task, doc, record_digest, scan,
                       owner, owner_boot, closure_doc, receipt_state)
        return out
    if age < scan.grace:
        out.update(state='pending_grace')
        out['reasons'].append('free lock inside the grace window; a start or exit may be in flight')
        return out
    out.update(state='completion_unknown', interrupted=True if owner in OWNER_GONE else None)
    out['reasons'].append('free worker lock, no recorded end, owner ' + owner)
    return out


def _open_plain_dir_fd(root, parts, create=False, mode=0o700):
    """Open root/parts via pinned O_DIRECTORY|O_NOFOLLOW fds; optional create for parts."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(root, flags)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, mode, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _check_retry_for_close(root, worker, task, attempt_id):
    """Verify retry state does not conflict with closing this exact attempt; never modifies it."""
    try:
        directory = _plain_dirs(root, ('coord', 'retries', task))
    except FileNotFoundError:
        return
    except (OSError, Evidence):
        raise CloseRefused('retry directory is unsafe or unreadable')
    path = os.path.join(directory, 'state.json')
    try:
        _, data = _read_evidence(path, RETRY_LIMIT)
    except FileNotFoundError:
        return
    except (OSError, Evidence):
        raise CloseRefused('retry state is unsafe or unreadable')
    try:
        state = _safe_json_loads(data)
    except (ValueError, RecursionError):
        raise CloseRefused('retry state is malformed')
    if (not isinstance(state, dict) or type(state.get('schema_version')) is not int
            or state['schema_version'] != 1 or state.get('task') != task
            or type(state.get('failed_attempts')) is not int or state['failed_attempts'] < 0
            or type(state.get('retry_granted')) is not bool
            or not isinstance(state.get('latest'), dict)):
        raise CloseRefused('retry state schema is malformed')
    entry = state['latest'].get(worker)
    if entry is None:
        raise CloseRefused('retry state has no attempt binding for worker ' + worker)
    if (not isinstance(entry, dict) or set(entry) != {'id', 'pending', 'failed'}
            or not isinstance(entry['id'], str) or not ATTEMPT_ID.fullmatch(entry['id'])
            or type(entry['pending']) is not bool or type(entry['failed']) is not bool):
        raise CloseRefused('retry attempt entry is malformed')
    if entry['id'] != attempt_id:
        raise CloseRefused('retry state names a different attempt; target attempt is not current')
    if entry['pending'] and entry['failed']:
        raise CloseRefused('retry state has contradictory pending and failed flags')
    if not entry['pending'] and not entry['failed']:
        raise CloseRefused('retry state indicates this attempt ended cleanly')


def _check_owners_for_close(root, worker, task, expected_boot, scan):
    """Verify neither per-worker nor public owner evidence indicates live/conflicting activity."""
    w_doc, _, w_state = _read_worker_owner(root, worker, task)
    if w_state in ('unreadable', 'malformed'):
        raise CloseRefused('per-worker ownership evidence is ' + w_state)
    if w_state == 'recorded':
        st = owner_state(w_doc, scan)
        if st != 'previous_boot':
            raise CloseRefused('per-worker ownership evidence is not from a previous boot: ' + st)
        if w_doc['boot_id'] != expected_boot:
            raise CloseRefused('per-worker ownership boot_id conflicts with recorded start boot_id')
    p_doc, _, p_state = _read_public_owner(root, task)
    if p_state in ('unreadable', 'malformed'):
        raise CloseRefused('public ownership evidence is ' + p_state)
    if p_state == 'recorded':
        if p_doc['worker'] == worker:
            st = owner_state(p_doc, scan)
            if st != 'previous_boot':
                raise CloseRefused('public ownership evidence is not from a previous boot: ' + st)
            if p_doc['boot_id'] != expected_boot:
                raise CloseRefused('public ownership boot_id conflicts with recorded start boot_id')
        elif w_state == 'missing':
            raise CloseRefused('public ownership evidence names another worker while per-worker ownership is absent')


def _validate_close_evidence(root, worker, task, attempt_id, reason, scan):
    """Validate all evidence required to close or replay-close this exact attempt."""
    if scan.boot is None:
        raise CloseRefused('current kernel boot_id is unavailable; cannot prove previous boot')
    try:
        directory = _plain_dirs(root, ('coord', 'results', worker))
    except FileNotFoundError:
        raise CloseRefused('no recorded result for %s / %s' % (worker, task))
    except (OSError, Evidence):
        raise CloseRefused('results directory is unsafe or unreadable')
    result_path = os.path.join(directory, task + '.json')
    try:
        _, data = _read_evidence(result_path, RESULT_LIMIT)
    except FileNotFoundError:
        raise CloseRefused('no recorded result for %s / %s' % (worker, task))
    except (OSError, Evidence):
        raise CloseRefused('result record is unsafe or unreadable')
    record_digest = hashlib.sha256(data).hexdigest()
    doc, parsed_digest = _read_record(root, worker, task)
    if doc is None or parsed_digest != record_digest:
        raise CloseRefused('result record is malformed or changed while reading')
    recorded_attempt = doc.get('attempt_id')
    if not isinstance(recorded_attempt, str) or not ATTEMPT_ID.fullmatch(recorded_attempt):
        raise CloseRefused('result record has no bound attempt_id (unbound evidence)')
    if recorded_attempt != attempt_id:
        raise CloseRefused('recorded attempt_id does not match requested attempt')
    process = doc['process']
    if process['state'] != 'running' or process.get('exit_code') is not None:
        raise CloseRefused('result record is not an open running attempt (state=%s)' % process['state'])
    recorded_boot = doc.get('boot_id')
    if not isinstance(recorded_boot, str) or not BOOT.fullmatch(recorded_boot):
        raise CloseRefused('canonical start result has no bound boot_id (unbound evidence)')
    if recorded_boot == scan.boot:
        raise CloseRefused('attempt belongs to the current boot; only a known previous boot may be closed')
    when = _recorded_time(doc)
    if when is None:
        raise CloseRefused('recorded start time is missing or invalid')
    if (scan.now - when) < -FUTURE_SKEW_SECONDS:
        raise CloseRefused('recorded start time is in the future')
    receipt_state = _probe_receipt(root, worker, task, attempt_id)
    if receipt_state == 'present':
        raise CloseRefused('immutable terminal receipt already exists for this attempt')
    if receipt_state != 'missing':
        raise CloseRefused('attempt receipt evidence is unsafe or unreadable')
    _check_owners_for_close(root, worker, task, recorded_boot, scan)
    _check_retry_for_close(root, worker, task, attempt_id)
    existing, _, closure_state = _read_closure(root, worker, task, attempt_id)
    if closure_state in ('unreadable', 'malformed'):
        raise CloseRefused('existing closure audit record is ' + closure_state)
    if closure_state == 'recorded':
        if (existing['recorded_boot_id'] != recorded_boot
                or existing['recorded_result_sha256'] != record_digest
                or existing['recorded_at'] != doc['updated_at']):
            raise CloseRefused('existing closure audit record conflicts with the recorded start result')
        if existing['reason'] != reason:
            raise CloseRefused('attempt is already closed with a different reason; original audit record preserved')
        return doc, record_digest, existing
    return doc, record_digest, None


def _acquire_worker_lock(root, worker, create=False):
    """Acquire existing worker lock (non-blocking exclusive) via pinned dir_fd; never unlinks it."""
    locks_fd = None
    lock_fd = None
    try:
        locks_fd = _open_plain_dir_fd(root, ('coord', '.locks'), create=create, mode=0o755)
    except FileNotFoundError:
        if not create:
            return None
        raise CloseRefused('worker lock directory is unavailable')
    except OSError:
        raise CloseRefused('worker lock directory is unsafe or unreadable')
    try:
        try:
            lock_fd = os.open(worker + '.lock',
                              os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                              dir_fd=locks_fd)
        except FileNotFoundError:
            if not create:
                return None
            try:
                lock_fd = os.open(worker + '.lock',
                                  os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                                  0o600, dir_fd=locks_fd)
            except OSError:
                raise CloseRefused('worker lock file is unsafe or cannot be created')
        except OSError:
            raise CloseRefused('worker lock file is unsafe or unreadable')
        info = os.fstat(lock_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise CloseRefused('worker lock file is unsafe')
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CloseRefused('worker lock is held; run may be active')
        except OSError:
            raise CloseRefused('cannot acquire worker lock')
        acquired, lock_fd = lock_fd, None
        return acquired
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        os.close(locks_fd)


def _write_closure_atomic(root, worker, task, attempt_id, closure_doc):
    """Publish one separate atomic non-clobbering closure audit record via pinned dir_fd."""
    if not _valid_closure(closure_doc):
        raise CloseRefused('constructed closure audit record is invalid')
    data = json.dumps(closure_doc, sort_keys=True, ensure_ascii=True, indent=2).encode('utf-8') + b'\n'
    if len(data) > CLOSURE_LIMIT:
        raise CloseRefused('closure audit record exceeds size bound')
    try:
        dir_fd = _open_plain_dir_fd(root, ('coord', 'closures', worker, task), create=True, mode=0o700)
    except OSError:
        raise CloseRefused('closure audit directory is unsafe or cannot be created')
    final_name = attempt_id + '.json'
    tmp_name = '.closure-' + uuid.uuid4().hex + '.tmp'
    tmp_created = False
    try:
        tmp_fd = os.open(tmp_name,
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600, dir_fd=dir_fd)
        tmp_created = True
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(tmp_fd, view):]
            os.fsync(tmp_fd)
        finally:
            os.close(tmp_fd)
        try:
            os.link(tmp_name, final_name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except FileExistsError:
            raise CloseRefused('closure audit record appeared concurrently; original bytes preserved')
        except OSError as exc:
            if exc.errno not in (errno.EOPNOTSUPP, errno.EPERM):
                raise
            try:
                os.stat(final_name, dir_fd=dir_fd, follow_symlinks=False)
                raise CloseRefused('closure audit record appeared concurrently; original bytes preserved')
            except FileNotFoundError:
                pass
            os.replace(tmp_name, final_name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            tmp_created = False
        if tmp_created:
            os.unlink(tmp_name, dir_fd=dir_fd)
            tmp_created = False
        os.fsync(dir_fd)
    except CloseRefused:
        raise
    except OSError as exc:
        raise CloseRefused('cannot write closure audit record: ' + str(exc))
    finally:
        if tmp_created:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
        os.close(dir_fd)


def close_run(root, worker, task, attempt_id, reason):
    """Record operator closure of one provably inactive previous-boot crashed attempt.

    Acquires the existing worker lock, rechecks the exact attempt ID and all
    safety/previous-boot invariants under that lock, and writes one separate,
    atomic, idempotent audit record under coord/closures/<worker>/<task>/<attempt>.json.
    Source exit stays None (Unknown); original receipts, results, locks and
    retry counts are preserved untouched.
    """
    if not isinstance(root, str) or not root:
        raise CloseRefused('invalid project root')
    if not _ident(worker) or not _ident(task):
        raise CloseRefused('invalid worker or task identifier')
    if not isinstance(attempt_id, str) or not ATTEMPT_ID.fullmatch(attempt_id):
        raise CloseRefused('invalid attempt id (expected 32 lowercase hex characters)')
    if not _reason_ok(reason):
        raise CloseRefused('reason must be non-empty text (<= %d UTF-8 bytes) without control characters'
                           % CLOSURE_REASON_LIMIT)
    try:
        _plain_dirs(root, ('coord',))
    except (OSError, Evidence):
        raise CloseRefused('project coord directory is missing, unsafe, or unreadable')
    pre_scan = Scan()
    if pre_scan.boot is None:
        raise CloseRefused('current kernel boot_id is unavailable; cannot prove previous boot')
    # Acquire the existing worker lock without creating it when it already exists.
    # If the lock file does not exist yet, run a read-only pre-check first so
    # refused calls never create a stray lock file, then create and lock it and
    # recheck everything under the exclusive lock.
    lock_fd = _acquire_worker_lock(root, worker, create=False)
    if lock_fd is None:
        _validate_close_evidence(root, worker, task, attempt_id, reason, pre_scan)
        lock_fd = _acquire_worker_lock(root, worker, create=True)
    rel_path = _closure_rel_path(worker, task, attempt_id)
    try:
        locked_scan = Scan()
        doc, record_digest, existing = _validate_close_evidence(
            root, worker, task, attempt_id, reason, locked_scan)
        if probe_lock(root, worker, holding=True) != 'free':
            raise CloseRefused('worker lock path is unsafe or unreadable')
        if existing is not None:
            return dict(status='already_closed', path=rel_path, closure=existing)
        closure_doc = {
            'schema_version': SCHEMA_VERSION,
            'kind': CLOSURE_KIND,
            'worker': worker,
            'task': task,
            'attempt_id': attempt_id,
            'recorded_boot_id': doc['boot_id'],
            'closed_boot_id': locked_scan.boot,
            'recorded_at': doc['updated_at'],
            'recorded_result_sha256': record_digest,
            'source_exit': None,
            'reason': reason,
            'closed_at': datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
        }
        _write_closure_atomic(root, worker, task, attempt_id, closure_doc)
        return dict(status='closed', path=rel_path, closure=closure_doc)
    finally:
        os.close(lock_fd)


def close_run_cli(root, worker, task, attempt_id, reason):
    """CLI entry for `unio close-run WORKER TASK ATTEMPT --reason TEXT`."""
    try:
        outcome = close_run(root, worker, task, attempt_id, reason)
    except (CloseRefused, OSError) as exc:
        print('unio close-run: refused: ' + _clean(exc), file=sys.stderr)
        return 2
    cl = outcome['closure']
    if outcome['status'] == 'already_closed':
        print('Already closed (identical replay; original audit record preserved): %s / %s attempt %s'
              % (_clean(cl['worker']), _clean(cl['task']), _clean(cl['attempt_id'])))
        print('Source exit: Unknown; reason: %s' % _clean(cl['reason']))
        print('Audit record: %s' % _clean(outcome['path']))
        return 0
    print('Closed inactive previous-boot attempt: %s / %s attempt %s'
          % (_clean(cl['worker']), _clean(cl['task']), _clean(cl['attempt_id'])))
    print('Source exit: Unknown; boot %s -> %s; reason: %s'
          % (_clean(cl['recorded_boot_id']), _clean(cl['closed_boot_id']), _clean(cl['reason'])))
    print('Audit record: %s' % _clean(outcome['path']))
    return 0


def activity(observation):
    """The existing watch/dashboard activity vocabulary."""
    state = observation['state']
    if state in ('terminal', 'not_run'):
        return observation['recorded_process_state'] or 'Unknown'
    return 'running_recorded' if state in ('running', 'pending_grace') else 'completion_unknown'


def source_exit_text(observation):
    return 'Unknown' if observation['source_exit'] is None else str(observation['source_exit'])


def _clean(value):
    return str(value).encode('unicode_escape').decode('ascii')


def human_lines(observation):
    o = observation
    worker, task = _clean(o['worker']), _clean(o['task'])
    lines = ['Current observation: %s (run %s / %s)' % (o['state'], worker, task),
             'Source exit: %s' % source_exit_text(o),
             'Recorded process state: %s; recorded at: %s; recorded revision: %s' % (
                 _clean(o['recorded_process_state'] or 'Unknown'), _clean(o['recorded_at'] or 'Unknown'),
                 _clean(o['recorded_revision'] or 'Unknown')),
             'Worker lock: %s; owner evidence: %s; interrupted: %s' % (
                 o['worker_lock'], o['owner'], 'Unknown' if o['interrupted'] is None else o['interrupted'])]
    closure = o.get('closure')
    if isinstance(closure, dict):
        lines.append('Operator closure: attempt %s closed at %s (boot %s -> %s); reason: %s' % (
            _clean(closure['attempt_id']), _clean(closure['closed_at']),
            _clean(closure['recorded_boot_id']), _clean(closure['closed_boot_id']),
            _clean(closure['reason'])))
    lines.extend('Reason: ' + _clean(reason) for reason in o['reasons'])
    if o['blocks_readiness'] and o['state'] != 'running':
        lines.extend(['No completion is recorded. This is not exit 0, not a timeout and not acceptance;',
                      'a detached process is not ruled out. Original evidence is unchanged.',
                      'Inspect: unio result %s %s; git -C wt/%s log; unio save inspect --worker %s' % (worker, task, worker, worker),
                      'Continue only through a separately authorized new task ID; nothing is replayed.'])
    return lines


def workers_for(root, task, limit=MAX_WORKERS):
    """Worker names with a record for this task, by direct lookup per worker."""
    found, truncated = [], False
    try:
        directory = _plain_dirs(root, ('coord', 'results'))
        with os.scandir(directory) as entries:
            names = []
            for count, entry in enumerate(entries):
                if count >= limit:
                    truncated = True
                    break
                names.append(entry.name)
    except FileNotFoundError:
        return found, False
    except (OSError, Evidence):
        return found, True
    for name in sorted(names):
        if _ident(name) and os.path.lexists(os.path.join(directory, name, task + '.json')):
            found.append(name)
    return found, truncated


def report_observation(root, task):
    """Print unresolved observations for a task. Returns 0 if any was printed."""
    if not _ident(task):
        return 3
    workers, truncated = workers_for(root, task)
    scan = Scan()
    unresolved = [o for o in (observe(root, worker, task, scan) for worker in workers) if o['blocks_readiness']]
    if not unresolved and not truncated:
        return 3
    if len(unresolved) > 1:
        print('%d workers have an unresolved record for this task; each is shown separately.' % len(unresolved))
    for o in unresolved[:MAX_PRINTED]:
        print('\n'.join(human_lines(o)))
    if len(unresolved) > MAX_PRINTED:
        print('... %d more; see unio watch --once --json' % (len(unresolved) - MAX_PRINTED))
    if truncated:
        print('Observation incomplete: results directory unreadable or over its scan limit.')
    print('No task report file is fabricated by this observation.')
    return 0


def project_observations(root):
    """Return (observations, truncated) for every native record, bounded."""
    out, truncated = [], False
    scan = Scan()
    workers = []
    try:
        directory = _plain_dirs(root, ('coord', 'results'))
        with os.scandir(directory) as entries:
            for count, entry in enumerate(entries):
                if count >= MAX_WORKERS:
                    truncated = True
                    break
                try:
                    if entry.is_dir(follow_symlinks=False):
                        workers.append(entry.name)
                except OSError:
                    truncated = True
    except FileNotFoundError:
        return out, False
    except (OSError, Evidence):
        return out, True
    workers.sort()
    for worker in workers:
        if not _ident(worker):
            continue
        if len(out) >= MAX_RECORDS:
            truncated = True
            break
        tasks = []
        try:
            with os.scandir(os.path.join(directory, worker)) as entries:
                for count, entry in enumerate(entries):
                    if count >= MAX_RECORDS or len(out) + len(tasks) >= MAX_RECORDS:
                        truncated = True
                        break
                    if entry.name.endswith('.json'):
                        tasks.append(entry.name[:-5])
        except OSError:
            truncated = True
            continue
        tasks.sort()
        for task in tasks:
            if len(out) >= MAX_RECORDS:
                truncated = True
                break
            if _ident(task):
                out.append(observe(root, worker, task, scan))
    return out, truncated


def pid_evidence(root, task):
    """Say whether a task's pidfile has proved ownership; never deletes it."""
    path = os.path.join(root, 'coord', 'reports', task + '.pid')
    try:
        _, raw = _read_evidence(path, 32)
    except FileNotFoundError:
        return 'none', None
    except (OSError, Evidence):
        return 'unproved', None
    if not re.fullmatch(rb'[1-9][0-9]{0,8}\n?', raw):
        return 'unproved', None
    pid = int(raw)
    try:
        _, data = _read_evidence(os.path.join(root, 'coord', 'reports', task + '.own'), OWNER_LIMIT)
        doc = _safe_json_loads(data)
    except (OSError, Evidence, ValueError, RecursionError):
        return 'unproved', pid
    if not _valid_owner(doc) or doc['task'] != task or doc['shell_pid'] != pid:
        return 'unproved', pid
    scan = Scan()
    if scan.boot is None:
        return 'unproved', pid
    if doc['boot_id'] != scan.boot:
        return 'not_live', pid
    shell = _identity(doc['shell_pid'], doc['shell_start'], doc['shell_sid'])
    if shell == 'live':
        return 'live', pid
    if shell == 'unproved':
        return 'unproved', pid
    return 'not_live', pid


def _output_activity(root, observation, ambiguous=False):
    """Report log mtime only when the current live provider proves its identity."""
    if ambiguous:
        return 'output activity Unknown'
    recorded = _recorded_time({'updated_at': observation.get('recorded_at')})
    if recorded is None:
        return 'output activity Unknown'
    worker, task = observation['worker'], observation['task']
    owner, _, owner_state = _read_owner(root, worker, task)
    if owner_state != 'recorded' or owner['boot_id'] != current_boot():
        return 'output activity Unknown'
    provider, start, sid = owner['provider_pid'], owner['provider_start'], owner['provider_sid']
    if _identity(provider, start, sid) != 'live':
        return 'output activity Unknown'
    try:
        runtime_path = os.path.join(PROC_ROOT, str(provider), 'fd', '1')
        runtime_before = os.stat(runtime_path)
        reports = _plain_dirs(root, ('coord', 'reports'))
        log_path = os.path.join(reports, task + '.log')
        fd = os.open(log_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            runtime_after = os.stat(runtime_path)
        finally:
            os.close(fd)
    except (OSError, Evidence):
        return 'output activity Unknown'
    if _identity(provider, start, sid) != 'live':
        return 'output activity Unknown'
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size <= 0
            or not stat.S_ISREG(runtime_before.st_mode) or not stat.S_ISREG(runtime_after.st_mode)
            or (info.st_dev, info.st_ino) != (runtime_before.st_dev, runtime_before.st_ino)
            or (info.st_dev, info.st_ino) != (runtime_after.st_dev, runtime_after.st_ino)):
        return 'output activity Unknown'
    now = time.time()
    if info.st_mtime < recorded or info.st_mtime > now:
        return 'output activity Unknown'
    age = now - info.st_mtime
    quiet = ' (quiet)' if age >= 120 else ''
    return 'last log update: %d seconds ago%s' % (int(age), quiet)


def status_lines(root):
    """Human status section: owned observation, not raw PID or process names."""
    observations, truncated = project_observations(root)
    running = [o for o in observations if o['state'] == 'running']
    orphans = [o for o in observations if o['state'] == 'completion_unknown']
    closed = [o for o in observations if o['state'] == 'operator_closed']
    other = [o for o in observations if o['state'] in ('unknown', 'pending_grace')]
    lines = []
    for o in running[:MAX_PRINTED]:
        state, pid = pid_evidence(root, o['task'])
        where = ' (background, pid %d)' % pid if state == 'live' else ''
        ambiguous = truncated or sum(row['task'] == o['task'] for row in running) > 1
        activity = _output_activity(root, o, ambiguous)
        lines.append('  %s / %s%s — %s — tail: unio tail -f %s' % (_clean(o['worker']), _clean(o['task']), where, activity, _clean(o['task'])))
    if not running:
        lines.append('  (none)')
    lines.append('  Completion unknown (possibly interrupted; Source exit Unknown): %d' % len(orphans))
    for o in orphans[:MAX_PRINTED]:
        lines.append('    %s / %s — inspect: unio report %s' % (_clean(o['worker']), _clean(o['task']), _clean(o['task'])))
    if closed:
        lines.append('  Operator-closed (previous boot; Source exit Unknown): %d' % len(closed))
        for o in closed[:MAX_PRINTED]:
            cl = o.get('closure') or {}
            lines.append('    %s / %s (attempt %s) — closed: %s' % (
                _clean(o['worker']), _clean(o['task']), _clean(cl.get('attempt_id', 'unknown')),
                _clean(cl.get('reason', ''))))
    if other:
        lines.append('  Observation Unknown or inside grace: %d' % len(other))
        for o in other[:MAX_PRINTED]:
            lines.append('    %s / %s — %s' % (_clean(o['worker']), _clean(o['task']), o['state']))
    if truncated:
        lines.append('  Observation incomplete: scan limit reached or results unreadable (Unknown).')
    return lines

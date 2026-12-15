#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Unio self-upgrade installation transaction and one-step rollback.

Installed as $CONF_DIR/lib/unio_upgrade_files.py beside unio_upgrade.py
(the CLI and fetch half, which imports this module by exact file path under
python3 -I -S -B). Standard library only; nothing runs at import.

upgrade(installer, *, conf, binary, completion, current, target, root=None)
  The installer file is already downloaded and digest-checked upstream and
  stays valid until this call returns. It is run once with bash into an
  empty private temporary HOME/UNIO_BIN_DIR/UNIO_CONF_DIR/UNIO_COMPLETION_DIR
  (a fresh environment; no inherited UNIO_* overrides). Nothing else is ever
  executed on behalf of a user or agent. The staged command must report
  exactly `target` via `unio version`, and `target` must be plain X.Y.Z and
  strictly newer than `current`. While the exclusive lock is held the
  installed command itself is re-probed and must still report `current`, so
  a second stale invocation cannot clobber a newer installation or undo a
  good backup. An explicit manifest of the generated lib,
  legal, binary and completion files plus ONLY missing templates is then
  installed with atomic per-file replacement, binary last, preserving each
  existing destination mode. agents.conf, auth, existing templates, user
  settings and projects are never touched, and no broad removals happen:
  stale files from older releases stay. Paths with spaces and relocated
  installs are supported.

rollback(*, conf, binary, completion, current, root=None)
  Restores the one prior successful upgrade from conf/.unio-rollback/.
  It refuses when no backup exists, when the backup or any installed file
  or its mode changed since the upgrade (exact sha256 and mode
  comparison), when the installed release no longer equals the backup
  target, or when the backup does not identify this exact installation
  (conf/binary/completion paths pinned at upgrade time). Restored keys are
  stable relative names; restore paths are always derived, never read from
  the backup. Restores binary last, removes exactly the files the upgrade
  created, undoes partial restores on errors, and reports uncertainty,
  keeping the backup and snapshot material for manual recovery, if an
  undo itself fails.

Both entry points hold a nonblocking exclusive flock on
conf/.unio-maintenance.lock across the whole operation (the Bash wiring
holds that lock shared for native work commands and lead sessions), and
while locked check the optional project root with real Unio conventions:
every held coord/.locks/*.lock covers local workers, the managed lead
session and review activity. A coord/STOP marker only blocks new project
work, so it deliberately does not refuse this maintenance and is never
modified; an occupied or ambiguous lock file does. A quiet project (no
coord/) and outside-project use (root=None) proceed; sessions are never
started or stopped. Symlinks, non-regular files, relative or traversing
paths and unsafe destinations are refused. Every refusal raises
RuntimeError with a short, safe operator message.

Backup layout under conf/.unio-rollback/ (private, 0700):
  manifest.json  {"schema_version", "from", "to", "created_at", "conf",
                 "binary", "completion", "files": {key: record}}
  files/<key>    pre-upgrade content of each replaced file
Keys: "bin", "completion", "lib/<rel>", "legal/<rel>", "template/<rel>"
(template keys restore under conf/templates/). Records carry existed,
pre/post sha256 and file modes.

Transaction ordering: the complete next backup (file blobs plus a
prewritten manifest) is built and fsynced in private staging
(conf/.unio-rollback.next-*) before anything is installed; files are
then replaced one by one, each undone on error; the backup is published
last by renaming it into the live slot, restoring the prior backup slot
if that rename fails. Any failure before or during publication restores
the pre-upgrade files, modes and the prior successful backup slot. When
an automatic undo itself fails, no recovery material is discarded: the
refusal reports the unknown state and the recovery directory holding the
backup evidence. Crash atomicity across the whole transaction is not
promised; leftovers of interrupted attempts (staging or retired
directories) are never deleted by later runs, because paths are only
cleaned up when the current operation provably created them on a safe
outcome.
"""
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile

SCHEMA_VERSION = 1
MAINTENANCE_LOCK = '.unio-maintenance.lock'
BACKUP_DIR = '.unio-rollback'
MANIFEST_NAME = 'manifest.json'
BACKUP_FILES = 'files'
NEXT_PREFIX = '.unio-rollback.next-'
RETIRED_PREFIX = '.unio-rollback.retired-'
VERSION_RE = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+')
SHA256_RE = re.compile(r'[0-9a-f]{64}')
NAME_RE = re.compile(r'[A-Za-z0-9_+.-]+')
KEY_RE = re.compile(r'(?:lib|legal|template)/[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*')
GROUP_RANK = {'lib': 0, 'legal': 1, 'template': 2, 'completion': 3, 'bin': 4}
COPY_CHUNK = 1024 * 1024
MAX_MANIFEST_FILES = 8192
MAX_INSTALL_BYTES = 512 * 1024 * 1024
MAX_LOCK_PROBES = 512
MANIFEST_MAX_BYTES = 4 * 1024 * 1024
INSTALLER_TIMEOUT = 600
PROBE_TIMEOUT = 60
PROBE_LIMIT = 4096
INSTALLER_OUTPUT_LIMIT = 65536


def _refuse(message):
    raise RuntimeError(message)


class _RecoveryNeeded(RuntimeError):
    """Refusal whose automatic undo is incomplete; material is preserved."""


def _check_version(text, label):
    if not isinstance(text, str) or VERSION_RE.fullmatch(text) is None:
        _refuse(label + ' version must be plain X.Y.Z')


def _version_key(text):
    return tuple(int(part) for part in text.split('.'))


def _lstat(path):
    try:
        return os.lstat(path)
    except OSError:
        return None


def _real_dir(path):
    info = _lstat(path)
    return info is not None and stat.S_ISDIR(info.st_mode)


def _real_file(path):
    info = _lstat(path)
    return info is not None and stat.S_ISREG(info.st_mode)


def _require_abs(path, label):
    if not os.path.isabs(str(path)):
        _refuse(label + ' path must be absolute')
    return os.path.abspath(str(path))


def _root_or_none(root):
    if root is None:
        return None
    text = str(root)
    if text == '':
        return None
    return _require_abs(text, 'project root')


class _MaintenanceLock:
    """Nonblocking exclusive flock on conf/.unio-maintenance.lock."""

    def __init__(self, conf):
        self.conf = conf
        self.path = os.path.join(conf, MAINTENANCE_LOCK)
        self.fd = None

    def __enter__(self):
        if not _real_dir(self.conf):
            _refuse('configuration directory not found or unsafe')
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                         | os.O_CLOEXEC, 0o600)
        except OSError:
            _refuse('maintenance lock unavailable')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            _refuse('another upgrade or maintenance operation is active')
        except OSError:
            os.close(fd)
            _refuse('maintenance lock unavailable')
        self.fd = fd
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
            self.fd = None
        return False


def _project_busy_reason(root):
    """Real Unio busy conventions; None means not busy or no project.

    A coord/STOP marker only blocks the start of new project work, so it is
    deliberately not busy state here and is never modified."""
    if root is None:
        return None
    if not _real_dir(root):
        return 'project root not found or unsafe'
    coord = os.path.join(root, 'coord')
    info = _lstat(coord)
    if info is None:
        return None  # Quiet project: nothing is coordinated here.
    if not stat.S_ISDIR(info.st_mode):
        return 'unsafe project coord directory'
    locks = os.path.join(coord, '.locks')
    info = _lstat(locks)
    if info is None:
        return None
    if not stat.S_ISDIR(info.st_mode):
        return 'unsafe project locks directory'
    try:
        with os.scandir(locks) as entries:
            names = [entry.name for entry in entries]
    except OSError:
        return 'project locks unreadable'
    if len(names) > MAX_LOCK_PROBES:
        return 'too many project lock files'
    for name in sorted(names):
        if not name.endswith('.lock'):
            continue  # Coordinated data such as .owners or slot dirs.
        path = os.path.join(locks, name)
        info = _lstat(path)
        if info is None:
            continue
        if not stat.S_ISREG(info.st_mode):
            # An unusable lock file is ambiguous, never idle (engine
            # lock_probe convention: nonregular locks count as held).
            return 'unsafe project lock file: ' + name
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                         | os.O_CLOEXEC)
        except FileNotFoundError:
            continue
        except OSError:
            return 'project lock unreadable: ' + name
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 'project work is active (lock: ' + name + ')'
            except OSError:
                return 'project lock unreadable: ' + name
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    return None


def _refuse_if_busy(root):
    reason = _project_busy_reason(root)
    if reason is not None:
        _refuse(reason)


def _child_path():
    return os.environ.get('PATH') or '/usr/bin:/bin'


def _run_capped(argv, env, timeout, limit, label, cwd=None):
    """Run a fixed argv with bounded time and output; no shell, no eval."""
    with tempfile.TemporaryFile() as sink:
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                    stdout=sink, stderr=subprocess.STDOUT,
                                    env=env, cwd=cwd)
        except OSError:
            _refuse('cannot run ' + label)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            _refuse(label + ' timed out')
        sink.seek(0)
        data = sink.read(limit + 1)
    if len(data) > limit:
        _refuse(label + ' output too large')
    return code, data


def _run_installer(installer, stage):
    if not _real_file(installer):
        _refuse('installer is missing or not a regular file')
    home = os.path.join(stage, 'home')
    stage_bin = os.path.join(stage, 'bin')
    stage_conf = os.path.join(stage, 'conf')
    stage_comp = os.path.join(stage, 'completion')
    for path in (home, stage_bin, stage_conf, stage_comp):
        os.mkdir(path, 0o700)
    env = {
        'PATH': _child_path(),
        'HOME': home,
        'UNIO_BIN_DIR': stage_bin,
        'UNIO_CONF_DIR': stage_conf,
        'UNIO_COMPLETION_DIR': stage_comp,
    }
    code, _ = _run_capped(['bash', installer], env, INSTALLER_TIMEOUT,
                          INSTALLER_OUTPUT_LIMIT, 'installer', cwd=stage)
    if code != 0:
        _refuse('installer exited with status ' + str(code))
    return stage_conf, stage_bin, stage_comp, home


def _parse_cli_version(out, label):
    lines = out.splitlines()
    first = lines[0] if lines else b''
    match = re.match(rb'Unio ([0-9]+\.[0-9]+\.[0-9]+) \(', first)
    if match is None:
        _refuse(label + ' reported an unrecognized version')
    return match.group(1).decode('ascii')


def _staged_cli_version(stage_bin, stage_home, stage_conf):
    exe = os.path.join(stage_bin, 'unio')
    if not _real_file(exe):
        _refuse('staged command is missing or not a regular file')
    if not os.access(exe, os.X_OK):
        _refuse('staged command is not executable')
    env = {'PATH': _child_path(), 'HOME': stage_home,
           'UNIO_CONF_DIR': stage_conf}
    code, out = _run_capped([exe, 'version'], env, PROBE_TIMEOUT,
                            PROBE_LIMIT, 'staged command')
    if code != 0:
        _refuse('staged command failed to report its version')
    return _parse_cli_version(out, 'staged command')


def _recheck_installed(binary, conf, expected):
    """Under the maintenance lock: the live install must match expected.

    A second, stale invocation of the upgrade wiring must refuse instead
    of undoing or overwriting a newer good installation."""
    if not _real_file(binary):
        _refuse('installed command is missing or not a regular file')
    if not os.access(binary, os.X_OK):
        _refuse('installed command is not executable')
    env = {'PATH': _child_path(), 'UNIO_CONF_DIR': conf}
    home = os.environ.get('HOME')
    if home:
        env['HOME'] = home
    code, out = _run_capped([binary, 'version'], env, PROBE_TIMEOUT,
                            PROBE_LIMIT, 'installed command')
    if code != 0:
        _refuse('installed command failed to report its version')
    installed = _parse_cli_version(out, 'installed command')
    if installed != expected:
        _refuse('installed release is ' + installed
                + ', expected ' + expected)


def _safe_rel_parts(rel, label):
    parts = rel.split('/')
    if not parts or any(part in ('', '.', '..') for part in parts):
        _refuse('unsafe ' + label + ' path')
    for part in parts:
        if part.startswith('.') or NAME_RE.fullmatch(part) is None:
            _refuse('unsafe ' + label + ' path')
    return parts


def _walk_staged(base, label):
    """Bounded scan of regular staged files under one directory."""
    if not _real_dir(base):
        _refuse('staged ' + label + ' tree is missing or unsafe')
    found = []
    total = 0
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames.sort()
        for name in sorted(dirnames):
            if not _real_dir(os.path.join(dirpath, name)):
                _refuse('staged ' + label + ' directory is a symlink or special file')
        for name in filenames:
            path = os.path.join(dirpath, name)
            info = _lstat(path)
            if info is None or not stat.S_ISREG(info.st_mode):
                _refuse('staged ' + label + ' file is a symlink or special file')
            rel = os.path.relpath(path, base)
            parts = _safe_rel_parts(rel, 'staged ' + label)
            total += info.st_size
            found.append((rel, parts, path, info))
    return found, total


def _scan_stage(stage_conf, stage_bin, stage_comp, conf, binary, completion):
    """Explicit manifest: lib, legal, binary, completion, missing templates."""
    entries = []
    total = 0
    for group in ('lib', 'legal', 'template'):
        dest_group = 'templates' if group == 'template' else group
        found, size = _walk_staged(os.path.join(stage_conf, dest_group),
                                   group)
        total += size
        for rel, parts, path, info in found:
            key = group + '/' + rel
            dest = os.path.join(conf, dest_group, *parts)
            if group == 'template' and os.path.lexists(dest):
                continue  # Never touch an existing template.
            entries.append({
                'key': key, 'group': group, 'src': path, 'dest': dest,
                'base': conf, 'chain_parts': [dest_group] + parts[:-1],
                'managed': True,
                'staged_mode': info.st_mode & 0o7777,
            })
    for key, src, dest in (('completion', os.path.join(stage_comp, 'unio'),
                            completion),
                           ('bin', os.path.join(stage_bin, 'unio'), binary)):
        if not _real_file(src):
            _refuse('staged ' + key + ' file is missing or not a regular file')
        info = _lstat(src)
        total += info.st_size
        entries.append({
            'key': key, 'group': key, 'src': src, 'dest': dest,
            'base': None, 'chain_parts': None, 'managed': False,
            'staged_mode': info.st_mode & 0o7777,
        })
    if len(entries) > MAX_MANIFEST_FILES:
        _refuse('staged install is unreasonably large')
    if total > MAX_INSTALL_BYTES:
        _refuse('staged install is unreasonably large')
    return entries


def _check_existing_chain(base, parts, label):
    """Existing components must be real directories; missing ones are fine."""
    path = base
    for part in parts:
        path = os.path.join(path, part)
        info = _lstat(path)
        if info is None:
            return
        if not stat.S_ISDIR(info.st_mode):
            _refuse('unsafe destination directory for ' + label)


def _managed_mkdirs(base, parts, label):
    """Create missing directories inside the managed conf tree, one by one."""
    path = base
    for part in parts:
        path = os.path.join(path, part)
        info = _lstat(path)
        if info is None:
            try:
                os.mkdir(path, 0o755)
            except OSError:
                _refuse('cannot create destination directory for ' + label)
        elif not stat.S_ISDIR(info.st_mode):
            _refuse('unsafe destination directory for ' + label)


def _ensure_parent_dir(parent, label):
    """Create the destination parent; refuse unsafe existing components."""
    missing = []
    cur = parent
    while True:
        info = _lstat(cur)
        if info is not None:
            if not stat.S_ISDIR(info.st_mode):
                _refuse('unsafe destination directory for ' + label)
            break
        missing.append(cur)
        cur, tail = os.path.split(cur)
        if not tail:
            _refuse('unsafe destination directory for ' + label)
    for path in reversed(missing):
        try:
            os.mkdir(path, 0o755)
        except OSError:
            _refuse('cannot create destination directory for ' + label)


def _fsync_dir(path):
    """Best-effort directory fsync so rename entries survive a crash."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _fsync_tree(root):
    """Best-effort fsync of every file and directory under root."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in sorted(filenames):
            try:
                fd = os.open(os.path.join(dirpath, name),
                             os.O_RDONLY | os.O_CLOEXEC)
            except OSError:
                continue
            try:
                os.fsync(fd)
            except OSError:
                pass
            finally:
                os.close(fd)
        _fsync_dir(dirpath)


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        while True:
            chunk = handle.read(COPY_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_or_refuse(path, label):
    try:
        return _sha256_file(path)
    except OSError:
        _refuse('cannot read ' + label)


def _copy_and_hash(src, dst):
    digest = hashlib.sha256()
    with open(src, 'rb') as inp, open(dst, 'xb') as out:
        while True:
            chunk = inp.read(COPY_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            out.write(chunk)
        out.flush()
        os.fsync(out.fileno())
    return digest.hexdigest()


def _validate_destinations(entries):
    for entry in entries:
        dest = entry['dest']
        info = _lstat(dest)
        if info is not None and not stat.S_ISREG(info.st_mode):
            _refuse('unsafe destination for ' + entry['key'])
        if info is not None:
            entry['existed'] = True
            entry['pre_mode'] = info.st_mode & 0o7777
            entry['mode'] = entry['pre_mode']
        else:
            entry['existed'] = False
            entry['pre_mode'] = None
            entry['mode'] = entry['staged_mode']
        entry['post_sha256'] = _sha256_or_refuse(entry['src'],
                                                   entry['key'])
        if entry['managed']:
            _check_existing_chain(entry['base'], entry['chain_parts'],
                                  entry['key'])
        else:
            _ensure_parent_dir(os.path.dirname(dest), entry['key'])
    entries.sort(key=lambda e: (GROUP_RANK[e['group']], e['key']))
    return entries


def _replace_file(src, dest, mode, label):
    """Atomic per-file replacement via a temp file in the destination dir."""
    parent = os.path.dirname(dest)
    fd, tmp = tempfile.mkstemp(prefix='.unio-upgrade-tmp-', dir=parent)
    try:
        with os.fdopen(fd, 'wb') as out, open(src, 'rb') as inp:
            shutil.copyfileobj(inp, out, COPY_CHUNK)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, dest)
        tmp = None
    except OSError:
        _refuse('cannot replace ' + label)
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _replace_one(entry):
    dest = entry['dest']
    info = _lstat(dest)
    if info is not None and not stat.S_ISREG(info.st_mode):
        _refuse('unsafe destination for ' + entry['key'])
    if entry['managed']:
        _managed_mkdirs(entry['base'], entry['chain_parts'], entry['key'])
    _replace_file(entry['src'], dest, entry['mode'], entry['key'])


def _undo_install(done, backup_files_root):
    """Restore pre-upgrade state for already-replaced entries; report gaps."""
    failures = []
    for entry in reversed(done):
        try:
            if entry['existed']:
                blob = os.path.join(backup_files_root, entry['key'])
                _replace_file(blob, entry['dest'], entry['pre_mode'],
                              entry['key'])
            else:
                os.unlink(entry['dest'])
        except (OSError, RuntimeError):
            failures.append(entry['key'])
    return failures


def _install(entries, backup_files_root):
    done = []
    try:
        for entry in entries:
            _replace_one(entry)
            done.append(entry)
    except (OSError, RuntimeError) as exc:
        failures = _undo_install(done, backup_files_root)
        if failures:
            raise _RecoveryNeeded(
                'upgrade failed; undo incomplete for: '
                + ', '.join(sorted(failures))
                + '; installed release unknown; manual recovery from '
                + os.path.dirname(backup_files_root)) from None
        if isinstance(exc, RuntimeError):
            raise
        _refuse('upgrade failed during file installation; changes undone')


def _prepare_backup(conf):
    """Private staging for the next backup; the live backup is untouched.

    No leftover is ever removed here: unknown paths in conf/ are never
    deleted, only paths this operation itself creates on a safe outcome."""
    backup = os.path.join(conf, BACKUP_DIR)
    if os.path.lexists(backup) and not _real_dir(backup):
        _refuse('unsafe rollback backup path')
    try:
        # Staged beside the live backup so a failed upgrade never touches it.
        return tempfile.mkdtemp(prefix=NEXT_PREFIX, dir=conf)
    except OSError:
        _refuse('cannot create rollback backup staging')


def _copy_pre_state(next_dir, entries):
    files = {}
    for entry in entries:
        record = {'existed': entry['existed'],
                  'post_sha256': entry['post_sha256'],
                  'post_mode': entry['mode']}
        if entry['existed']:
            blob = os.path.join(next_dir, BACKUP_FILES, entry['key'])
            os.makedirs(os.path.dirname(blob), exist_ok=True)
            try:
                record['pre_sha256'] = _copy_and_hash(entry['dest'], blob)
            except OSError:
                _refuse('cannot back up ' + entry['key'])
            record['pre_mode'] = entry['pre_mode']
        files[entry['key']] = record
    return files


def _write_manifest(next_dir, doc):
    """Prewrite the manifest so publication can never fail after a swap."""
    manifest = os.path.join(next_dir, MANIFEST_NAME)
    payload = json.dumps(doc, sort_keys=True, indent=1).encode('utf-8')
    fd, tmp = tempfile.mkstemp(prefix='.manifest-', dir=next_dir)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, manifest)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        _refuse('cannot write rollback backup manifest')
    _fsync_dir(next_dir)


def _publish_backup(conf, next_dir):
    """Swap the fully built next backup into the live slot.

    Returns the retired prior backup for removal by the caller on success.
    On any failure the prior backup is restored to the live slot when
    possible, or its preserved location is reported; nothing is deleted."""
    backup = os.path.join(conf, BACKUP_DIR)
    retired = None
    if os.path.lexists(backup):
        token = os.path.basename(next_dir)[len(NEXT_PREFIX):]
        retired = os.path.join(conf, RETIRED_PREFIX + token)
        if os.path.lexists(retired):
            _refuse('cannot replace the rollback backup')
        try:
            os.rename(backup, retired)
        except OSError:
            _refuse('cannot replace the rollback backup')
    try:
        os.rename(next_dir, backup)
    except OSError:
        if retired is not None:
            try:
                os.rename(retired, backup)
            except OSError:
                _refuse('cannot replace the rollback backup'
                        + '; prior backup preserved at ' + retired)
        _refuse('cannot replace the rollback backup')
    _fsync_dir(conf)
    return retired


def _dest_for_key(key, conf, binary, completion):
    if key == 'bin':
        return binary
    if key == 'completion':
        return completion
    if key.startswith('lib/') or key.startswith('legal/'):
        parts = _safe_rel_parts(key, 'backup')
        return os.path.join(conf, *parts)
    if key.startswith('template/'):
        parts = _safe_rel_parts(key, 'backup')
        return os.path.join(conf, 'templates', *parts[1:])
    _refuse('unknown backup key')


def _load_manifest(backup, conf, binary, completion):
    manifest = os.path.join(backup, MANIFEST_NAME)
    if not _real_file(manifest):
        _refuse('no rollback backup available')
    info = os.lstat(manifest)
    if info.st_size > MANIFEST_MAX_BYTES:
        _refuse('rollback backup manifest is corrupt')
    try:
        with open(manifest, 'rb') as handle:
            doc = json.loads(handle.read(MANIFEST_MAX_BYTES + 1))
    except (OSError, ValueError):
        _refuse('rollback backup manifest is corrupt')
    if not isinstance(doc, dict) or doc.get('schema_version') != SCHEMA_VERSION:
        _refuse('rollback backup manifest is unsupported')
    _check_version(doc.get('from'), 'backup source')
    _check_version(doc.get('to'), 'backup target')
    for label, value in (('conf', conf), ('binary', binary),
                        ('completion', completion)):
        if doc.get(label) != value:
            _refuse('backup does not match this installation')
    files = doc.get('files')
    if not isinstance(files, dict) or not files or len(files) > MAX_MANIFEST_FILES:
        _refuse('rollback backup manifest is corrupt')
    if 'bin' not in files:
        _refuse('rollback backup manifest is corrupt')

    def _mode(value):
        return isinstance(value, int) and 0 <= value <= 0o7777

    for key, record in files.items():
        if not isinstance(key, str) or (
                KEY_RE.fullmatch(key) is None
                and key not in ('bin', 'completion')):
            _refuse('rollback backup manifest is corrupt')
        if not isinstance(record, dict):
            _refuse('rollback backup manifest is corrupt')
        existed = record.get('existed')
        if not isinstance(existed, bool):
            _refuse('rollback backup manifest is corrupt')
        if not isinstance(record.get('post_sha256'), str) \
                or SHA256_RE.fullmatch(record['post_sha256']) is None:
            _refuse('rollback backup manifest is corrupt')
        if existed and (not isinstance(record.get('pre_sha256'), str)
                        or SHA256_RE.fullmatch(record['pre_sha256']) is None):
            _refuse('rollback backup manifest is corrupt')
        if existed and not _mode(record.get('pre_mode')):
            _refuse('rollback backup manifest is corrupt')
        if not _mode(record.get('post_mode')):
            _refuse('rollback backup manifest is corrupt')
        _dest_for_key(key, conf, binary, completion)  # Rejects traversals.
    return doc


def upgrade(installer, *, conf, binary, completion, current, target,
            root=None):
    """Install the staged official release; return the new version string."""
    installer = _require_abs(installer, 'installer')
    if not _real_file(installer):
        _refuse('installer is missing or not a regular file')
    conf = _require_abs(conf, 'configuration')
    binary = _require_abs(binary, 'binary')
    completion = _require_abs(completion, 'completion')
    _check_version(current, 'installed')
    _check_version(target, 'target')
    if _version_key(target) <= _version_key(current):
        _refuse('target release is not newer than the installed release')
    root = _root_or_none(root)
    with _MaintenanceLock(conf):
        _refuse_if_busy(root)
        _recheck_installed(binary, conf, current)
        stage = tempfile.mkdtemp(prefix='unio-upgrade-stage-')
        try:
            stage_conf, stage_bin, stage_comp, stage_home = _run_installer(
                installer, stage)
            staged = _staged_cli_version(stage_bin, stage_home, stage_conf)
            if staged != target:
                _refuse('staged release reports ' + staged
                        + ', expected ' + target)
            entries = _validate_destinations(
                _scan_stage(stage_conf, stage_bin, stage_comp, conf,
                            binary, completion))
            next_dir = _prepare_backup(conf)
            keep_next = False
            try:
                # The whole backup, manifest included, is built and durable
                # before any file is installed, so no failure can leave a
                # new release installed without a usable undo path.
                files = _copy_pre_state(next_dir, entries)
                doc = {
                    'schema_version': SCHEMA_VERSION,
                    'from': current,
                    'to': target,
                    'created_at': datetime.datetime.now(
                        datetime.timezone.utc).isoformat(),
                    'conf': conf,
                    'binary': binary,
                    'completion': completion,
                    'files': files,
                }
                _write_manifest(next_dir, doc)
                _fsync_tree(next_dir)
                _install(entries, os.path.join(next_dir, BACKUP_FILES))
                try:
                    retired = _publish_backup(conf, next_dir)
                except RuntimeError as exc:
                    failures = _undo_install(
                        entries, os.path.join(next_dir, BACKUP_FILES))
                    if failures:
                        raise _RecoveryNeeded(
                            str(exc) + '; undo incomplete for: '
                            + ', '.join(sorted(failures))
                            + '; installed release unknown; manual '
                            + 'recovery from ' + next_dir) from None
                    raise
                next_dir = None  # The new backup now occupies the live slot.
                if retired is not None:
                    shutil.rmtree(retired, ignore_errors=True)
                return target
            except _RecoveryNeeded:
                keep_next = True
                raise
            finally:
                if next_dir is not None and not keep_next:
                    shutil.rmtree(next_dir, ignore_errors=True)
        finally:
            shutil.rmtree(stage, ignore_errors=True)


def _restore(backup, doc, conf, binary, completion):
    files = doc['files']
    ordered = sorted(files, key=lambda k: (
        GROUP_RANK.get(k.split('/')[0] if '/' in k else k, 0), k))
    undo_dir = tempfile.mkdtemp(prefix='unio-rollback-undo-')
    preserved = False
    snapshots = {}
    try:
        for key in ordered:
            dest = _dest_for_key(key, conf, binary, completion)
            snap = os.path.join(undo_dir, 'snap-%05d' % len(snapshots))
            try:
                _copy_and_hash(dest, snap)
            except OSError:
                _refuse('cannot snapshot ' + key)
            snapshots[key] = (snap, files[key]['post_mode'])
        done = []
        try:
            for key in ordered:
                record = files[key]
                dest = _dest_for_key(key, conf, binary, completion)
                if record['existed']:
                    blob = os.path.join(backup, BACKUP_FILES, key)
                    parent = os.path.dirname(dest)
                    if not _real_dir(parent):
                        _refuse('unsafe destination for ' + key)
                    _replace_file(blob, dest, record['pre_mode'], key)
                else:
                    try:
                        os.unlink(dest)
                    except OSError:
                        _refuse('cannot remove ' + key)
                done.append(key)
        except (OSError, RuntimeError):
            failures = []
            for key in reversed(done):
                snap, mode = snapshots[key]
                dest = _dest_for_key(key, conf, binary, completion)
                try:
                    _replace_file(snap, dest, mode, key)
                except (OSError, RuntimeError):
                    failures.append(key)
            if failures:
                # Keep every piece of recovery material in place.
                preserved = True
                _refuse('rollback failed; undo incomplete for: '
                        + ', '.join(sorted(failures))
                        + '; installed release unknown; manual recovery from '
                        + backup)
            raise
    finally:
        if not preserved:
            shutil.rmtree(undo_dir, ignore_errors=True)


def rollback(*, conf, binary, completion, current, root=None):
    """Restore the prior successful upgrade; return the restored version."""
    conf = _require_abs(conf, 'configuration')
    binary = _require_abs(binary, 'binary')
    completion = _require_abs(completion, 'completion')
    _check_version(current, 'installed')
    root = _root_or_none(root)
    with _MaintenanceLock(conf):
        _refuse_if_busy(root)
        # A stale invocation must not undo a good, newer backup.
        _recheck_installed(binary, conf, current)
        backup = os.path.join(conf, BACKUP_DIR)
        if not _real_dir(backup):
            _refuse('no rollback backup available')
        doc = _load_manifest(backup, conf, binary, completion)
        if current != doc['to']:
            _refuse('installed release does not match the backup')
        files = doc['files']
        for key, record in files.items():
            dest = _dest_for_key(key, conf, binary, completion)
            info = _lstat(dest)
            if info is None or not stat.S_ISREG(info.st_mode) \
                    or (info.st_mode & 0o7777) != record['post_mode'] \
                    or _sha256_or_refuse(dest, key) \
                    != record['post_sha256']:
                _refuse('installed files changed since the upgrade')
            if record['existed']:
                blob = os.path.join(backup, BACKUP_FILES, key)
                if not _real_file(blob) \
                        or _sha256_or_refuse(blob, key) \
                        != record['pre_sha256']:
                    _refuse('backup data changed for ' + key)
        _restore(backup, doc, conf, binary, completion)
        shutil.rmtree(backup, ignore_errors=True)
        _fsync_dir(conf)
        return doc['from']

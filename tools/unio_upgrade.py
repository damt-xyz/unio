#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; additional terms: NOTICE.
"""Unio self-upgrade CLI: latest-release check, bounded fetch, notice cache.

Installed as $CONF_DIR/lib/unio_upgrade.py and invoked by the frozen wiring:

  python3 -I -S -B "$CONF_DIR/lib/unio_upgrade.py" --conf "$CONF_DIR"
      --bin "$running_executable" --completion "$completion_file"
      --current "$UNIO_VERSION" --root "$optional_project_root" COMMAND [--check]

Commands: `upgrade` (optionally `--check`), `rollback`, `notice` (internal,
called by interactive help/doctor/resume only) and `notice-refresh` (internal
detached refresher). No automatic upgrade ever runs from here.

This module owns check/fetch/cache/notice only. The actual install/rollback
transaction lives in the sibling unio_upgrade_files.py, imported by exact
path in isolated mode (never by package or subprocess). The wiring holds
flock SHARED on $CONF_DIR/.unio-maintenance.lock during native work; the
files module takes the nonblocking EXCLUSIVE lease plus the busy check. The
installer handed to the files module is already downloaded here, checksum
verified and staged to a temp path valid until that call returns.

Network contract (fixed, no bypass):
- Latest stable metadata comes only from the fixed official GitHub API URL
  https://api.github.com/repos/damt-xyz/unio/releases/latest over HTTPS.
- The release tag must be a canonical exact vX.Y.Z, published non-draft and
  non-prerelease; anything else is refused.
- Only the exact unio-install.sh and SHA256SUMS assets are fetched, from the
  fixed official release-download path for that exact tag; redirect hops are
  constrained to official GitHub hosts. Arbitrary download URLs from the
  metadata (browser_download_url) are never used.
- Response sizes and request timeouts are bounded. The SHA256SUMS file must
  carry exactly one well-formed unio-install.sh entry (malformed, duplicate
  or missing entries are refused), the installer digest must match it
  strictly, and GitHub asset sha256 metadata is cross-checked when present.
- No auth, alternate mirrors, endpoint env overrides or shell interpolation.

`upgrade --check` never installs and never downloads installer assets; it
reports current->latest honestly, refuses any downgrade and discloses a
newer local version. `rollback` is fully offline.

Notice: one short available-version line on stderr when a cached newer
version exists; a daily, lock-held, detached silent refresh also caches
failures so a broken network is not re-hit repeatedly. Env switches:
UNIO_CLI_UPDATES_OFF=1 / UNIO_UPGRADE_OFF=1 disable the notice awareness;
UNIO_CLI_UPDATES_OFFLINE=1 / UNIO_UPGRADE_OFFLINE=1 forbid every network
operation including explicit check/install. UNIO_UPGRADE_TIMEOUT bounds each
request (default 15 s, 60 max); UNIO_UPGRADE_MAX_AGE bounds notice cache
freshness (default 86400 s = daily). Error output is always a short safe
operator message: no raw remote content, no paths, no stack traces.
"""
import argparse
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

API_LATEST_URL = 'https://api.github.com/repos/damt-xyz/unio/releases/latest'
RELEASE_DOWNLOAD_BASE = 'https://github.com/damt-xyz/unio/releases/download'
INSTALLER_NAME = 'unio-install.sh'
SUMS_NAME = 'SHA256SUMS'
# Official GitHub endpoints only: API host, release page host and the two
# asset CDN hosts a release download may redirect through.
ALLOWED_HOSTS = frozenset(('api.github.com', 'github.com',
                           'objects.githubusercontent.com',
                           'release-assets.githubusercontent.com'))
METADATA_MAX_BYTES = 262144
SUMS_MAX_BYTES = 65536
INSTALLER_MAX_BYTES = 67108864  # 64 MiB: far above any real installer
CACHE_MAX_BYTES = 65536
CLOCK_SKEW_TOLERANCE = 300.0
UA = 'unio-upgrade/1 (+https://github.com/damt-xyz/unio)'
TAG_RE = re.compile(r'v(\d+)\.(\d+)\.(\d+)$')
VERSION_RE = re.compile(r'(\d+)\.(\d+)\.(\d+)$')
DIGEST_RE = re.compile(r'[0-9a-f]{64}$')
SUMS_LINE_RE = re.compile(r'([0-9a-f]{64})[ ]+(\*?)(\S+)$')
NOTICE_SCHEMA_VERSION = 1
NOTICE_KIND = 'unio-upgrade-notice'
FILES_MODULE_NAME = 'unio_upgrade_files.py'
# Test injection point: exact path of the transaction module.
FILES_PATH_OVERRIDE = None


class UsageError(Exception):
    """Bad invocation; the message is safe to show."""


class FetchError(Exception):
    """Bounded network/metadata failure; the message is safe to show."""


class Refusal(Exception):
    """Deliberate refusal; the message is safe to show."""


def now():
    return datetime.now(timezone.utc)


def iso():
    return now().replace(microsecond=0).isoformat()


def parse_iso(text):
    try:
        stamp = datetime.fromisoformat(text)
        if stamp.tzinfo is None:
            return None
        return stamp
    except (TypeError, ValueError):
        return None


def age_seconds(text):
    stamp = parse_iso(text) if isinstance(text, str) else None
    if stamp is None:
        return None
    delta = (now() - stamp).total_seconds()
    if delta < -CLOCK_SKEW_TOLERANCE:
        return None
    return max(0.0, delta)


def env_int(name, default, low, high):
    raw = os.environ.get(name, '')
    if not raw:
        return default
    try:
        value = int(raw, 10)
    except ValueError:
        return default
    return max(low, min(high, value))


def notice_off():
    return os.environ.get('UNIO_CLI_UPDATES_OFF', '0') == '1' \
        or os.environ.get('UNIO_UPGRADE_OFF', '0') == '1'


def network_offline():
    return os.environ.get('UNIO_CLI_UPDATES_OFFLINE', '0') == '1' \
        or os.environ.get('UNIO_UPGRADE_OFFLINE', '0') == '1'


def request_timeout():
    return env_int('UNIO_UPGRADE_TIMEOUT', 15, 1, 60)


def max_age_seconds():
    return env_int('UNIO_UPGRADE_MAX_AGE', 86400, 60, 604800)


def version_key(text):
    return tuple(int(part) for part in text.split('.'))


def validate_version(text, what='version'):
    if not isinstance(text, str) or VERSION_RE.fullmatch(text) is None:
        raise UsageError('invalid %s %r: expected X.Y.Z' % (what, text))
    return text


def url_allowed(url):
    """Official HTTPS GitHub endpoints only, at every hop including
    redirects: https scheme, no userinfo, host in the fixed allowlist."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme != 'https' or parts.username or parts.password:
        return False
    host = parts.hostname
    return bool(host) and host.lower() in ALLOWED_HOSTS


class _RedirectGuard(HTTPRedirectHandler):
    """Refuses any redirect hop outside the official GitHub hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not url_allowed(newurl):
            raise FetchError('redirect to an unapproved host refused')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = build_opener(_RedirectGuard())


def fetch(url, limit, timeout):
    """Bounded HTTPS fetch of a pre-validated official URL. Returns bytes;
    raises FetchError with a short safe message on any failure. Offline
    switches are enforced here too, so no caller can bypass them."""
    if network_offline():
        raise FetchError('offline mode: the network is disabled by the environment')
    if not url_allowed(url):
        raise FetchError('refused: request URL is not an official GitHub endpoint')
    request = Request(url, headers={'User-Agent': UA})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            data = response.read(limit + 1)
    except FetchError:
        raise
    except (URLError, OSError, ValueError):
        raise FetchError('download failed (network error)')
    if len(data) > limit:
        raise FetchError('download failed (response larger than the allowed bound)')
    return data


def fetch_json(url, timeout):
    data = fetch(url, METADATA_MAX_BYTES, timeout)
    try:
        document = json.loads(data.decode('utf-8'))
    except (ValueError, UnicodeError):
        raise FetchError('release metadata rejected: not readable JSON')
    if not isinstance(document, dict):
        raise FetchError('release metadata rejected: unexpected format')
    return document


def release_facts(document):
    """Strict latest-stable validation: canonical exact vX.Y.Z tag, published
    non-draft non-prerelease. Returns (tag, plain_version)."""
    tag = document.get('tag_name')
    if not isinstance(tag, str):
        raise FetchError('release metadata rejected: missing tag')
    match = TAG_RE.fullmatch(tag)
    if match is None:
        raise FetchError('release metadata rejected: tag is not a stable vX.Y.Z')
    if document.get('draft') is not False or document.get('prerelease') is not False:
        raise FetchError('release metadata rejected: release is draft or prerelease')
    assets = document.get('assets')
    if assets is not None and not isinstance(assets, list):
        raise FetchError('release metadata rejected: malformed asset list')
    return tag, '%s.%s.%s' % match.groups()


def download_url(tag, name):
    return '%s/%s/%s' % (RELEASE_DOWNLOAD_BASE, tag, name)


def asset_digest(document, name):
    """GitHub sha256 asset metadata when present; None when absent. Any
    present-but-malformed digest is a refusal, never a skip."""
    for asset in document.get('assets') or []:
        if not isinstance(asset, dict) or asset.get('name') != name:
            continue
        raw = asset.get('digest')
        if raw is None:
            return None
        value = raw[7:] if isinstance(raw, str) and raw.startswith('sha256:') else raw
        if isinstance(value, str) and DIGEST_RE.fullmatch(value):
            return value
        raise FetchError('release metadata rejected: malformed digest for %s' % name)
    return None


def parse_sums(data):
    """Strict SHA256SUMS parse for the installer entry: exactly one
    well-formed unio-install.sh line; malformed lines, duplicates or a
    missing entry are refusals. Other assets' lines are ignored."""
    try:
        text = data.decode('utf-8')
    except UnicodeError:
        raise FetchError('checksum file rejected: unreadable')
    entries = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = SUMS_LINE_RE.fullmatch(line.strip())
        if match is None:
            raise FetchError('checksum file rejected: malformed entry')
        if match.group(3) == INSTALLER_NAME:
            entries.append(match.group(1))
    if not entries:
        raise FetchError('checksum file rejected: no unio-install.sh entry')
    if len(entries) > 1:
        raise FetchError('checksum file rejected: duplicate unio-install.sh entries')
    return entries[0]


def files_module_path():
    if FILES_PATH_OVERRIDE is not None:
        return Path(FILES_PATH_OVERRIDE)
    return Path(__file__).resolve().with_name(FILES_MODULE_NAME)


def load_files_module():
    """Import the sibling transaction module by exact path (isolated mode:
    no package, no subprocess). Never touches the network."""
    path = files_module_path()
    try:
        if not path.is_file():
            raise Refusal('installation module missing: cannot proceed')
        spec = importlib.util.spec_from_file_location('unio_upgrade_files', path)
        if spec is None or spec.loader is None:
            raise Refusal('installation module unavailable: cannot proceed')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Refusal:
        raise
    except Exception:
        raise Refusal('installation module unreadable: cannot proceed')
    return module


def stage_installer(conf, data):
    """Stage the verified installer bytes to a temp path that stays valid
    across the files-module call; the caller removes it afterwards."""
    try:
        handle, name = tempfile.mkstemp(prefix='unio-upgrade-installer-',
                                        dir=str(conf))
    except OSError:
        handle, name = tempfile.mkstemp(prefix='unio-upgrade-installer-')
    with os.fdopen(handle, 'wb') as handle_out:
        handle_out.write(data)
    return Path(name)


def notice_dir(conf):
    return Path(conf) / 'upgrade'


def notice_cache_path(conf):
    return notice_dir(conf) / 'notice.json'


def _reject_duplicate_keys(pairs):
    seen = set()
    for key, _ in pairs:
        if key in seen:
            raise ValueError('duplicate key')
        seen.add(key)
    return dict(pairs)


def load_notice_cache(conf):
    """Bounded, no-follow, nonblocking read of the notice cache; any
    malformed or oversized document is quiet Unknown, never an error."""
    path = notice_cache_path(conf)
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        meta = os.fstat(handle)
        if not stat.S_ISREG(meta.st_mode) or meta.st_size > CACHE_MAX_BYTES:
            return None
        data = b''
        while len(data) <= CACHE_MAX_BYTES:
            block = os.read(handle, min(65536, CACHE_MAX_BYTES + 1 - len(data)))
            if not block:
                break
            data += block
    except OSError:
        return None
    finally:
        os.close(handle)
    if len(data) > CACHE_MAX_BYTES:
        return None
    try:
        document = json.loads(data.decode('utf-8'),
                             object_pairs_hook=_reject_duplicate_keys)
    except (ValueError, UnicodeError, RecursionError):
        return None
    if not isinstance(document, dict) \
            or document.get('schema_version') != NOTICE_SCHEMA_VERSION \
            or document.get('kind') != NOTICE_KIND:
        return None
    version = document.get('latest_version')
    status = document.get('status')
    checked = document.get('checked_at')
    if version is not None and (not isinstance(version, str)
                                or VERSION_RE.fullmatch(version) is None):
        return None
    if not isinstance(status, str) or len(status) > 64 \
            or any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in status):
        return None
    if not isinstance(checked, str) or parse_iso(checked) is None:
        return None
    return {'latest_version': version, 'status': status, 'checked_at': checked}


def save_notice_cache(conf, version, status):
    """Atomic cache replace through a private temp file in the notice dir.
    Failures are cached too, so repeat requests are avoided."""
    directory = notice_dir(conf)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(prefix='.notice-', dir=str(directory))
    except OSError:
        return False
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as out:
            out.write(json.dumps({'schema_version': NOTICE_SCHEMA_VERSION,
                                  'kind': NOTICE_KIND, 'latest_version': version,
                                  'status': status, 'checked_at': iso()},
                                 indent=2, sort_keys=True) + '\n')
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, notice_cache_path(conf))
        return True
    except OSError:
        return False
    finally:
        if os.path.exists(name):
            with contextlib.suppress(OSError):
                os.unlink(name)


def cached_latest(conf):
    """Fresh cached latest version, or None. Only a fresh, well-formed,
    status-ok entry counts."""
    entry = load_notice_cache(conf)
    if not entry or entry['status'] != 'ok' or not entry['latest_version']:
        return None
    age = age_seconds(entry['checked_at'])
    if age is None or age > max_age_seconds():
        return None
    return entry['latest_version']


def _interactive_entry():
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (ValueError, OSError):
        return False


def spawn_refresh(conf):
    """Short detached silent refresh of the notice cache (never a worker
    invocation); failures are quiet by design."""
    try:
        subprocess.Popen([sys.executable, '-I', '-S', '-B',
                          os.path.abspath(__file__), '--conf', str(conf),
                          'notice-refresh'],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def require_args(args, command):
    if not args.conf:
        raise UsageError('missing --conf')
    if not args.current:
        raise UsageError('missing --current')
    validate_version(args.current, 'current version')
    if command in ('upgrade', 'rollback') and not args.bin:
        raise UsageError('missing --bin')


def completion_path(args):
    if args.completion:
        return Path(args.completion)
    home = os.environ.get('HOME')
    if not home:
        raise UsageError('completion path unknown (no HOME)')
    return Path(home) / '.local/share/bash-completion/completions/unio'


def root_path(args):
    return Path(args.root) if args.root else None


def report_check(current, latest, note=None):
    """Honest --check verdict: update available, up to date, or a disclosed
    newer local version (never a downgrade)."""
    if version_key(latest) > version_key(current):
        verdict = 'update available: %s -> %s' % (current, latest)
    elif latest == current:
        verdict = 'up to date (%s)' % current
    else:
        verdict = ('local %s is newer than the latest release %s — '
                   'no downgrade' % (current, latest))
    suffix = ' (offline: %s)' % note if note else ''
    print('unio upgrade --check: %s — check only, nothing was installed%s'
          % (verdict, suffix))
    return 0


def do_upgrade(args):
    require_args(args, 'upgrade')
    conf = Path(args.conf)
    current = args.current
    if network_offline():
        latest = cached_latest(conf)
        if args.check and latest is not None:
            return report_check(current, latest, note='used the cached result')
        where = 'unio upgrade --check' if args.check else 'unio upgrade'
        print('%s: offline mode — the network is disabled by the environment; '
              'nothing was downloaded or installed' % where, file=sys.stderr)
        return 1
    timeout = request_timeout()
    document = fetch_json(API_LATEST_URL, timeout)
    tag, target = release_facts(document)
    if args.check:
        return report_check(current, target)
    if target == current:
        print('unio upgrade: already up to date (%s) — nothing to install' % current)
        return 0
    if version_key(target) < version_key(current):
        print('unio upgrade: refusing downgrade: latest release %s is older '
              'than current %s' % (target, current), file=sys.stderr)
        return 1
    sums = fetch(download_url(tag, SUMS_NAME), SUMS_MAX_BYTES, timeout)
    installer = fetch(download_url(tag, INSTALLER_NAME), INSTALLER_MAX_BYTES, timeout)
    expected = parse_sums(sums)
    actual = hashlib.sha256(installer).hexdigest()
    if actual != expected:
        raise FetchError('installer checksum mismatch — refusing to install')
    for name, digest in ((SUMS_NAME, hashlib.sha256(sums).hexdigest()),
                        (INSTALLER_NAME, actual)):
        metadata = asset_digest(document, name)
        if metadata is not None and metadata != digest:
            raise FetchError('release digest metadata mismatch for %s — '
                             'refusing to install' % name)
    staged = stage_installer(conf, installer)
    try:
        files = load_files_module()
        try:
            result = files.upgrade(staged, conf=conf, binary=Path(args.bin),
                                   completion=completion_path(args), current=current,
                                   target=target, root=root_path(args))
        except RuntimeError as failure:
            raise Refusal(str(failure))
        except (UsageError, Refusal, FetchError):
            raise
        except Exception:
            raise Refusal('installation failed')
    finally:
        with contextlib.suppress(OSError):
            staged.unlink()
    print('unio upgrade: %s -> %s complete' % (current, result))
    print('rollback available: run `unio rollback` to return to %s' % current)
    return 0


def do_rollback(args):
    """Fully offline: no network call exists on this path."""
    require_args(args, 'rollback')
    files = load_files_module()
    try:
        result = files.rollback(conf=Path(args.conf), binary=Path(args.bin),
                                completion=completion_path(args),
                                current=args.current, root=root_path(args))
    except RuntimeError as failure:
        raise Refusal(str(failure))
    except (UsageError, Refusal, FetchError):
        raise
    except Exception:
        raise Refusal('rollback failed')
    print('unio rollback complete: now %s' % result)
    return 0


def do_notice(args):
    """One short available-version line on stderr when a cached newer version
    exists; a detached silent refresh is spawned only for a stale cache at a
    genuinely interactive entry. Never blocks, never fetches inline."""
    require_args(args, 'notice')
    if notice_off():
        return 0
    conf = Path(args.conf)
    entry = load_notice_cache(conf)
    version = entry['latest_version'] if entry else None
    if version and version_key(version) > version_key(args.current):
        print('unio %s available (current %s) — run `unio upgrade` to update'
              % (version, args.current), file=sys.stderr)
    age = age_seconds(entry['checked_at']) if entry else None
    if (age is None or age > max_age_seconds()) and not network_offline() \
            and _interactive_entry():
        spawn_refresh(conf)
    return 0


def do_notice_refresh(args):
    """Internal detached refresher: lock-held, silent, bounded by SIGALRM,
    caches success and failure alike (a fresh cache suppresses the fetch)."""
    if notice_off() or network_offline():
        return 0
    if not args.conf:
        return 0
    conf = Path(args.conf)
    try:
        notice_dir(conf).mkdir(parents=True, exist_ok=True)
        directory_fd = os.open(notice_dir(conf),
                               os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                               | os.O_DIRECTORY)
    except OSError:
        return 0
    lock_fd = None
    try:
        lock_fd = os.open('notice.lock',
                          os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                          0o600, dir_fd=directory_fd)
        if not stat.S_ISREG(os.fstat(lock_fd).st_mode):
            os.close(lock_fd)
            lock_fd = None
            return 0
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0  # another refresh is already running
        entry = load_notice_cache(conf)
        age = age_seconds(entry['checked_at']) if entry else None
        if entry is not None and age is not None and age <= max_age_seconds():
            return 0  # fresh cache (success or failure): no repeat request
        timeout = request_timeout()
        alarmed = False
        try:
            signal.signal(signal.SIGALRM, _alarm)
            signal.alarm(2 * timeout + 10)
            alarmed = True
        except ValueError:
            pass  # non-main thread: the per-request timeout still bounds us
        try:
            version, status = None, 'unavailable'
            try:
                document = fetch_json(API_LATEST_URL, timeout)
                _, version = release_facts(document)
                status = 'ok'
            except FetchError:
                pass  # the failure is cached below to avoid repeat requests
            save_notice_cache(conf, version, status)
        except _Deadline:
            pass  # the bound held; the cache stays stale honestly
        finally:
            if alarmed:
                with contextlib.suppress(ValueError, OSError):
                    signal.alarm(0)
        return 0
    finally:
        if lock_fd is not None:
            with contextlib.suppress(OSError):
                os.close(lock_fd)
        os.close(directory_fd)


class _Deadline(BaseException):
    """BaseException so no broad except in the refresh swallows the bound."""


def _alarm(signum, frame):
    raise _Deadline('deadline exceeded')


def build_parser():
    parser = argparse.ArgumentParser(
        prog='unio-upgrade', allow_abbrev=False,
        description='Unio self-upgrade: check, fetch and install the latest '
                    'stable release, or roll back (stdlib only, offline help)')
    parser.add_argument('--conf', metavar='DIR', help='Unio config directory')
    parser.add_argument('--bin', metavar='FILE', help='running unio executable path')
    parser.add_argument('--completion', metavar='FILE', default=None,
                        help='bash completion file path')
    parser.add_argument('--current', metavar='X.Y.Z', default=None,
                        help='current installed unio version')
    parser.add_argument('--root', metavar='PATH', default='',
                        help='project root when inside a Unio project')
    commands = parser.add_subparsers(dest='command', required=True)
    upgrade = commands.add_parser('upgrade', allow_abbrev=False,
                                  description='check and install the latest stable '
                                              'release (no automatic downgrade)')
    upgrade.add_argument('--check', action='store_true',
                         help='report only; never download installer assets '
                              'and never install')
    commands.add_parser('rollback', allow_abbrev=False,
                        description='roll back to the previous install (fully offline)')
    notice = commands.add_parser('notice', allow_abbrev=False,
                                 description='one short available-version line from '
                                             'the cache (internal, interactive entry)')
    commands.add_parser('notice-refresh', allow_abbrev=False,
                        description='internal silent cache refresher')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == 'upgrade':
            return do_upgrade(args)
        if args.command == 'rollback':
            return do_rollback(args)
        if args.command == 'notice':
            return do_notice(args)
        if args.command == 'notice-refresh':
            return do_notice_refresh(args)
    except UsageError as failure:
        print('unio upgrade: %s' % failure, file=sys.stderr)
        return 2
    except (Refusal, FetchError) as failure:
        print('unio upgrade: %s' % failure, file=sys.stderr)
        return 1
    except Exception:
        print('unio upgrade: operation failed', file=sys.stderr)
        return 1
    return 2


if __name__ == '__main__':
    sys.exit(main())

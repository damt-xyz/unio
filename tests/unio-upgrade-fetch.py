#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Offline regression for tools/unio_upgrade.py (task UPGRADE-FETCH).

No live network: the module transport is replaced by a mock and the
sibling transaction module (unio_upgrade_files.py) by a fake installed
into a throwaway directory. Fixtures are synthetic temp dirs only — no
real installation, user files, release or provider is touched.

Coverage: stable/newer, same and older releases; broken release metadata
(draft, prerelease, non-canonical tag); broken checksum files (malformed,
duplicate, missing, mismatched digest, conflicting GitHub asset digest
metadata); failed downloads; cache/offline behavior of --check, notice and
the silent refresher; malformed flags (unknown flags/positionals, --check
outside upgrade, bad --current, offline --help); and fully offline
rollback through the mock transaction module.
"""
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
INSTALLER_NAME = 'unio-install.sh'
SUMS_NAME = 'SHA256SUMS'
ENV_VARS = ('UNIO_CLI_UPDATES_OFF', 'UNIO_UPGRADE_OFF',
            'UNIO_CLI_UPDATES_OFFLINE', 'UNIO_UPGRADE_OFFLINE',
            'UNIO_UPGRADE_TIMEOUT', 'UNIO_UPGRADE_MAX_AGE')
_MODULE_COUNTER = [0]

FAKE_FILES_CODE = '''
import hashlib, json
from pathlib import Path
RECORD = %(record)r
RESULT = %(result)r
REFUSE = %(refuse)r


def _note(op, installer, kwargs):
    entry = {'op': op}
    if installer is not None:
        data = Path(installer).read_bytes()
        entry['installer_sha'] = hashlib.sha256(data).hexdigest()
        entry['installer_path'] = str(installer)
    entry['kwargs'] = kwargs
    with open(RECORD, 'a') as fh:
        fh.write(json.dumps(entry) + chr(10))


def upgrade(installer, *, conf, binary, completion, current, target, root):
    if REFUSE:
        raise RuntimeError(REFUSE)
    _note('upgrade', installer, {'conf': str(conf), 'binary': str(binary),
                                 'completion': str(completion), 'current': current,
                                 'target': target,
                                 'root': None if root is None else str(root)})
    return RESULT


def rollback(*, conf, binary, completion, current, root):
    if REFUSE:
        raise RuntimeError(REFUSE)
    _note('rollback', None, {'conf': str(conf), 'binary': str(binary),
                             'completion': str(completion), 'current': current,
                             'root': None if root is None else str(root)})
    return RESULT
'''


def load_module():
    _MODULE_COUNTER[0] += 1
    spec = importlib.util.spec_from_file_location(
        'unio_upgrade_test_%d' % _MODULE_COUNTER[0], SOURCE / 'tools' / 'unio_upgrade.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeTransport:
    """Mock transport: serves the fixed official URLs from canned payloads
    and records every URL requested. Never touches the network."""

    def __init__(self, mod, tag='v0.5.38', installer=None, sums=None,
                 asset_digests=None, draft=False, prerelease=False,
                 refuse_urls=()):
        self.mod = mod
        self.tag = tag
        self.calls = []
        self.refuse_urls = set(refuse_urls)
        self.installer = installer if installer is not None \
            else b'#!/bin/sh\n# synthetic unio installer payload\n'
        self.sums = sums if sums is not None \
            else ('%s  %s\n' % (hashlib.sha256(self.installer).hexdigest(),
                                INSTALLER_NAME)).encode()
        self.assets = []
        for name, data in ((INSTALLER_NAME, self.installer), (SUMS_NAME, self.sums)):
            digest = (asset_digests or {}).get(name)
            asset = {'name': name, 'browser_download_url':
                     'https://github.com/damt-xyz/unio/releases/download/%s/%s'
                     % (tag, name)}
            if digest is not None:
                asset['digest'] = 'sha256:' + digest
            self.assets.append(asset)
        self.release = {'tag_name': tag, 'draft': draft,
                        'prerelease': prerelease, 'assets': self.assets}

    def __call__(self, url, limit, timeout):
        self.calls.append(url)
        if url in self.refuse_urls:
            raise self.mod.FetchError('download failed (network error)')
        if url == self.mod.API_LATEST_URL:
            return json.dumps(self.release).encode()
        if url == self.mod.download_url(self.tag, SUMS_NAME):
            return self.sums
        if url == self.mod.download_url(self.tag, INSTALLER_NAME):
            return self.installer
        raise AssertionError('unexpected fetch: %r' % url)


class UpgradeFetchTests(unittest.TestCase):

    def setUp(self):
        self._saved_env = {}
        for name in ENV_VARS:
            self._saved_env[name] = os.environ.get(name)
            os.environ.pop(name, None)
        self.addCleanup(self._restore_env)
        self.tmp = Path(tempfile.mkdtemp(prefix='unio-upgrade-fetch-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        self.conf = self.tmp / 'conf'
        self.conf.mkdir()
        self.bin = self.tmp / 'bin' / 'unio'
        self.bin.parent.mkdir()
        self.bin.write_text('#!/bin/sh\n')
        self.completion = self.tmp / 'completions' / 'unio'
        self.completion.parent.mkdir()
        self.completion.write_text('# completion\n')
        self.root = self.tmp / 'project'
        self.root.mkdir()
        self.mod = load_module()
        self.mod.fetch = self._deny_network
        self.record = self.tmp / 'files-record.jsonl'
        self.files_path = None

    def _restore_env(self):
        for name, value in self._saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def _deny_network(self, url, limit, timeout):
        raise AssertionError('unexpected network attempt: %r' % url)

    def install_fake_files(self, result='0.5.38', refuse=None):
        self.files_path = self.tmp / 'lib' / 'unio_upgrade_files.py'
        self.files_path.parent.mkdir(exist_ok=True)
        self.files_path.write_text(FAKE_FILES_CODE % {
            'record': str(self.record), 'result': result, 'refuse': refuse})
        self.mod.FILES_PATH_OVERRIDE = str(self.files_path)

    def records(self):
        if not self.record.exists():
            return []
        return [json.loads(line) for line in
                self.record.read_text().splitlines() if line]

    def argv(self, *command, current='0.5.37', root=None, completion=None,
             conf=None):
        argv = ['--conf', str(conf or self.conf), '--bin', str(self.bin),
                '--completion', str(completion or self.completion),
                '--current', current]
        if root is not None:
            argv += ['--root', str(root)]
        return argv + list(command)

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.mod.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def run_main_exit(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                self.assertRaises(SystemExit) as raised:
            self.mod.main(list(argv))
        return raised.exception.code, out.getvalue(), err.getvalue()

    def seed_notice(self, version, status='ok', age_seconds=0):
        directory = self.conf / 'upgrade'
        directory.mkdir(parents=True, exist_ok=True)
        checked = (datetime.now(timezone.utc)
                   - timedelta(seconds=age_seconds)).replace(microsecond=0).isoformat()
        (directory / 'notice.json').write_text(json.dumps(
            {'schema_version': 1, 'kind': 'unio-upgrade-notice',
             'latest_version': version, 'status': status,
             'checked_at': checked}, indent=2) + '\n')

    def staged_leftovers(self):
        return sorted(str(p) for p in self.conf.glob('unio-upgrade-installer-*'))

    # -- release checks ----------------------------------------------------

    def test_check_newer_reports_current_target_and_installs_nothing(self):
        self.install_fake_files()
        transport = FakeTransport(self.mod, tag='v0.5.38')
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade', '--check'))
        self.assertEqual((code, err), (0, ''))
        self.assertIn('update available: 0.5.37 -> 0.5.38', out)
        self.assertIn('nothing was installed', out)
        self.assertEqual(transport.calls, [self.mod.API_LATEST_URL])
        self.assertEqual(self.records(), [])

    def test_check_same_version_is_up_to_date(self):
        transport = FakeTransport(self.mod, tag='v0.5.37')
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade', '--check'))
        self.assertEqual((code, err), (0, ''))
        self.assertIn('up to date (0.5.37)', out)

    def test_check_discloses_newer_local_and_never_downgrades(self):
        transport = FakeTransport(self.mod, tag='v0.5.30')
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade', '--check'))
        self.assertEqual((code, err), (0, ''))
        self.assertIn('local 0.5.37 is newer than the latest release 0.5.30', out)
        self.assertIn('no downgrade', out)
        self.assertEqual(transport.calls, [self.mod.API_LATEST_URL])

    def test_check_offline_uses_fresh_cache_without_network(self):
        self.seed_notice('0.5.38')
        os.environ['UNIO_UPGRADE_OFFLINE'] = '1'
        code, out, err = self.run_main(self.argv('upgrade', '--check'))
        self.assertEqual((code, err), (0, ''))
        self.assertIn('update available: 0.5.37 -> 0.5.38', out)
        self.assertIn('offline', out)

    def test_check_offline_without_cache_is_an_honest_failure(self):
        os.environ['UNIO_CLI_UPDATES_OFFLINE'] = '1'
        code, out, err = self.run_main(self.argv('upgrade', '--check'))
        self.assertEqual(code, 1)
        self.assertIn('offline', err)
        self.assertIn('nothing was downloaded or installed', err)
        self.assertNotIn('Traceback', err)

    def test_check_network_failure_is_a_short_safe_message(self):
        transport = FakeTransport(self.mod, refuse_urls=(self.mod.API_LATEST_URL,))
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade', '--check'))
        self.assertEqual(code, 1)
        self.assertIn('download failed', err)
        self.assertNotIn('Traceback', err)
        self.assertNotIn('https://', err)

    # -- release metadata validation ---------------------------------------

    def assert_broken_release(self, **kwargs):
        self.install_fake_files()
        transport = FakeTransport(self.mod, **kwargs)
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual(code, 1)
        self.assertIn('release metadata rejected', err)
        self.assertNotIn('Traceback', err)
        self.assertEqual(transport.calls, [self.mod.API_LATEST_URL])
        self.assertEqual(self.records(), [])
        self.assertEqual(self.staged_leftovers(), [])

    def test_draft_release_is_rejected(self):
        self.assert_broken_release(draft=True)

    def test_prerelease_release_is_rejected(self):
        self.assert_broken_release(prerelease=True)

    def test_non_canonical_tags_are_rejected(self):
        self.assert_broken_release(tag='v0.5')           # not X.Y.Z
        self.assert_broken_release(tag='0.5.38')         # missing the v
        self.assert_broken_release(tag='v0.5.38-rc1')    # prerelease suffix
        self.assert_broken_release(tag='v0.5.38.1')      # four components

    # -- installs -----------------------------------------------------------

    def test_install_newer_stages_installer_and_calls_transaction(self):
        self.install_fake_files(result='0.5.38')
        transport = FakeTransport(self.mod, tag='v0.5.38')
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade', root=self.root))
        self.assertEqual((code, err), (0, ''))
        self.assertIn('unio upgrade: 0.5.37 -> 0.5.38 complete', out)
        self.assertIn('rollback available', out)
        self.assertIn('0.5.37', out)
        self.assertEqual(transport.calls, [
            self.mod.API_LATEST_URL,
            self.mod.download_url('v0.5.38', SUMS_NAME),
            self.mod.download_url('v0.5.38', INSTALLER_NAME)])
        records = self.records()
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record['op'], 'upgrade')
        self.assertEqual(record['kwargs'], {
            'conf': str(self.conf), 'binary': str(self.bin),
            'completion': str(self.completion), 'current': '0.5.37',
            'target': '0.5.38', 'root': str(self.root)})
        self.assertEqual(record['installer_sha'],
                         hashlib.sha256(transport.installer).hexdigest())
        self.assertFalse(Path(record['installer_path']).exists(),
                         'staged installer must be cleaned up after the call')
        self.assertEqual(self.staged_leftovers(), [])

    def test_install_uses_default_completion_path_without_flag(self):
        home = self.tmp / 'home'
        home.mkdir()
        saved = os.environ.get('HOME')
        os.environ['HOME'] = str(home)
        self.addCleanup(lambda: os.environ.__setitem__('HOME', saved)
                        if saved is not None else os.environ.pop('HOME', None))
        self.install_fake_files(result='0.5.38')
        self.mod.fetch = FakeTransport(self.mod, tag='v0.5.38')
        argv = ['--conf', str(self.conf), '--bin', str(self.bin),
                '--current', '0.5.37', 'upgrade']
        code, out, err = self.run_main(argv)
        self.assertEqual((code, err), (0, ''))
        expected = str(home / '.local/share/bash-completion/completions/unio')
        self.assertEqual(self.records()[0]['kwargs']['completion'], expected)

    def test_install_without_root_passes_none(self):
        self.install_fake_files(result='0.5.38')
        self.mod.fetch = FakeTransport(self.mod, tag='v0.5.38')
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual((code, err), (0, ''))
        self.assertIsNone(self.records()[0]['kwargs']['root'])

    def test_install_same_version_does_nothing(self):
        self.install_fake_files()
        transport = FakeTransport(self.mod, tag='v0.5.37')
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual((code, err), (0, ''))
        self.assertIn('already up to date (0.5.37)', out)
        self.assertEqual(transport.calls, [self.mod.API_LATEST_URL])
        self.assertEqual(self.records(), [])

    def test_install_older_release_refuses_downgrade(self):
        self.install_fake_files()
        transport = FakeTransport(self.mod, tag='v0.5.30')
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual(code, 1)
        self.assertIn('refusing downgrade', err)
        self.assertEqual(transport.calls, [self.mod.API_LATEST_URL])
        self.assertEqual(self.records(), [])

    def test_install_offline_env_refuses_all_network(self):
        self.install_fake_files()
        os.environ['UNIO_UPGRADE_OFFLINE'] = '1'
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual(code, 1)
        self.assertIn('offline mode', err)
        self.assertIn('nothing was downloaded or installed', err)
        self.assertEqual(self.records(), [])

    def test_install_files_refusal_passes_short_message_through(self):
        self.install_fake_files(refuse='conf dir busy: another command holds the lock')
        self.mod.fetch = FakeTransport(self.mod, tag='v0.5.38')
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual(code, 1)
        self.assertIn('conf dir busy', err)
        self.assertNotIn('Traceback', err)
        self.assertEqual(self.staged_leftovers(), [])

    def test_install_missing_transaction_module_is_a_safe_refusal(self):
        self.mod.FILES_PATH_OVERRIDE = str(self.tmp / 'lib' / 'missing.py')
        self.mod.fetch = FakeTransport(self.mod, tag='v0.5.38')
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual(code, 1)
        self.assertIn('installation module missing', err)
        self.assertNotIn('Traceback', err)
        self.assertEqual(self.staged_leftovers(), [])

    # -- checksum and digest validation ------------------------------------

    def assert_broken_digest(self, installer=None, sums=None, asset_digests=None):
        self.install_fake_files()
        transport = FakeTransport(self.mod, tag='v0.5.38', installer=installer,
                                  sums=sums, asset_digests=asset_digests)
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual(code, 1)
        self.assertIn('checksum file rejected', err)
        self.assertNotIn('Traceback', err)
        self.assertEqual(self.records(), [], 'a broken digest must never install')
        self.assertEqual(self.staged_leftovers(), [])
        return err

    def test_sums_without_installer_entry_is_rejected(self):
        self.assert_broken_digest(
            sums=(hashlib.sha256(b'other').hexdigest() + '  other-asset.bin\n').encode())

    def test_sums_duplicate_installer_entry_is_rejected(self):
        digest = hashlib.sha256(b'#!/bin/sh\n').hexdigest()
        self.assert_broken_digest(
            installer=b'#!/bin/sh\n',
            sums=('%s  %s\n%s  %s\n' % (digest, INSTALLER_NAME,
                                        digest, INSTALLER_NAME)).encode())

    def test_sums_malformed_entry_is_rejected(self):
        self.assert_broken_digest(sums=b'NOT-A-DIGEST  %s\n' % INSTALLER_NAME.encode())

    def test_sums_uppercase_digest_is_rejected(self):
        self.assert_broken_digest(
            installer=b'#!/bin/sh\n',
            sums=(hashlib.sha256(b'#!/bin/sh\n').hexdigest().upper()
                  + '  ' + INSTALLER_NAME + '\n').encode())

    def test_installer_digest_mismatch_is_rejected(self):
        self.install_fake_files()
        wrong = ('%s  %s\n' % (hashlib.sha256(b'not the installer').hexdigest(),
                               INSTALLER_NAME)).encode()
        transport = FakeTransport(self.mod, tag='v0.5.38', sums=wrong)
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual(code, 1)
        self.assertIn('installer checksum mismatch', err)
        self.assertEqual(self.records(), [])
        self.assertEqual(self.staged_leftovers(), [])

    def test_conflicting_github_asset_digest_metadata_is_rejected(self):
        self.install_fake_files()
        installer = b'#!/bin/sh\n'
        transport = FakeTransport(
            self.mod, tag='v0.5.38', installer=installer,
            asset_digests={INSTALLER_NAME: '0' * 64,
                           SUMS_NAME: hashlib.sha256(
                               ('%s  %s\n' % (hashlib.sha256(installer).hexdigest(),
                                              INSTALLER_NAME)).encode()).hexdigest()})
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual(code, 1)
        self.assertIn('digest metadata mismatch for %s' % INSTALLER_NAME, err)
        self.assertEqual(self.records(), [])
        self.assertEqual(self.staged_leftovers(), [])

    def test_matching_github_asset_digest_metadata_is_accepted(self):
        self.install_fake_files(result='0.5.38')
        installer = b'#!/bin/sh\n'
        sums = ('%s  %s\n' % (hashlib.sha256(installer).hexdigest(),
                              INSTALLER_NAME)).encode()
        transport = FakeTransport(
            self.mod, tag='v0.5.38', installer=installer, sums=sums,
            asset_digests={INSTALLER_NAME: hashlib.sha256(installer).hexdigest(),
                           SUMS_NAME: hashlib.sha256(sums).hexdigest()})
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(len(self.records()), 1)

    def test_failed_installer_download_never_reaches_the_transaction(self):
        self.install_fake_files()
        transport = FakeTransport(
            self.mod, tag='v0.5.38',
            refuse_urls=(self.mod.download_url('v0.5.38', INSTALLER_NAME),))
        self.mod.fetch = transport
        code, out, err = self.run_main(self.argv('upgrade'))
        self.assertEqual(code, 1)
        self.assertIn('download failed', err)
        self.assertNotIn('Traceback', err)
        self.assertEqual(self.records(), [])
        self.assertEqual(self.staged_leftovers(), [])

    # -- rollback (fully offline) -------------------------------------------

    def test_rollback_is_fully_offline_and_reports_result(self):
        self.install_fake_files(result='0.5.36')
        os.environ['UNIO_CLI_UPDATES_OFFLINE'] = '1'
        code, out, err = self.run_main(self.argv('rollback', current='0.5.38'))
        self.assertEqual((code, err), (0, ''))
        self.assertIn('unio rollback complete: now 0.5.36', out)
        records = self.records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['op'], 'rollback')
        self.assertEqual(records[0]['kwargs'], {
            'conf': str(self.conf), 'binary': str(self.bin),
            'completion': str(self.completion), 'current': '0.5.38',
            'root': None})

    def test_rollback_refusal_passes_short_message_through(self):
        self.install_fake_files(refuse='no backup of the previous install')
        code, out, err = self.run_main(self.argv('rollback', current='0.5.38'))
        self.assertEqual(code, 1)
        self.assertIn('no backup of the previous install', err)
        self.assertNotIn('Traceback', err)

    def test_rollback_missing_transaction_module_is_a_safe_refusal(self):
        self.mod.FILES_PATH_OVERRIDE = str(self.tmp / 'lib' / 'missing.py')
        code, out, err = self.run_main(self.argv('rollback', current='0.5.38'))
        self.assertEqual(code, 1)
        self.assertIn('installation module missing', err)

    # -- notice -------------------------------------------------------------

    def notice_run(self, current='0.5.37'):
        self.mod._interactive_entry = lambda: False
        self.mod.spawn_refresh = lambda conf: (_ for _ in ()).throw(
            AssertionError('unexpected refresh spawn'))
        return self.run_main(self.argv('notice', current=current))

    def test_notice_prints_one_short_line_when_cached_newer(self):
        self.seed_notice('0.5.38')
        code, out, err = self.notice_run()
        self.assertEqual(code, 0)
        self.assertEqual(out, '')
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn('unio 0.5.38 available', err)
        self.assertIn('0.5.37', err)

    def test_notice_is_silent_when_cache_is_same_or_older(self):
        self.seed_notice('0.5.37')
        code, out, err = self.notice_run()
        self.assertEqual((code, out, err), (0, '', ''))
        self.seed_notice('0.5.30')
        code, out, err = self.notice_run()
        self.assertEqual((code, out, err), (0, '', ''))

    def test_notice_respects_both_off_switches(self):
        for name in ('UNIO_CLI_UPDATES_OFF', 'UNIO_UPGRADE_OFF'):
            self.seed_notice('0.5.38')
            os.environ[name] = '1'
            code, out, err = self.notice_run()
            self.assertEqual((code, out, err), (0, '', ''), name)
            os.environ.pop(name)

    def test_notice_ignores_hostile_or_malformed_cache(self):
        directory = self.conf / 'upgrade'
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'notice.json').write_text(
            '{"schema_version": 1, "kind": "other", "latest_version": "9.9.9",'
            ' "status": "ok", "checked_at": "%s"}'
            % datetime.now(timezone.utc).replace(microsecond=0).isoformat())
        code, out, err = self.notice_run()
        self.assertEqual((code, out, err), (0, '', ''))
        (directory / 'notice.json').write_text(
            '{"schema_version": 1, "schema_version": 2, "kind": "unio-upgrade-notice",'
            ' "latest_version": "9.9.9", "status": "ok",'
            ' "checked_at": "%s"}'
            % datetime.now(timezone.utc).replace(microsecond=0).isoformat())
        code, out, err = self.notice_run()
        self.assertEqual((code, out, err), (0, '', ''))

    def test_notice_stale_interactive_entry_spawns_detached_refresh(self):
        self.seed_notice('0.5.38', age_seconds=5 * 86400)
        spawned = []
        self.mod._interactive_entry = lambda: True
        self.mod.spawn_refresh = lambda conf: spawned.append(conf) or True
        code, out, err = self.run_main(self.argv('notice'))
        self.assertEqual(code, 0)
        self.assertEqual(spawned, [self.conf])
        self.assertIn('unio 0.5.38 available', err)

    def test_notice_stale_noninteractive_entry_never_spawns(self):
        self.seed_notice('0.5.38', age_seconds=5 * 86400)
        code, out, err = self.notice_run()
        self.assertEqual(code, 0)
        self.assertIn('unio 0.5.38 available', err)

    def test_notice_offline_entry_never_spawns(self):
        self.seed_notice('0.5.38', age_seconds=5 * 86400)
        self.mod._interactive_entry = lambda: True
        self.mod.spawn_refresh = lambda conf: (_ for _ in ()).throw(
            AssertionError('offline entry must not spawn a refresh'))
        os.environ['UNIO_UPGRADE_OFFLINE'] = '1'
        code, out, err = self.run_main(self.argv('notice'))
        self.assertEqual(code, 0)
        self.assertIn('unio 0.5.38 available', err)

    def refresh_run(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.mod.main(['--conf', str(self.conf), 'notice-refresh'])
        return code, out.getvalue(), err.getvalue()

    def test_notice_refresh_fetches_and_caches_silently(self):
        self.mod.fetch = FakeTransport(self.mod, tag='v0.5.38')
        code, out, err = self.refresh_run()
        self.assertEqual((code, out, err), (0, '', ''))
        entry = self.mod.load_notice_cache(self.conf)
        self.assertEqual((entry['status'], entry['latest_version']),
                         ('ok', '0.5.38'))
        self.assertEqual(self.mod.cached_latest(self.conf), '0.5.38')

    def test_notice_refresh_caches_failures_to_avoid_repeat_requests(self):
        transport = FakeTransport(self.mod, refuse_urls=(self.mod.API_LATEST_URL,))
        self.mod.fetch = transport
        code, out, err = self.refresh_run()
        self.assertEqual((code, out, err), (0, '', ''))
        entry = self.mod.load_notice_cache(self.conf)
        self.assertEqual(entry['status'], 'unavailable')
        self.assertIsNone(entry['latest_version'])
        self.mod.fetch = self._deny_network  # a fresh failure cache: no repeat hit
        code, out, err = self.refresh_run()
        self.assertEqual((code, out, err), (0, '', ''))

    def test_notice_refresh_skips_when_fresh_cache_exists(self):
        self.seed_notice('0.5.38')
        self.mod.fetch = self._deny_network
        code, out, err = self.refresh_run()
        self.assertEqual((code, out, err), (0, '', ''))

    def test_notice_refresh_respects_lock_and_off_switches(self):
        self.mod.fetch = self._deny_network
        for name in ('UNIO_CLI_UPDATES_OFF', 'UNIO_UPGRADE_OFF',
                     'UNIO_CLI_UPDATES_OFFLINE', 'UNIO_UPGRADE_OFFLINE'):
            os.environ[name] = '1'
            code, out, err = self.refresh_run()
            self.assertEqual((code, out, err), (0, '', ''), name)
            os.environ.pop(name)
        directory = self.conf / 'upgrade'
        directory.mkdir(parents=True, exist_ok=True)
        with open(directory / 'notice.lock', 'w') as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            transport = FakeTransport(self.mod)
            self.mod.fetch = transport
            code, out, err = self.refresh_run()
            self.assertEqual((code, out, err), (0, '', ''))
            self.assertEqual(transport.calls, [],
                             'a held refresh lock must suppress fetching')

    # -- argv hygiene -------------------------------------------------------

    def test_help_works_offline(self):
        code, out, err = self.run_main_exit(['--help'])
        self.assertEqual(code, 0)
        self.assertIn('usage:', out)

    def test_unknown_flag_is_rejected(self):
        code, out, err = self.run_main_exit(self.argv('upgrade', '--bogus'))
        self.assertEqual(code, 2)
        self.assertNotIn('Traceback', err)

    def test_unknown_positional_is_rejected(self):
        for command in (('upgrade', 'extra'), ('rollback', 'extra'),
                        ('notice', 'extra')):
            code, out, err = self.run_main_exit(self.argv(*command))
            self.assertEqual(code, 2, command)
            self.assertNotIn('Traceback', err)

    def test_check_flag_only_exists_on_upgrade(self):
        for command in ('rollback', 'notice'):
            code, out, err = self.run_main_exit(self.argv(command, '--check'))
            self.assertEqual(code, 2, command)

    def test_missing_required_arguments_are_usage_errors(self):
        code, out, err = self.run_main(['--conf', str(self.conf), 'upgrade'])
        self.assertEqual(code, 2)
        self.assertIn('missing --current', err)
        code, out, err = self.run_main(
            ['--current', '0.5.37', 'upgrade'])
        self.assertEqual(code, 2)
        self.assertIn('missing --conf', err)
        code, out, err = self.run_main(
            ['--conf', str(self.conf), '--current', '0.5.37', 'upgrade'])
        self.assertEqual(code, 2)
        self.assertIn('missing --bin', err)

    def test_non_canonical_current_version_is_rejected(self):
        for bad in ('v0.5.37', '0.5', '0.5.37-beta', 'latest'):
            code, out, err = self.run_main(self.argv('upgrade', '--check',
                                                     current=bad))
            self.assertEqual(code, 2, bad)
            self.assertIn('invalid current version', err)
            self.assertNotIn('Traceback', err)

    # -- fixed official endpoints -------------------------------------------

    def test_only_official_https_endpoints_are_allowed(self):
        allowed = ('https://api.github.com/repos/damt-xyz/unio/releases/latest',
                   'https://github.com/damt-xyz/unio/releases/download/v0.5.38/unio-install.sh',
                   'https://objects.githubusercontent.com/x',
                   'https://release-assets.githubusercontent.com/y')
        for url in allowed:
            self.assertTrue(self.mod.url_allowed(url), url)
        refused = ('http://github.com/x',
                   'https://evil.example.com/unio-install.sh',
                   'https://github.com.evil.example.com/x',
                   'https://user:pw@api.github.com/x',
                   'https://objects.githubusercontent.com.evil.example.com/x',
                   'ftp://github.com/x', 'file:///etc/passwd')
        for url in refused:
            self.assertFalse(self.mod.url_allowed(url), url)

    def test_download_urls_are_fixed_official_paths(self):
        url = self.mod.download_url('v0.5.38', INSTALLER_NAME)
        self.assertEqual(url, 'https://github.com/damt-xyz/unio/releases/'
                              'download/v0.5.38/unio-install.sh')
        self.assertTrue(self.mod.url_allowed(url))

    def test_redirect_guard_refuses_unapproved_hosts(self):
        guard = self.mod._RedirectGuard()
        with self.assertRaises(self.mod.FetchError):
            guard.redirect_request(None, None, 302, 'Found', {},
                                   'https://evil.example.com/unio-install.sh')


if __name__ == '__main__':
    unittest.main(verbosity=2)

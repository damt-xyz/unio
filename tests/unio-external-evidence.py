#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Offline regression suite for operator-supplied external evidence.

Covers the isolated CLI flow for work a separate AI session committed to a
registered worker branch: refusals, import, native verify PASS, status with
independently observed validation, the review binding to the exact import,
and the stale/invalid/missing states. No real provider is contacted; the
mock agent is never invoked.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

REVIEWER = """import sys
material = open(__import__('os').environ['UNIO_ORIGINAL_TASKFILE'], 'rb').read()
open(sys.argv[1], 'ab').write(material)
print('VERDICT: APPROVE')
"""

REPORT_BODY = 'SUMMARY\nExternal session finished this work locally.\nFILES CHANGED\n- work.md\nTESTS RUN\nran outside Unio\nASSUMPTIONS\nnone\n'


def write_task(tasks_dir, name, scope, validate):
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / (name + '.md')
    task_file.write_text(
        '# Task %s — external session\n\n'
        '## Goal\nFinish work outside Unio\n\n'
        '## Context\nOffline regression fixture\n\n'
        '## Allowed scope\n%s\n\n'
        '## Constraints\nnone\n\n'
        '## Validate\n$ %s\n\n'
        '## Done means\ncommitted\n\n'
        '## Report\nSUMMARY\n' % (name, scope, validate))
    return task_file


class ExternalEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='unio-external-evidence-install-')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.install = Path(cls.temp.name)
        cls.env = {k: v for k, v in os.environ.items() if not k.startswith(('UNIO_', 'PYTHON'))}
        cls.env.update(UNIO_BIN_DIR=str(cls.install / 'bin'), UNIO_CONF_DIR=str(cls.install / 'conf'),
                       UNIO_COMPLETION_DIR=str(cls.install / 'completion'),
                       UNIO_CLI_UPDATES_OFFLINE='1', UNIO_AUTO_VERIFY='0', UNIO_AUTO_OFF='0',
                       UNIO_AUTO_SYNC='0', UNIO_TIMEOUT='30', UNIO_REVIEW_TIMEOUT='30',
                       UNIO_VERIFY_TIMEOUT='30', GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
                       GIT_AUTHOR_NAME='mock', GIT_AUTHOR_EMAIL='mock@test.invalid',
                       GIT_COMMITTER_NAME='mock', GIT_COMMITTER_EMAIL='mock@test.invalid',
                       PYTHONDONTWRITEBYTECODE='1')
        copy = cls.install / 'copied standalone installer.sh'
        copy.write_bytes((ROOT / 'unio-install.sh').read_bytes())
        result = subprocess.run(['bash', str(copy)], cwd=cls.install, env=cls.env,
                                capture_output=True, text=True, timeout=180)
        assert result.returncode == 0, result.stderr
        cls.engine = str(cls.install / 'bin' / 'unio')
        cls.reviewer = cls.install / 'reviewer.py'
        cls.reviewer.write_text(REVIEWER)

    def project(self):
        temp = tempfile.TemporaryDirectory(prefix='unio-external-evidence-project-')
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        conf = root / 'conf'
        conf.mkdir()
        shutil.copytree(self.install / 'conf' / 'templates', conf / 'templates')
        env = dict(self.env)
        env['UNIO_CONF_DIR'] = str(conf)
        calls = root / 'provider-calls'
        lines = ["mock=bash -c 'printf mock >> %s'" % shlex.quote(str(calls)),
                 'revone=' + shlex.join(['python3', str(self.reviewer), str(root / 'project' / 'captured.md')])]
        (conf / 'agents.conf').write_text('\n'.join(lines) + '\n')
        repo = root / 'project' / 'repo'
        repo.mkdir(parents=True)
        self.run_git(env, repo, 'init', '-q', '-b', 'dev')
        self.run_git(env, repo, 'commit', '--allow-empty', '-qm', 'initial')
        self.unio(env, repo, 'init', 'mock')
        self.calls = calls
        return root / 'project', env

    def run_git(self, env, cwd, *args):
        result = subprocess.run(['git', '-C', str(cwd), *args], env=env,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, (args, result.stderr))
        return result.stdout.strip()

    def unio(self, env, cwd, *args, code=0):
        result = subprocess.run([self.engine, *args], cwd=str(cwd), env=env,
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, code, (args, result.returncode, code, result.stdout[-3000:], result.stderr[-2000:]))
        return result

    def refused(self, env, cwd, *args, message):
        result = subprocess.run([self.engine, *args], cwd=str(cwd), env=env,
                                capture_output=True, text=True, timeout=120)
        self.assertNotEqual(result.returncode, 0, (args, result.stdout))
        self.assertIn(message, result.stderr, (args, result.stderr))
        return result

    def commit_external(self, env, wt, name, content):
        (wt / name).write_text(content)
        self.run_git(env, wt, 'add', '--', name)
        self.run_git(env, wt, 'commit', '-qm', 'external session work')

    def moved_head_env(self, root, env, move_on):
        """Deterministic lead fixture: a git shim on PATH that moves HEAD by
        one empty commit at an exact 'rev-parse --verify HEAD^{commit}'
        observation count, so a requested revision and the later canonical
        snapshot can genuinely differ inside one import."""
        shim_dir = root / 'shim'
        shim_dir.mkdir(exist_ok=True)
        counter = shim_dir / 'head-observations'
        shim = shim_dir / 'git'
        shim.write_text(
            '#!/usr/bin/env bash\n'
            'if [ "${1:-}" = -C ] && [ "${3:-}" = rev-parse ] && [ "${4:-}" = --verify ] '
            '&& [ "${5:-}" = "HEAD^{commit}" ]; then\n'
            '  n=$(( $(cat "%s" 2>/dev/null || echo 0) + 1 ))\n'
            '  echo "$n" > "%s"\n'
            '  if [ "$n" -eq %d ]; then\n'
            '    "$GIT_REAL" -C "$2" commit --allow-empty -qm "deterministic head move" '
            '>/dev/null 2>&1 || true\n'
            '  fi\n'
            'fi\n'
            'exec "$GIT_REAL" "$@"\n' % (counter, counter, move_on))
        os.chmod(shim, 0o755)
        shim_env = dict(env)
        shim_env['PATH'] = str(shim_dir) + os.pathsep + env['PATH']
        shim_env['GIT_REAL'] = shutil.which('git')
        return shim_env

    def test_import_binds_requested_revision_before_publication(self):
        root, env = self.project()
        coord = root / 'coord'
        wt = root / 'wt' / 'mock'
        write_task(coord / 'tasks', 'ext4', '- work4.md', 'true')
        self.commit_external(env, wt, 'work4.md', 'external session work\n')
        head = self.run_git(env, wt, 'rev-parse', 'HEAD')
        report = root / 'report4.md'
        report.write_text('SUMMARY\nfourth external session\n')
        # Observation 1 is the import's own HEAD read; the fixture moves the
        # head right after it, so the canonical snapshot observes commit B
        # while revision A was requested: the import must refuse.
        shim_env = self.moved_head_env(root, env, move_on=2)
        self.refused(shim_env, root, 'evidence', 'import', 'mock', 'ext4',
                     '--revision', head, '--report', str(report),
                     message='does not match the canonical candidate commit')
        bundle = coord / 'external-evidence' / 'mock' / 'ext4.evidence'
        self.assertFalse(bundle.exists(), 'a refused import must publish nothing')
        moved = self.run_git(env, wt, 'rev-parse', 'HEAD')
        self.assertNotEqual(moved, head)
        # Positive binding: an import at the current head records exactly the
        # operator-requested sha as the canonical candidate commit.
        result = self.unio(env, root, 'evidence', 'import', 'mock', 'ext4',
                           '--revision', moved, '--report', str(report))
        self.assertIn('revision   : ' + moved, result.stdout)
        record = json.loads((bundle / 'record.json').read_text())
        self.assertEqual(record['revision']['candidate_commit'], moved)
        self.assertEqual(record['report']['sha256'],
                         hashlib.sha256(report.read_bytes()).hexdigest())

    def test_interrupted_publication_recovery_and_repeat_safety(self):
        root, env = self.project()
        coord = root / 'coord'
        wt = root / 'wt' / 'mock'
        evidence = coord / 'external-evidence' / 'mock'

        # Deterministic write interruption at the metadata publication: the
        # report was published but the record was not, the exact state a
        # separate publication order strands. An exactly repeated import
        # recovers: it completes the bundle as one consistent artifact.
        write_task(coord / 'tasks', 'ext5', '- work5.md', 'true')
        self.commit_external(env, wt, 'work5.md', 'external session work\n')
        head = self.run_git(env, wt, 'rev-parse', 'HEAD')
        report = root / 'report5.md'
        report.write_text('SUMMARY\nfifth external session\n')
        body = report.read_bytes()
        bundle = evidence / 'ext5.evidence'
        bundle.mkdir(parents=True)
        (bundle / 'report').write_bytes(body)
        result = self.unio(env, root, 'evidence', 'import', 'mock', 'ext5',
                           '--revision', head, '--report', str(report))
        self.assertIn('recovered', result.stdout)
        self.assertEqual((bundle / 'report').read_bytes(), body)
        record = json.loads((bundle / 'record.json').read_text())
        self.assertEqual(record['revision']['candidate_commit'], head)
        self.assertEqual(record['report']['sha256'], hashlib.sha256(body).hexdigest())
        self.assertEqual(record['report']['bytes'], len(body))
        self.unio(env, root, 'evidence', 'status', 'mock', 'ext5')

        # A stranded report that does not match the retry is never completed.
        write_task(coord / 'tasks', 'ext6', '- work6.md', 'true')
        self.commit_external(env, wt, 'work6.md', 'more external work\n')
        head6 = self.run_git(env, wt, 'rev-parse', 'HEAD')
        report6 = root / 'report6.md'
        report6.write_text('SUMMARY\nsixth external session\n')
        bundle6 = evidence / 'ext6.evidence'
        bundle6.mkdir()
        (bundle6 / 'report').write_bytes(b'SUMMARY\na different stranded report\n')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext6',
                     '--revision', head6, '--report', str(report6),
                     message='stranded report that does not match')
        (bundle6 / 'report').write_bytes(report6.read_bytes())
        result = self.unio(env, root, 'evidence', 'import', 'mock', 'ext6',
                           '--revision', head6, '--report', str(report6))
        self.assertIn('recovered', result.stdout)

        # A stranded record without its report: a differing retry is refused,
        # the matching retry completes the bundle again.
        write_task(coord / 'tasks', 'ext7', '- work7.md', 'true')
        self.commit_external(env, wt, 'work7.md', 'even more external work\n')
        head7 = self.run_git(env, wt, 'rev-parse', 'HEAD')
        report7 = root / 'report7.md'
        report7.write_text('SUMMARY\nseventh external session\n')
        self.unio(env, root, 'evidence', 'import', 'mock', 'ext7',
                  '--revision', head7, '--report', str(report7))
        bundle7 = evidence / 'ext7.evidence'
        (bundle7 / 'report').unlink()
        other7 = root / 'other7.md'
        other7.write_text('SUMMARY\ndifferent bytes\n')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext7',
                     '--revision', head7, '--report', str(other7),
                     message='stranded record that does not match')
        result = self.unio(env, root, 'evidence', 'import', 'mock', 'ext7',
                           '--revision', head7, '--report', str(report7))
        self.assertIn('recovered', result.stdout)
        self.assertEqual((bundle7 / 'report').read_bytes(), report7.read_bytes())

        # An interrupted staging run leaves a private staging directory; the
        # retry import removes it and publishes one complete bundle.
        write_task(coord / 'tasks', 'ext8', '- work8.md', 'true')
        self.commit_external(env, wt, 'work8.md', 'final external work\n')
        head8 = self.run_git(env, wt, 'rev-parse', 'HEAD')
        report8 = root / 'report8.md'
        report8.write_text('SUMMARY\neighth external session\n')
        stage = evidence / '.staging-leftover'
        stage.mkdir()
        (stage / 'report').write_bytes(b'partial staging bytes')
        self.unio(env, root, 'evidence', 'import', 'mock', 'ext8',
                  '--revision', head8, '--report', str(report8))
        self.assertFalse(stage.exists(), 'a stale staging directory must be removed')
        record8 = json.loads((evidence / 'ext8.evidence' / 'record.json').read_text())
        self.assertEqual(record8['report']['sha256'],
                         hashlib.sha256(report8.read_bytes()).hexdigest())
        self.assertFalse(self.calls.exists(), 'no provider may be started by the evidence path')

    def test_import_refusals_and_full_flow(self):
        root, env = self.project()
        coord = root / 'coord'
        wt = root / 'wt' / 'mock'
        tasks = coord / 'tasks'
        write_task(tasks, 'ext', '- work.md', 'test -s work.md')
        self.commit_external(env, wt, 'work.md', 'external session work\n')
        head = self.run_git(env, wt, 'rev-parse', 'HEAD')
        base = self.run_git(env, wt, 'rev-parse', 'dev')
        report = root / 'report.md'
        report.write_text(REPORT_BODY)
        big = root / 'big.md'
        big.write_text('a' * 65537)
        bad = root / 'bad.md'
        bad.write_bytes(b'\xff\xfe not utf-8\n')
        empty = root / 'empty.md'
        empty.write_text('')
        link = root / 'link.md'
        os.symlink(report, link)
        fifo = root / 'fifo.md'
        os.mkfifo(fifo)

        # Refusal matrix: unsupported arguments, reports, states and reads.
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head[:12], '--report', str(report), message='full commit sha')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', base, '--report', str(report), message='does not match the exact current HEAD')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, message='--report FILE is required')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--report', str(report), message='--revision FULL_SHA is required')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, '--report', str(root / 'missing.md'), message='report is unreadable')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, '--report', str(link), message='unsafe report path')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, '--report', str(fifo), message='unsupported report file type')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, '--report', str(big), message='at most 65536 bytes')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, '--report', str(bad), message='valid UTF-8')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, '--report', str(empty), message='nonempty')
        self.refused(env, root, 'evidence', 'status', 'mock', 'ext', '--json', '--json',
                     message='duplicate --json')
        self.refused(env, root, 'evidence', 'wrong', message='unknown subcommand')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, '--report', str(report), '--json',
                     message='--json is only valid for status')

        # Dirty and busy states never import.
        (wt / 'stray.txt').write_text('untracked\n')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, '--report', str(report), message='not clean and committed')
        (wt / 'stray.txt').unlink()
        (wt / 'work.md').write_text('modified\n')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, '--report', str(report), message='not clean and committed')
        self.run_git(env, wt, 'checkout', '--', 'work.md')
        self.run_git(env, wt, 'checkout', '-b', 'unexpected-ref')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, '--report', str(report), message="expected branch 'agent/mock'")
        self.run_git(env, wt, 'checkout', 'agent/mock')
        lock = coord / '.locks' / 'mock.lock'
        lock.parent.mkdir(parents=True, exist_ok=True)
        held = open(lock, 'a')
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                         '--revision', head, '--report', str(report), message='mid-run')
        finally:
            fcntl.flock(held, fcntl.LOCK_UN)
            held.close()

        # Successful import: archived bytes, record and private modes.
        result = self.unio(env, root, 'evidence', 'import', 'mock', 'ext',
                           '--revision', head, '--report', str(report))
        self.assertIn('operator_supplied', result.stdout)
        self.assertIn(head, result.stdout)
        self.assertNotIn('External session finished this work locally', result.stdout + result.stderr)
        evidence = coord / 'external-evidence' / 'mock'
        bundle = evidence / 'ext.evidence'
        archive = bundle / 'report'
        record_path = bundle / 'record.json'
        self.assertEqual(archive.read_bytes(), report.read_bytes())
        self.assertEqual(oct(archive.stat().st_mode & 0o777), '0o600')
        self.assertEqual(oct(record_path.stat().st_mode & 0o777), '0o600')
        self.assertEqual(oct(bundle.stat().st_mode & 0o777), '0o700')
        self.assertEqual(oct(evidence.stat().st_mode & 0o777), '0o700')
        record = json.loads(record_path.read_text())
        self.assertEqual(record['provenance'], 'operator_supplied')
        self.assertEqual(record['revision']['candidate_commit'], head)
        self.assertEqual(record['report']['sha256'], hashlib.sha256(report.read_bytes()).hexdigest())
        self.assertEqual(record['report']['bytes'], len(REPORT_BODY.encode()))

        # Immutable archive, repeat-safe identical import.
        result = self.unio(env, root, 'evidence', 'import', 'mock', 'ext',
                           '--revision', head, '--report', str(report))
        self.assertIn('already imported', result.stdout)
        other = root / 'other-report.md'
        other.write_text('SUMMARY\ndifferent report\n')
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext',
                     '--revision', head, '--report', str(other), message='immutable')

        # Status before verification: current import, no validation recorded.
        result = self.unio(env, root, 'evidence', 'status', 'mock', 'ext')
        self.assertIn('import     : current', result.stdout)
        self.assertIn('validation : not_run', result.stdout)
        self.assertIn('never means passed tests', result.stdout)
        result = self.unio(env, root, 'evidence', 'status', 'mock', 'ext', '--json')
        doc = json.loads(result.stdout)
        self.assertEqual(doc['state'], 'current')
        self.assertEqual(doc['provenance'], 'operator_supplied')
        self.assertTrue(doc['observation'])
        self.assertEqual(doc['provider_calls'], 0)
        self.assertFalse(doc['validate_executed'])
        self.assertEqual(doc['import_record']['revision']['candidate_commit'], head)
        self.assertEqual(doc['report']['sha256'], record['report']['sha256'])
        self.assertTrue(doc['report']['matches_record'])
        self.assertEqual(doc['current']['checkout'], 'clean')
        self.assertEqual(doc['validation']['state'], 'not_run')

        # Native verification stays the machine gate.
        self.unio(env, root, 'verify', 'mock', 'ext')
        result = self.unio(env, root, 'evidence', 'status', 'mock', 'ext')
        self.assertIn('validation : passed (current revision; scope OK, checks 1/1)', result.stdout)
        self.assertIn('[independently observed]', result.stdout)
        doc = json.loads(self.unio(env, root, 'evidence', 'status', 'mock', 'ext', '--json').stdout)
        self.assertEqual(doc['validation']['state'], 'passed')
        self.assertTrue(doc['validation']['current'])
        # No Source was ever started on the imported path; the native result
        # says so truthfully while the validation is current and passed.
        self.assertEqual(doc['native_result']['process'], 'not_run')

        # Review binds the imported report to the exact snapshot and digest.
        capture = root / 'captured.md'
        self.unio(env, root, 'review', 'mock', 'ext', 'revone')
        material = capture.read_bytes()
        self.assertIn(b'OPERATOR-SUPPLIED EXTERNAL REPORT', material)
        self.assertIn(b'END EXTERNAL REPORT', material)
        self.assertIn(REPORT_BODY.encode(), material)
        receipts = sorted((coord / 'reports').glob('ext.review.*/receipt.json'))
        self.assertTrue(receipts, 'review receipt missing')
        result = self.unio(env, root, 'evidence', 'status', 'mock', 'ext')
        self.assertIn('review     : approved', result.stdout)
        self.assertFalse(self.calls.exists(), 'no provider may be started by the evidence path')

    def test_stale_invalid_and_missing_states(self):
        root, env = self.project()
        coord = root / 'coord'
        wt = root / 'wt' / 'mock'
        tasks = coord / 'tasks'
        write_task(tasks, 'ext2', '- work2.md', 'true')
        self.commit_external(env, wt, 'work2.md', 'more external work\n')
        head = self.run_git(env, wt, 'rev-parse', 'HEAD')
        report = root / 'report2.md'
        report.write_text('SUMMARY\nsecond external session\n')
        self.unio(env, root, 'evidence', 'import', 'mock', 'ext2',
                  '--revision', head, '--report', str(report))
        evidence = coord / 'external-evidence' / 'mock'
        record_path = evidence / 'ext2.evidence' / 'record.json'

        # Head moves: truthful stale state, re-import at the new head refused.
        self.run_git(env, wt, 'commit', '--allow-empty', '-qm', 'head moves')
        result = self.unio(env, root, 'evidence', 'status', 'mock', 'ext2', code=1)
        self.assertIn('import     : stale (head_changed)', result.stdout)
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext2',
                     '--revision', self.run_git(env, wt, 'rev-parse', 'HEAD'),
                     '--report', str(report), message='immutable')

        # Dirty checkout: stale, and import keeps refusing.
        (wt / 'stray2.txt').write_text('dirty\n')
        result = self.unio(env, root, 'evidence', 'status', 'mock', 'ext2', code=1)
        self.assertIn('checkout_dirty', result.stdout)
        self.assertIn('checkout   : dirty', result.stdout)
        self.refused(env, root, 'evidence', 'import', 'mock', 'ext2',
                     '--revision', self.run_git(env, wt, 'rev-parse', 'HEAD'),
                     '--report', str(report), message='not clean and committed')
        (wt / 'stray2.txt').unlink()

        # Modified task bytes invalidate the import binding.
        task_file = tasks / 'ext2.md'
        original = task_file.read_bytes()
        task_file.write_bytes(original + b'tampered\n')
        result = self.unio(env, root, 'evidence', 'status', 'mock', 'ext2', code=1)
        self.assertIn('task_modified', result.stdout)
        task_file.write_bytes(original)

        # Tampered archive: invalid state and a fail-closed review.
        with open(evidence / 'ext2.evidence' / 'report', 'ab') as handle:
            handle.write(b'X')
        result = self.unio(env, root, 'evidence', 'status', 'mock', 'ext2', code=2)
        self.assertIn('import     : invalid', result.stdout)
        self.assertIn('DIGEST MISMATCH', result.stdout)
        doc = json.loads(self.unio(env, root, 'evidence', 'status', 'mock', 'ext2', '--json', code=2).stdout)
        self.assertEqual(doc['state'], 'invalid')
        self.assertFalse(doc['report']['matches_record'])
        self.unio(env, root, 'verify', 'mock', 'ext2')
        self.refused(env, root, 'review', 'mock', 'ext2', 'revone',
                     message='imported external evidence is not current')
        (evidence / 'ext2.evidence' / 'report').write_bytes(report.read_bytes())

        # Removed record with a surviving archive is an invalid partial state.
        record_bytes = record_path.read_bytes()
        record_path.unlink()
        result = self.unio(env, root, 'evidence', 'status', 'mock', 'ext2', code=2)
        self.assertIn('incomplete external evidence bundle', result.stdout)
        record_path.write_bytes(record_bytes)

        # Back to current at the original revision.
        self.run_git(env, wt, 'reset', '-q', '--hard', head)
        self.unio(env, root, 'evidence', 'status', 'mock', 'ext2')

        # No import at all is an explicit truthful missing state.
        write_task(tasks, 'ghost', '- work3.md', 'true')
        result = self.unio(env, root, 'evidence', 'status', 'mock', 'ghost', code=1)
        self.assertIn('import     : missing', result.stdout)
        doc = json.loads(self.unio(env, root, 'evidence', 'status', 'mock', 'ghost', '--json', code=1).stdout)
        self.assertEqual(doc['state'], 'missing')
        self.assertIsNone(doc['import_record'])
        self.assertIsNone(doc['report'])
        self.assertFalse(self.calls.exists(), 'no provider may be started by the evidence path')

    def test_scope_violation_keeps_import_and_validation_separate(self):
        root, env = self.project()
        coord = root / 'coord'
        wt = root / 'wt' / 'mock'
        write_task(coord / 'tasks', 'ext3', '- allowed.txt', 'true')
        self.commit_external(env, wt, 'allowed.txt', 'in scope\n')
        self.commit_external(env, wt, 'outside.txt', 'out of scope\n')
        head = self.run_git(env, wt, 'rev-parse', 'HEAD')
        report = root / 'report3.md'
        report.write_text('SUMMARY\nthird external session\n')
        self.unio(env, root, 'evidence', 'import', 'mock', 'ext3',
                  '--revision', head, '--report', str(report))
        result = self.unio(env, root, 'verify', 'mock', 'ext3', code=1)
        self.assertIn('VIOLATION', result.stdout)
        # A current import never means passed tests: both facts stay visible.
        result = self.unio(env, root, 'evidence', 'status', 'mock', 'ext3')
        self.assertIn('import     : current', result.stdout)
        self.assertIn('validation : failed', result.stdout)
        doc = json.loads(self.unio(env, root, 'evidence', 'status', 'mock', 'ext3', '--json').stdout)
        self.assertEqual(doc['state'], 'current')
        self.assertEqual(doc['validation']['state'], 'failed')
        self.assertFalse(doc['validation']['current'] is None)
        self.assertFalse(self.calls.exists(), 'no provider may be started by the evidence path')


if __name__ == '__main__':
    unittest.main(verbosity=2)

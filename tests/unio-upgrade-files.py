#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Upgrade transaction and one-step rollback regression, fully offline.

Synthetic directories only: a fake official installer stages into private
temporary HOME/BIN/CONF/COMPLETION overrides and throwaway conf homes; no
network, real installation, user file, auth, template, project, provider or
session is touched, started or stopped. Covers the update->rollback cycle,
failure and staging refusals, partial-install undo, changed-file and
backup-integrity refusals, injected backup-publication and manifest-write
failures, recovery-directory preservation when an undo fails, preservation
of prior staging leftovers, symlink and path safety, maintenance-lock and
project-busy (lock-only, never STOP) refusals, installed-release rechecks
under the lock, mode enforcement on rollback, and custom configuration
preservation. The real unio-install.sh is never executed here.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]

OLD = '0.5.36'
NEW = '0.5.38'


def load_module():
    spec = importlib.util.spec_from_file_location(
        'unio_upgrade_files_test', SOURCE / 'tools' / 'unio_upgrade_files.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = load_module()


def read(path):
    with open(path) as handle:
        return handle.read()


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        digest.update(handle.read())
    return digest.hexdigest()


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as handle:
        handle.write(text)
    if mode is not None:
        os.chmod(path, mode)
    return path


def fake_installer(directory, version, *, fail=False, wrong_version=None,
                   symlink=False):
    """A fake of the official installer: same overrides, tiny output."""
    body = f'''#!/usr/bin/env bash
set -euo pipefail
BIN_DIR="${{UNIO_BIN_DIR:?}}"
CONF_DIR="${{UNIO_CONF_DIR:?}}"
COMP_DIR="${{UNIO_COMPLETION_DIR:?}}"
mkdir -p "$BIN_DIR" "$CONF_DIR/lib/toolset" "$CONF_DIR/legal" \\
  "$CONF_DIR/templates" "$CONF_DIR/playbooks" "$COMP_DIR"
printf '%s\\n' 'lib core {version}' > "$CONF_DIR/lib/core.py"
printf '%s\\n' 'lib tool {version}' > "$CONF_DIR/lib/toolset/helper.py"
printf '%s\\n' 'license {version}' > "$CONF_DIR/legal/LICENSE"
if [ ! -e "$CONF_DIR/templates/BASE.md" ]; then
  printf '%s\\n' 'template base {version}' > "$CONF_DIR/templates/BASE.md"
fi
if [ ! -e "$CONF_DIR/templates/EXTRA.md" ]; then
  printf '%s\\n' 'template extra {version}' > "$CONF_DIR/templates/EXTRA.md"
fi
if [ ! -f "$CONF_DIR/agents.conf" ]; then
  printf '%s\\n' 'default agents' > "$CONF_DIR/agents.conf"
fi
printf '%s\\n' 'playbook {version}' > "$CONF_DIR/playbooks/PLAY.md"
cat > "$BIN_DIR/unio" <<'STUBEOF'
#!/usr/bin/env bash
echo "Unio {wrong_version or version} ($0)"
echo "Your AIs, in sync."
echo "config: ${{UNIO_CONF_DIR:-$HOME/.config/unio}}/agents.conf"
STUBEOF
chmod +x "$BIN_DIR/unio"
printf '%s\\n' 'completion {version}' > "$COMP_DIR/unio"
'''
    if symlink:
        body += 'ln -s /etc "$CONF_DIR/lib/evil"\n'
    if fail:
        body += 'echo boom >&2\nexit 3\n'
    path = os.path.join(directory, 'installer-%s.sh' % version)
    write(path, body, 0o755)
    return path


def seed_install(root, version=OLD):
    """A synthetic prior installation with custom user state."""
    layout = {
        'conf': os.path.join(root, 'conf dir'),
        'bin': os.path.join(root, 'bin dir'),
        'comp': os.path.join(root, 'completions'),
    }
    for path in layout.values():
        os.makedirs(path, exist_ok=True)
    conf, bin_dir, comp = layout['conf'], layout['bin'], layout['comp']
    write(os.path.join(conf, 'lib', 'core.py'), 'lib core %s\n' % version)
    write(os.path.join(conf, 'legal', 'LICENSE'), 'license %s\n' % version)
    write(os.path.join(conf, 'templates', 'BASE.md'), 'custom template\n')
    write(os.path.join(conf, 'agents.conf'), 'custom agents\n')
    binary = write(os.path.join(bin_dir, 'unio'),
                   '#!/usr/bin/env bash\necho "Unio %s ($0)"\n' % version,
                   0o750)
    completion = write(os.path.join(comp, 'unio'), 'completion %s\n' % version)
    return {'root': root, 'conf': conf, 'binary': binary,
            'completion': completion}


def call_upgrade(layout, installer, *, current=OLD, target=NEW, root=None):
    return M.upgrade(
        Path(installer), conf=Path(layout['conf']),
        binary=Path(layout['binary']), completion=Path(layout['completion']),
        current=current, target=target, root=None if root is None
        else Path(root))


def call_rollback(layout, *, current=NEW, root=None):
    return M.rollback(
        conf=Path(layout['conf']), binary=Path(layout['binary']),
        completion=Path(layout['completion']), current=current,
        root=None if root is None else Path(root))


class Locker:
    """A child process holding flock on a file until stopped."""

    CODE = ('import fcntl, sys, time\n'
            'fd = open(sys.argv[1], "a+")\n'
            'fcntl.flock(fd, fcntl.LOCK_%s | fcntl.LOCK_NB)\n'
            'print("ready", flush=True)\n'
            'time.sleep(600)\n')

    def __init__(self, path, shared=False):
        mode = 'SH' if shared else 'EX'
        self.proc = subprocess.Popen(
            [sys.executable, '-c', self.CODE % mode, path],
            stdout=subprocess.PIPE, text=True)
        self.proc.stdout.readline()

    def stop(self):
        self.proc.terminate()
        self.proc.wait()
        self.proc.stdout.close()


class UpgradeRollbackTests(unittest.TestCase):

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix='unio-upgrade-files-test-')
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)

    def test_update_then_rollback_roundtrip_preserves_custom_state(self):
        layout = seed_install(self.work)
        before = {rel: sha256(os.path.join(layout['conf'], rel))
                  for rel in ('lib/core.py', 'legal/LICENSE',
                              'templates/BASE.md', 'agents.conf')}
        installer = fake_installer(self.work, NEW)
        self.assertEqual(call_upgrade(layout, installer), NEW)
        conf = layout['conf']
        # Installed files updated, new nested lib file and template added.
        self.assertEqual(read(os.path.join(conf, 'lib', 'core.py')),
                         'lib core %s\n' % NEW)
        self.assertEqual(
            read(os.path.join(conf, 'lib', 'toolset', 'helper.py')),
            'lib tool %s\n' % NEW)
        self.assertEqual(read(os.path.join(conf, 'legal', 'LICENSE')),
                         'license %s\n' % NEW)
        self.assertTrue(os.path.exists(
            os.path.join(conf, 'templates', 'EXTRA.md')))
        out = subprocess.run([layout['binary'], 'version'],
                             capture_output=True, text=True)
        self.assertIn('Unio %s' % NEW, out.stdout)
        # Custom user state preserved byte-exact; mode preserved.
        for rel in ('templates/BASE.md', 'agents.conf'):
            self.assertEqual(sha256(os.path.join(conf, rel)), before[rel],
                             rel)
        self.assertEqual(read(os.path.join(conf, 'agents.conf')),
                         'custom agents\n')
        self.assertEqual(read(os.path.join(conf, 'templates', 'BASE.md')),
                         'custom template\n')
        self.assertEqual(stat.S_IMODE(os.stat(layout['binary']).st_mode),
                         0o750)
        manifest = json.loads(read(os.path.join(
            conf, '.unio-rollback', 'manifest.json')))
        self.assertEqual((manifest['from'], manifest['to']), (OLD, NEW))
        # Rollback restores the exact prior installation.
        self.assertEqual(call_rollback(layout), OLD)
        self.assertEqual(read(os.path.join(conf, 'lib', 'core.py')),
                         'lib core %s\n' % OLD)
        self.assertFalse(os.path.exists(
            os.path.join(conf, 'lib', 'toolset', 'helper.py')))
        self.assertFalse(os.path.exists(
            os.path.join(conf, 'templates', 'EXTRA.md')))
        self.assertEqual(read(os.path.join(conf, 'templates', 'BASE.md')),
                         'custom template\n')
        self.assertEqual(read(layout['completion']),
                         'completion %s\n' % OLD)
        self.assertEqual(stat.S_IMODE(os.stat(layout['binary']).st_mode),
                         0o750)
        for rel, digest in before.items():
            if rel == 'lib/core.py':
                continue
            self.assertEqual(sha256(os.path.join(conf, rel)), digest, rel)
        out = subprocess.run([layout['binary'], 'version'],
                             capture_output=True, text=True)
        self.assertIn('Unio %s' % OLD, out.stdout)
        self.assertFalse(os.path.exists(os.path.join(conf, '.unio-rollback')))
        self.assertFalse([name for name in os.listdir(conf)
                          if name.startswith('.unio-rollback')])

    def test_same_older_or_malformed_targets_are_refused_untouched(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        before = sha256(layout['binary'])
        for target in (OLD, '0.5.35', 'v1.2.3', '1.2', ''):
            with self.assertRaises(RuntimeError):
                call_upgrade(layout, installer, target=target)
        with self.assertRaises(RuntimeError):
            call_upgrade(layout, installer, current='v0.5.36', target=NEW)
        self.assertEqual(sha256(layout['binary']), before)
        self.assertFalse(os.path.exists(
            os.path.join(layout['conf'], '.unio-rollback')))

    def test_failing_installer_changes_nothing_and_keeps_no_backup(self):
        layout = seed_install(self.work)
        before = {path: sha256(path) for path in
                  (layout['binary'], layout['completion'],
                   os.path.join(layout['conf'], 'lib', 'core.py'))}
        installer = fake_installer(self.work, NEW, fail=True)
        with self.assertRaises(RuntimeError):
            call_upgrade(layout, installer)
        for path, digest in before.items():
            self.assertEqual(sha256(path), digest)
        conf = layout['conf']
        self.assertFalse(os.path.exists(os.path.join(conf, '.unio-rollback')))
        self.assertFalse([name for name in os.listdir(conf)
                          if name.startswith('.unio-rollback')])

    def test_staged_version_mismatch_refuses_before_any_install(self):
        layout = seed_install(self.work)
        before = sha256(layout['binary'])
        installer = fake_installer(self.work, NEW, wrong_version='9.9.9')
        with self.assertRaises(RuntimeError) as caught:
            call_upgrade(layout, installer)
        self.assertIn('9.9.9', str(caught.exception))
        self.assertEqual(sha256(layout['binary']), before)

    def test_failed_next_upgrade_keeps_prior_successful_backup(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        self.assertEqual(call_upgrade(layout, installer), NEW)
        manifest_path = os.path.join(layout['conf'], '.unio-rollback',
                                     'manifest.json')
        good = read(manifest_path)
        installer2 = fake_installer(self.work, '0.5.39', fail=True)
        with self.assertRaises(RuntimeError):
            call_upgrade(layout, installer2, target='0.5.39')
        self.assertEqual(read(manifest_path), good)
        self.assertEqual(call_rollback(layout), OLD)
        out = subprocess.run([layout['binary'], 'version'],
                             capture_output=True, text=True)
        self.assertIn('Unio %s' % OLD, out.stdout)

    def test_partial_install_is_undone_and_state_is_exact(self):
        if os.geteuid() == 0:
            self.skipTest('permission-based failure injection needs non-root')
        layout = seed_install(self.work)
        before = {path: sha256(path) for path in
                  (layout['binary'], layout['completion'],
                   os.path.join(layout['conf'], 'lib', 'core.py'),
                   os.path.join(layout['conf'], 'legal', 'LICENSE'))}
        installer = fake_installer(self.work, NEW)
        # Make legal/ unwritable: lib is installed first, then legal fails.
        os.chmod(os.path.join(layout['conf'], 'legal'), 0o500)
        self.addCleanup(os.chmod,
                        os.path.join(layout['conf'], 'legal'), 0o755)
        with self.assertRaises(RuntimeError):
            call_upgrade(layout, installer)
        for path, digest in before.items():
            self.assertEqual(sha256(path), digest, path)
        conf = layout['conf']
        self.assertFalse(os.path.exists(
            os.path.join(conf, 'lib', 'toolset', 'helper.py')))
        self.assertFalse(os.path.exists(os.path.join(conf, '.unio-rollback')))
        self.assertFalse([name for name in os.listdir(conf)
                          if name.startswith('.unio-rollback')])

    def test_symlinks_and_nonregular_destinations_are_refused(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        core = os.path.join(layout['conf'], 'lib', 'core.py')
        aside = core + '.aside'
        os.rename(core, aside)
        os.symlink(layout['binary'], core)
        with self.assertRaises(RuntimeError):
            call_upgrade(layout, installer)
        os.unlink(core)
        os.rename(aside, core)
        # A symlinked binary destination is refused before staging installs.
        real = layout['binary'] + '.real'
        os.rename(layout['binary'], real)
        os.symlink(real, layout['binary'])
        with self.assertRaises(RuntimeError):
            call_upgrade(layout, installer)
        os.unlink(layout['binary'])
        os.rename(real, layout['binary'])
        # A symlink inside the staged tree is refused.
        evil = fake_installer(self.work, NEW, symlink=True)
        with self.assertRaises(RuntimeError):
            call_upgrade(layout, evil)
        # A symlinked maintenance lock is refused.
        lock = os.path.join(layout['conf'], '.unio-maintenance.lock')
        if os.path.lexists(lock):
            os.unlink(lock)
        os.symlink('/etc/hosts', lock)
        with self.assertRaises(RuntimeError):
            call_upgrade(layout, installer)
        os.unlink(lock)

    def test_lock_contention_refuses_upgrade_and_rollback(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        lock = os.path.join(layout['conf'], '.unio-maintenance.lock')
        for shared in (False, True):
            holder = Locker(lock, shared=shared)
            try:
                with self.assertRaises(RuntimeError) as caught:
                    call_upgrade(layout, installer)
                self.assertIn('maintenance', str(caught.exception))
                with self.assertRaises(RuntimeError):
                    call_rollback(layout)
            finally:
                holder.stop()
        self.assertEqual(call_upgrade(layout, installer), NEW)
        self.assertEqual(call_rollback(layout), OLD)

    def test_busy_project_refuses_but_quiet_and_outside_project_proceed(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        project = os.path.join(self.work, 'project')
        os.makedirs(os.path.join(project, 'coord', '.locks'))
        # Quiet project without locks proceeds.
        self.assertEqual(call_upgrade(layout, installer, root=project), NEW)
        self.assertEqual(call_rollback(layout, root=project), OLD)
        # A held worker lock (worker, lead session or review activity)
        # refuses both directions.
        worker_lock = os.path.join(project, 'coord', '.locks',
                                   'worker.lock')
        holder = Locker(worker_lock)
        try:
            with self.assertRaises(RuntimeError) as caught:
                call_upgrade(layout, installer, root=project)
            self.assertIn('project work is active', str(caught.exception))
            with self.assertRaises(RuntimeError):
                call_rollback(layout, root=project)
        finally:
            holder.stop()
        # An unusual lock file is ambiguous and refuses read-only.
        evil = os.path.join(project, 'coord', '.locks', 'evil.lock')
        os.symlink('/etc/hosts', evil)
        with self.assertRaises(RuntimeError) as caught:
            call_upgrade(layout, installer, root=project)
        self.assertIn('unsafe project lock file', str(caught.exception))
        os.unlink(evil)
        # A directory squatting on a lock name is ambiguous as well,
        # exactly like the engine's lock probe treats it.
        squat = os.path.join(project, 'coord', '.locks', 'squat.lock')
        os.mkdir(squat)
        with self.assertRaises(RuntimeError) as caught:
            call_upgrade(layout, installer, root=project)
        self.assertIn('unsafe project lock file', str(caught.exception))
        with self.assertRaises(RuntimeError):
            call_rollback(layout, root=project)
        os.rmdir(squat)
        # A project STOP only blocks new project work: maintenance
        # proceeds and the marker is left untouched.
        stop = write(os.path.join(project, 'coord', 'STOP'), 'stop\n')
        self.assertEqual(call_upgrade(layout, installer, root=project), NEW)
        self.assertEqual(read(stop), 'stop\n')
        self.assertEqual(call_rollback(layout, root=project), OLD)
        self.assertTrue(os.path.exists(stop))
        os.unlink(stop)
        # Outside-project use (no root) and a bogus root are handled.
        self.assertEqual(call_upgrade(layout, installer), NEW)
        with self.assertRaises(RuntimeError) as caught:
            call_upgrade(layout, installer, current=NEW, target='0.5.40',
                         root=os.path.join(self.work, 'nope'))
        self.assertIn('project root', str(caught.exception))
        self.assertEqual(call_rollback(layout), OLD)

    def test_changed_installed_or_backup_files_block_rollback(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        self.assertEqual(call_upgrade(layout, installer), NEW)
        core = os.path.join(layout['conf'], 'lib', 'core.py')
        original = read(core)
        # A modified installed file refuses rollback.
        write(core, 'tampered\n')
        with self.assertRaises(RuntimeError) as caught:
            call_rollback(layout)
        self.assertIn('changed since the upgrade', str(caught.exception))
        write(core, original)
        # A modified backup blob refuses rollback without touching anything.
        blob = os.path.join(layout['conf'], '.unio-rollback', 'files',
                            'lib', 'core.py')
        blob_original = read(blob)
        write(blob, 'tampered backup\n')
        with self.assertRaises(RuntimeError) as caught:
            call_rollback(layout)
        self.assertIn('backup data changed', str(caught.exception))
        write(blob, blob_original)
        self.assertEqual(call_rollback(layout), OLD)
        self.assertEqual(read(core), 'lib core %s\n' % OLD)

    def test_rollback_refuses_without_backup_or_for_other_install(self):
        layout = seed_install(self.work)
        with self.assertRaises(RuntimeError) as caught:
            call_rollback(layout, current=OLD)
        self.assertIn('no rollback backup', str(caught.exception))
        installer = fake_installer(self.work, NEW)
        self.assertEqual(call_upgrade(layout, installer), NEW)
        other = os.path.join(self.work, 'other binary')
        os.rename(layout['binary'], other)
        self.addCleanup(os.rename, other, layout['binary'])
        with self.assertRaises(RuntimeError) as caught:
            M.rollback(conf=Path(layout['conf']), binary=Path(other),
                      completion=Path(layout['completion']),
                      current=NEW, root=None)
        self.assertIn('does not match this installation',
                      str(caught.exception))

    def test_tampered_manifest_with_traversal_key_is_refused(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        self.assertEqual(call_upgrade(layout, installer), NEW)
        manifest = os.path.join(layout['conf'], '.unio-rollback',
                                'manifest.json')
        doc = json.loads(read(manifest))
        doc['files']['lib/../../evil'] = {
            'existed': False, 'post_sha256': sha256(layout['binary']),
            'post_mode': 0o755}
        write(manifest, json.dumps(doc))
        with self.assertRaises(RuntimeError) as caught:
            call_rollback(layout)
        self.assertIn('unsafe backup path', str(caught.exception))
        # The install is untouched by the refusal.
        self.assertEqual(read(os.path.join(layout['conf'], 'lib', 'core.py')),
                         'lib core %s\n' % NEW)

    def test_relative_paths_and_missing_installer_are_refused(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        with self.assertRaises(RuntimeError):
            M.upgrade(Path(os.path.relpath(installer, self.work)),
                      conf=Path(layout['conf']),
                      binary=Path(layout['binary']),
                      completion=Path(layout['completion']),
                      current=OLD, target=NEW, root=None)
        with self.assertRaises(RuntimeError):
            M.upgrade(Path(os.path.join(self.work, 'missing.sh')),
                      conf=Path(layout['conf']),
                      binary=Path(layout['binary']),
                      completion=Path(layout['completion']),
                      current=OLD, target=NEW, root=None)
        missing_conf = os.path.join(self.work, 'absent conf')
        with self.assertRaises(RuntimeError):
            M.upgrade(Path(installer), conf=Path(missing_conf),
                      binary=Path(layout['binary']),
                      completion=Path(layout['completion']),
                      current=OLD, target=NEW, root=None)

    def test_publication_failure_restores_install_and_prior_backup(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        self.assertEqual(call_upgrade(layout, installer), NEW)
        watched = (layout['binary'], layout['completion'],
                   os.path.join(layout['conf'], 'lib', 'core.py'),
                   os.path.join(layout['conf'], 'lib', 'toolset',
                                'helper.py'),
                   os.path.join(layout['conf'], 'legal', 'LICENSE'))
        before = {path: (sha256(path), stat.S_IMODE(os.stat(path).st_mode))
                  for path in watched}
        installer2 = fake_installer(self.work, '0.5.39')
        real_rename = os.rename

        def flaky_rename(src, dst):
            # Fail only the final staging-to-slot rename of publication.
            if os.path.basename(str(src)).startswith(M.NEXT_PREFIX):
                raise OSError('injected publication failure')
            return real_rename(src, dst)

        os.rename = flaky_rename
        try:
            with self.assertRaises(RuntimeError) as caught:
                call_upgrade(layout, installer2, current=NEW,
                             target='0.5.39')
        finally:
            os.rename = real_rename
        self.assertIn('cannot replace the rollback backup',
                      str(caught.exception))
        for path, (digest, mode) in before.items():
            self.assertEqual(sha256(path), digest, path)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), mode,
                             path)
        conf = layout['conf']
        self.assertEqual(sorted(name for name in os.listdir(conf)
                                if name.startswith('.unio-rollback')),
                         ['.unio-rollback'])
        # The prior successful backup still rolls the first upgrade back.
        self.assertEqual(call_rollback(layout), OLD)
        out = subprocess.run([layout['binary'], 'version'],
                             capture_output=True, text=True)
        self.assertIn('Unio %s' % OLD, out.stdout)

    def test_manifest_write_failure_installs_nothing_and_keeps_backup(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        self.assertEqual(call_upgrade(layout, installer), NEW)
        watched = (layout['binary'], layout['completion'],
                   os.path.join(layout['conf'], 'lib', 'core.py'))
        before = {path: sha256(path) for path in watched}
        installer2 = fake_installer(self.work, '0.5.39')
        real_replace = os.replace

        def flaky_replace(src, dst):
            # Fail only the prewritten-manifest publication step.
            if os.path.basename(str(src)).startswith('.manifest-'):
                raise OSError('injected manifest failure')
            return real_replace(src, dst)

        os.replace = flaky_replace
        try:
            with self.assertRaises(RuntimeError) as caught:
                call_upgrade(layout, installer2, current=NEW,
                             target='0.5.39')
        finally:
            os.replace = real_replace
        self.assertIn('cannot write rollback backup manifest',
                      str(caught.exception))
        for path, digest in before.items():
            self.assertEqual(sha256(path), digest, path)
        conf = layout['conf']
        self.assertEqual(sorted(name for name in os.listdir(conf)
                                if name.startswith('.unio-rollback')),
                         ['.unio-rollback'])
        self.assertEqual(call_rollback(layout), OLD)

    def test_undo_incomplete_preserves_recovery_directory(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        real_replace_file = M._replace_file
        calls = {'count': 0}

        def flaky_replace_file(src, dest, mode, label):
            calls['count'] += 1
            # Six install writes; fail the bin install (6) and the first
            # undo write (7) so the automatic undo is incomplete.
            if calls['count'] in (6, 7):
                raise RuntimeError('injected')
            return real_replace_file(src, dest, mode, label)

        M._replace_file = flaky_replace_file
        try:
            with self.assertRaises(RuntimeError) as caught:
                call_upgrade(layout, installer)
        finally:
            M._replace_file = real_replace_file
        message = str(caught.exception)
        self.assertIn('undo incomplete', message)
        self.assertIn('manual recovery', message)
        conf = layout['conf']
        leftovers = [name for name in os.listdir(conf)
                     if name.startswith(M.NEXT_PREFIX)]
        self.assertEqual(len(leftovers), 1)
        recovery = os.path.join(conf, leftovers[0])
        self.assertIn(recovery, message)
        self.assertTrue(os.path.isfile(
            os.path.join(recovery, 'manifest.json')))
        self.assertTrue(os.path.isdir(os.path.join(recovery, 'files')))
        # The live backup slot was never created by the failed attempt.
        self.assertFalse(os.path.exists(
            os.path.join(conf, '.unio-rollback')))
        # The unrestored file keeps the new content; the operator is told.
        self.assertEqual(read(layout['completion']),
                         'completion %s\n' % NEW)

    def test_prior_staging_leftovers_are_never_deleted(self):
        layout = seed_install(self.work)
        conf = layout['conf']
        stale_next = os.path.join(conf, M.NEXT_PREFIX + 'oldattempt')
        stale_retired = os.path.join(conf, M.RETIRED_PREFIX + 'oldattempt')
        stale_note = os.path.join(conf, M.NEXT_PREFIX + 'note')
        os.mkdir(stale_next)
        write(os.path.join(stale_next, 'evidence.txt'), 'evidence\n')
        os.mkdir(stale_retired)
        write(os.path.join(stale_retired, 'evidence.txt'), 'evidence\n')
        write(stale_note, 'note\n')
        installer = fake_installer(self.work, NEW)
        self.assertEqual(call_upgrade(layout, installer), NEW)
        self.assertEqual(read(os.path.join(stale_next, 'evidence.txt')),
                         'evidence\n')
        self.assertEqual(read(os.path.join(stale_retired, 'evidence.txt')),
                         'evidence\n')
        self.assertEqual(read(stale_note), 'note\n')
        self.assertEqual(call_rollback(layout), OLD)
        self.assertTrue(os.path.isdir(stale_next))
        self.assertTrue(os.path.isdir(stale_retired))
        self.assertTrue(os.path.isfile(stale_note))

    def test_rollback_enforces_current_target_and_modes(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        self.assertEqual(call_upgrade(layout, installer), NEW)
        # A stale invocation reporting the wrong installed release refuses.
        with self.assertRaises(RuntimeError) as caught:
            call_rollback(layout, current=OLD)
        self.assertIn('installed release is', str(caught.exception))
        # current must equal the manifest target exactly.
        manifest = os.path.join(layout['conf'], '.unio-rollback',
                                'manifest.json')
        doc = json.loads(read(manifest))
        doc['to'] = '0.5.39'
        write(manifest, json.dumps(doc))
        with self.assertRaises(RuntimeError) as caught:
            call_rollback(layout)
        self.assertIn('does not match the backup', str(caught.exception))
        doc['to'] = NEW
        write(manifest, json.dumps(doc))
        # A mode change on an installed file blocks rollback read-only.
        os.chmod(layout['binary'], 0o700)
        with self.assertRaises(RuntimeError) as caught:
            call_rollback(layout)
        self.assertIn('changed since the upgrade', str(caught.exception))
        os.chmod(layout['binary'], 0o750)
        self.assertEqual(call_rollback(layout), OLD)
        self.assertEqual(stat.S_IMODE(os.stat(layout['binary']).st_mode),
                         0o750)

    def test_stale_upgrade_rechecks_installed_release(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        self.assertEqual(call_upgrade(layout, installer), NEW)
        before = sha256(layout['binary'])
        manifest = read(os.path.join(layout['conf'], '.unio-rollback',
                                     'manifest.json'))
        installer2 = fake_installer(self.work, '0.5.39')
        with self.assertRaises(RuntimeError) as caught:
            call_upgrade(layout, installer2, current=OLD, target='0.5.39')
        self.assertIn('installed release is', str(caught.exception))
        self.assertIn(NEW, str(caught.exception))
        self.assertEqual(sha256(layout['binary']), before)
        self.assertEqual(read(os.path.join(layout['conf'], '.unio-rollback',
                                           'manifest.json')), manifest)
        # The good backup still rolls the first upgrade back.
        self.assertEqual(call_rollback(layout), OLD)

    def test_mid_restore_failure_is_undone_or_preserved(self):
        layout = seed_install(self.work)
        installer = fake_installer(self.work, NEW)
        self.assertEqual(call_upgrade(layout, installer), NEW)
        conf = layout['conf']
        watched = {path: sha256(path) for path in
                   (layout['binary'], layout['completion'],
                    os.path.join(conf, 'lib', 'core.py'),
                    os.path.join(conf, 'legal', 'LICENSE'))}
        real_replace_file = M._replace_file
        calls = {'count': 0}

        def flaky_replace_file(src, dest, mode, label):
            calls['count'] += 1
            # Restore writes core(1), LICENSE(2), completion(3), bin(4);
            # failing call 2 aborts the restore after core was restored.
            if calls['count'] == 2:
                raise RuntimeError('injected')
            return real_replace_file(src, dest, mode, label)

        M._replace_file = flaky_replace_file
        try:
            with self.assertRaises(RuntimeError):
                call_rollback(layout)
        finally:
            M._replace_file = real_replace_file
        # The undo restored the already-replaced file; nothing else moved.
        for path, digest in watched.items():
            self.assertEqual(sha256(path), digest, path)
        self.assertTrue(os.path.exists(os.path.join(conf,
                                                   '.unio-rollback')))
        self.assertEqual(call_rollback(layout), OLD)

        # When the undo itself fails, the backup is preserved for manual
        # recovery instead of being discarded.
        self.assertEqual(call_upgrade(layout, installer), NEW)
        calls['count'] = 0

        def flakier_replace_file(src, dest, mode, label):
            calls['count'] += 1
            # Fail the LICENSE restore (2) and the first undo write (3).
            if calls['count'] in (2, 3):
                raise RuntimeError('injected')
            return real_replace_file(src, dest, mode, label)

        M._replace_file = flakier_replace_file
        try:
            with self.assertRaises(RuntimeError) as caught:
                call_rollback(layout)
        finally:
            M._replace_file = real_replace_file
        message = str(caught.exception)
        self.assertIn('undo incomplete', message)
        self.assertIn('manual recovery', message)
        self.assertIn(os.path.join(conf, '.unio-rollback'), message)
        self.assertTrue(os.path.isfile(os.path.join(
            conf, '.unio-rollback', 'manifest.json')))


if __name__ == '__main__':
    unittest.main()

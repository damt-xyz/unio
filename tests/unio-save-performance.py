#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors.
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Installed offline save workflows and descriptor-bound storage validation."""
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import types
import zlib
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
passed = 0


def check(label, condition):
    global passed
    assert condition, label
    passed += 1
    print('PASS ' + label, flush=True)


with tempfile.TemporaryDirectory(prefix='save-performance-') as directory:
    base = Path(directory)
    env = dict(os.environ, UNIO_BIN_DIR=str(base/'bin'), UNIO_CONF_DIR=str(base/'conf'),
               UNIO_COMPLETION_DIR=str(base/'completion'), UNIO_AUTO_VERIFY='0',
               UNIO_AUTO_SYNC='0', UNIO_SAVE_CAPTURE_TIMEOUT='300',
               GIT_AUTHOR_NAME='mock', GIT_COMMITTER_NAME='mock',
               GIT_AUTHOR_EMAIL='mock@example.invalid', GIT_COMMITTER_EMAIL='mock@example.invalid')
    env.pop('UNIO_SAVE_TEST_FAULT', None)
    env.pop('UNIO_SAVE_COMPRESSION', None)
    subprocess.run(['bash', str(SOURCE/'unio-install.sh')], env=env,
                   check=True, capture_output=True, timeout=120)
    engine = base/'bin/unio'
    calls = base/'provider-calls'
    (base/'conf/agents.conf').write_text("mock=bash -c 'echo invoked >> \"%s\"; exit 99'\n" % calls)
    root = base/'project with spaces'; repo = root/'repo'; repo.mkdir(parents=True)

    def git(where, *args):
        return subprocess.check_output(['git', '-C', str(where), *args], env=env, stderr=subprocess.PIPE)

    def unio(*args):
        return subprocess.run([str(engine), *args], cwd=repo, env=env,
                              capture_output=True, text=True, timeout=180)

    (repo/'file.txt').write_bytes(b'base\n')
    git(repo, 'init', '-q', '-b', 'main'); git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'base')
    check('real Git workers initialize', unio('init', 'mock-source', 'mock-dest').returncode == 0)
    unio('stop')
    (root/'coord/tasks/T.md').write_text('# T\nOffline only\n')
    wt = root/'wt/mock-source'
    (wt/'committed.txt').write_bytes(b'carried commit\n')
    git(wt, 'add', 'committed.txt'); git(wt, 'commit', '-qm', 'carried')
    (wt/'file.txt').write_bytes(b'staged\0bytes\n'); git(wt, 'add', 'file.txt')
    (wt/'file.txt').write_bytes(b'working\0bytes\n')
    (wt/'new.bin').write_bytes(bytes(range(256)))
    created = unio('save', 'create', 'mock-source', 'T')
    match = re.search(r'^saved ([0-9a-f]{32}):', created.stdout, re.M)
    check('installed save succeeds', created.returncode == 0 and match is not None)
    sid = match[1]; store = root/'coord/saves'; original = store/sid
    template = base/'template'; shutil.copytree(original, template)
    body = engine.read_text().split("<<'SAVES_PY'\n", 1)[1].split('\nSAVES_PY\n', 1)[0]
    module = types.ModuleType('installed_save_performance')
    exec(compile(body.rsplit('sys.exit(main(sys.argv[1:]))', 1)[0], str(engine), 'exec'), module.__dict__)

    def clone(number, worker='old-worker'):
        key = '%032x' % number; dest = store/key; shutil.copytree(template, dest)
        doc = json.loads((dest/'manifest.json').read_text())
        doc.update(save_id=key, worker=worker, published_at='2026-10-01T00:00:%02d+00:00' % number)
        (dest/'manifest.json').write_text(json.dumps(doc)+'\n')
        return key, dest

    # This count is through the installed helper, not a mirrored loader.
    counts = collections.Counter(); private_at = module.private_at

    def counted(dfd, name, kind):
        counts[kind] += 1
        return private_at(dfd, name, kind)

    with patch.object(module, 'private_at', counted):
        loaded = module.load_save(str(original), sid, True)
    check('deep loader avoids pathname file preflight for body bytes', counts['file'] == 1)
    check('loaded worktree bytes exact', b'working\0bytes\n' in loaded['bodies'].values())
    check('loaded index bytes exact', b'staged\0bytes\n' in loaded['bodies'].values())
    restored = unio('save', 'restore', sid, 'mock-dest')
    check('installed exact restore succeeds', restored.returncode == 0)
    dest = root/'wt/mock-dest'
    check('restore worktree bytes exact', (dest/'file.txt').read_bytes() == (wt/'file.txt').read_bytes()
          and (dest/'new.bin').read_bytes() == (wt/'new.bin').read_bytes())
    check('restore carried commit exact', git(dest, 'rev-parse', 'HEAD') == git(wt, 'rev-parse', 'HEAD')
          and (dest/'committed.txt').read_bytes() == b'carried commit\n')
    check('restore index exact', git(dest, 'ls-files', '--stage', '-z') == git(wt, 'ls-files', '--stage', '-z'))
    # Claimed source is pinned. A different worker's newest must also survive.
    old = [clone(n, 'mock-source') for n in range(1, 7)]
    newest, _ = clone(7, 'other-worker')
    (wt/'new.bin').write_bytes(b'next state')
    check('retention capture succeeds', unio('save', 'create', 'mock-source', 'T').returncode == 0)
    check('claim pin and other worker newest survive', original.exists() and (store/newest).exists())
    check('retention really archives older unpinned snapshots',
          any((store/'archive'/key/'snapshot').exists() for key, _ in old))
    check('archived byte accounting remains available', unio('save', 'usage', '--json').returncode == 0)

    def refused(path, key):
        try:
            module.load_save(str(path), key, True)
        except module.Refuse:
            return True
        return False

    bad_id, bad = clone(10, 'corrupt-worker')
    check('metadata-only observation remains explicitly separate',
          'bodies' not in module.load_save(str(bad), bad_id, False))
    pooled = next((bad/'pool').iterdir()); exact = pooled.read_bytes()
    pooled.write_bytes(b'z'*len(exact))
    check('same-size corrupted old body refused', refused(bad, bad_id))
    bad_manifest_id, bad_manifest = clone(11, 'corrupt-worker')
    (bad_manifest/'manifest.json').write_text('{}\n')
    check('corrupted old manifest refused', refused(bad_manifest, bad_manifest_id))
    unsafe_id, unsafe = clone(12, 'unsafe-worker')
    unsafe_file = next((unsafe/'pool').iterdir()); target = base/'outside'; target.write_bytes(unsafe_file.read_bytes())
    unsafe_file.unlink(); unsafe_file.symlink_to(target)
    check('stored symlink refused', refused(unsafe, unsafe_id))
    hard_id, hard = clone(13, 'unsafe-worker')
    hard_file = next((hard/'pool').iterdir()); os.link(hard_file, base/'hard-link')
    check('stored hardlink refused', refused(hard, hard_id))
    mode_id, mode = clone(14, 'unsafe-worker')
    mode_file = next((mode/'pool').iterdir()); mode_file.chmod(0o644)
    check('stored mode refused', refused(mode, mode_id))
    bundle_id, bundle_bad = clone(16, 'bundle-worker')
    bundle_file = bundle_bad/'bundle'; bundle_bytes = bundle_file.read_bytes()
    bundle_file.write_bytes(b'z'*len(bundle_bytes))
    check('corrupted carried bundle refused', refused(bundle_bad, bundle_id))
    fifo_id, fifo_bad = clone(17, 'fifo-worker')
    fifo_file = next((fifo_bad/'pool').iterdir()); fifo_file.unlink(); os.mkfifo(fifo_file, 0o600)
    check('stored FIFO refused without blocking', refused(fifo_bad, fifo_id))
    protected = [bad, bad_manifest, unsafe, hard, mode, bundle_bad, fifo_bad]
    # Folded retention traversal: every active save, valid or corrupt, is
    # loaded exactly once and deep; no active save takes a separate
    # metadata-only pass before the deep validation.
    real_load_save, loads = module.load_save, collections.Counter()

    def counting_load(path, save_id, deep):
        loads[(save_id, deep)] += 1
        return real_load_save(path, save_id, deep)

    active_ids = {p.name for p in store.iterdir() if re.fullmatch('[0-9a-f]{32}', p.name)}
    with patch.object(module, 'load_save', counting_load):
        module.retention_plan(str(store), 'mock-source', module.Budget(60))
    check('retention deep-loads every active save exactly once',
          bool(active_ids) and all(loads[(sid, True)] == 1 for sid in active_ids))
    check('retention performs no duplicate metadata-only pass over active saves',
          all(loads[(sid, False)] == 0 for sid in active_ids))
    before = {str(p): hashlib.sha256((p/'manifest.json').read_bytes()).hexdigest() for p in protected}
    (wt/'new.bin').write_bytes(b'after corrupt history')
    result = unio('save', 'create', 'mock-source', 'T')
    check('capture preserves corrupt evidence', result.returncode == 0
          and all(p.exists() and hashlib.sha256((p/'manifest.json').read_bytes()).hexdigest() == before[str(p)]
                  for p in protected))
    inspected = unio('save', 'inspect', '--worker', 'mock-source', '--json')
    check('last good remains inspectable', inspected.returncode == 0)
    last_good_id = json.loads(inspected.stdout)['last_good']['save_id']
    # Change privacy metadata at open, after any pathname preflight. The
    # installed loader must validate the descriptor before reading its bytes.
    race_id, race = clone(15, 'race-worker')
    race_file = next((race/'pool').iterdir())
    original_open = os.open

    def racing_open(name, flags, *args, **kwargs):
        if name == race_file.name:
            race_file.chmod(0o644)
        return original_open(name, flags, *args, **kwargs)

    with patch.object(module.os, 'open', racing_open):
        check('privacy change at open refused on actual descriptor', refused(race, race_id))
    race_file.chmod(0o600)
    owner_file = base/'owner-check'; owner_file.write_bytes(b'private'); owner_file.chmod(0o600)
    real_fstat = os.fstat

    def foreign_owner(fd):
        values = list(real_fstat(fd)); values[4] = os.getuid() + 1
        return os.stat_result(values)

    with patch.object(module.os, 'fstat', foreign_owner):
        try:
            module.read_stored_at(None, str(owner_file), 100)
        except module.Refuse:
            check('descriptor owner refused before bytes', True)
        else:
            check('descriptor owner refused before bytes', False)
    # Worktree observations still perform fresh reads on each pass.
    capture = module.capture; observations = [0]

    def changing(*args, **kwargs):
        result = capture(*args, **kwargs)
        observations[0] += 1
        if observations[0] == 1:
            (wt/'new.bin').write_bytes(b'changed between observations')
        return result

    with patch.dict(os.environ, env), patch.object(module, 'capture', changing):
        check('changing worktree refused across real observations', module.cmd_create(str(root), 'mock-source', 'T') != 0)
    check('both observations performed', observations[0] == 2)
    after_refusal = json.loads(unio('save', 'inspect', '--worker', 'mock-source', '--json').stdout)
    check('last good survives changed-worktree refusal', after_refusal['last_good']['save_id'] == last_good_id
          and after_refusal['latest_attempt']['status'] == 'refused')
    check('provider never invoked', not calls.exists())

# Opt-in zlib checkpoints (UNIO_SAVE_COMPRESSION=zlib): schema 2 saves, mixed
# v1/v2 reads with the writer option off, exact accounting and strict refusal
# of damaged or lying compressed evidence. Offline disposable fixture only.
with tempfile.TemporaryDirectory(prefix='save-compression-') as directory:
    base = Path(directory)
    env = dict(os.environ, UNIO_BIN_DIR=str(base/'bin'), UNIO_CONF_DIR=str(base/'conf'),
               UNIO_COMPLETION_DIR=str(base/'completion'), UNIO_AUTO_VERIFY='0',
               UNIO_AUTO_SYNC='0', UNIO_SAVE_CAPTURE_TIMEOUT='300',
               GIT_AUTHOR_NAME='mock', GIT_COMMITTER_NAME='mock',
               GIT_AUTHOR_EMAIL='mock@example.invalid', GIT_COMMITTER_EMAIL='mock@example.invalid')
    env.pop('UNIO_SAVE_TEST_FAULT', None)
    env.pop('UNIO_SAVE_COMPRESSION', None)
    subprocess.run(['bash', str(SOURCE/'unio-install.sh')], env=env,
                   check=True, capture_output=True, timeout=120)
    engine = base/'bin/unio'
    calls = base/'provider-calls'
    (base/'conf/agents.conf').write_text("mock=bash -c 'echo invoked >> \\\"%s\\\"; exit 99'\\n" % calls)
    root = base/'project with spaces'; repo = root/'repo'; repo.mkdir(parents=True)

    def git(where, *args):
        return subprocess.check_output(['git', '-C', str(where), *args], env=env, stderr=subprocess.PIPE)

    def unio(*args, compression=None):
        run_env = dict(env)
        if compression is not None:
            run_env['UNIO_SAVE_COMPRESSION'] = compression
        return subprocess.run([str(engine), *args], cwd=repo, env=run_env,
                              capture_output=True, text=True, timeout=180)

    (repo/'file.txt').write_bytes(b'base\n')
    git(repo, 'init', '-q', '-b', 'main'); git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'base')
    check('compression fixture workers initialize', unio('init', 'mock-source', 'mock-dest', 'mock-third').returncode == 0)
    unio('stop')
    (root/'coord/tasks/T.md').write_text('# T\nOffline only\n')
    wt = root/'wt/mock-source'
    (wt/'committed.txt').write_bytes(b'carried commit\n')
    git(wt, 'add', 'committed.txt'); git(wt, 'commit', '-qm', 'carried')
    (wt/'file.txt').write_bytes(b'staged\0bytes\n'); git(wt, 'add', 'file.txt')
    (wt/'file.txt').write_bytes(b'working\0bytes\n')
    big_index = (b'lorem ipsum dolor sit amet, consectetur adipiscing elit. \n') * 1024
    (wt/'big.txt').write_bytes(big_index); git(wt, 'add', 'big.txt')
    big_work = bytes(reversed(big_index))
    (wt/'big.txt').write_bytes(big_work)
    noise = b''.join(hashlib.sha256(str(i).encode()).digest() for i in range(256))
    (wt/'noise.bin').write_bytes(noise)
    (wt/'small.txt').write_bytes(b'tiny\n')
    created = unio('save', 'create', 'mock-source', 'T', compression='zlib')
    match = re.search(r'^saved ([0-9a-f]{32}):', created.stdout, re.M)
    check('opt-in compressed save succeeds', created.returncode == 0 and match is not None)
    sid = match[1]; store = root/'coord/saves'
    doc = json.loads((store/sid/'manifest.json').read_text())
    entry = {e['path']: e for e in doc['entries']}
    big_index_digest = entry['big.txt']['index']['sha256']
    big_work_digest = entry['big.txt']['worktree']['sha256']
    noise_digest = entry['noise.bin']['worktree']['sha256']
    small_digest = entry['small.txt']['worktree']['sha256']
    check('schema 2 compresses only large worthwhile bodies under original digests',
          doc['schema_version'] == 2 and set(doc['zlib_bytes']) == {big_index_digest, big_work_digest}
          and 0 < doc['zlib_bytes'][big_work_digest] < len(big_work)
          and (store/sid/'pool'/big_work_digest).stat().st_size == doc['zlib_bytes'][big_work_digest]
          and hashlib.sha256(big_work).hexdigest() == big_work_digest)
    check('entry lengths stay on original bytes',
          entry['big.txt']['index']['bytes'] == len(big_index)
          and entry['big.txt']['worktree']['bytes'] == len(big_work)
          and zlib.decompress((store/sid/'pool'/big_index_digest).read_bytes()) == big_index)
    check('incompressible and small bodies stay raw',
          (store/sid/'pool'/noise_digest).read_bytes() == noise
          and (store/sid/'pool'/small_digest).read_bytes() == b'tiny\n')
    restored = unio('save', 'restore', sid, 'mock-dest')
    dest = root/'wt/mock-dest'
    check('compressed exact restore of distinct staged and worktree contents',
          restored.returncode == 0
          and (dest/'big.txt').read_bytes() == big_work
          and (dest/'file.txt').read_bytes() == b'working\0bytes\n'
          and (dest/'noise.bin').read_bytes() == noise
          and (dest/'small.txt').read_bytes() == b'tiny\n'
          and git(dest, 'ls-files', '--stage', '-z') == git(wt, 'ls-files', '--stage', '-z')
          and git(dest, 'rev-parse', 'HEAD') == git(wt, 'rev-parse', 'HEAD'))
    check('inspect reads v2 with the writer option off',
          json.loads(unio('save', 'inspect', sid, '--json').stdout)['valid'] is True)
    (wt/'new.txt').write_bytes(b'next state\n')
    created_off = unio('save', 'create', 'mock-source', 'T', compression='off')
    match_off = re.search(r'^saved ([0-9a-f]{32}):', created_off.stdout, re.M)
    check('explicit off keeps a raw schema 1 save', created_off.returncode == 0 and match_off is not None)
    sid1 = match_off[1]
    doc1 = json.loads((store/sid1/'manifest.json').read_text())
    check('schema 1 manifest stays key-strict', doc1['schema_version'] == 1 and 'zlib_bytes' not in doc1)
    before_ids = {p.name for p in store.iterdir() if re.fullmatch('[0-9a-f]{32}', p.name)}
    refused_setting = unio('save', 'create', 'mock-source', 'T', compression='bogus')
    after_ids = {p.name for p in store.iterdir() if re.fullmatch('[0-9a-f]{32}', p.name)}
    check('unknown compression setting refuses without touching saves',
          refused_setting.returncode == 1 and 'UNIO_SAVE_COMPRESSION' in refused_setting.stderr
          and before_ids == after_ids)
    usage = unio('save', 'usage', '--json')
    stats = json.loads(usage.stdout)
    expected_bytes = sum(p.stat().st_size for key in (sid, sid1) for p in (store/key).rglob('*') if p.is_file())
    check('usage reports exact actual bytes across mixed v1/v2 saves',
          usage.returncode == 0 and stats['status'] == 'observed'
          and stats['active_saves'] == 2 and stats['active_bytes'] == expected_bytes)
    helper_body = engine.read_text().split("<<'SAVES_PY'\n", 1)[1].split('\nSAVES_PY\n', 1)[0]
    module = types.ModuleType('installed_save_compression')
    exec(compile(helper_body.rsplit('sys.exit(main(sys.argv[1:]))', 1)[0], str(engine), 'exec'), module.__dict__)

    def refused(path, key, deep=True):
        try:
            module.load_save(str(path), key, deep)
        except module.Refuse:
            return True
        return False

    meta = module.load_save(str(store/sid), sid, False)
    actual_v2 = sum(p.stat().st_size for p in (store/sid).rglob('*') if p.is_file())
    check('metadata-only v2 accounting is actual bytes without body reads',
          'bodies' not in meta and meta['stored_bytes'] == actual_v2)
    deep = module.load_save(str(store/sid), sid, True)
    check('deep v2 load decodes exact original bodies',
          deep['bodies'][big_work_digest] == big_work and deep['bodies'][big_index_digest] == big_index
          and deep['stored_bytes'] == meta['stored_bytes'])
    check('retention deep-loads mixed v1/v2 saves',
          module.retention_plan(str(store), 'mock-source', module.Budget(60)) == [])
    restored1 = unio('save', 'restore', sid1, 'mock-third')
    dest1 = root/'wt/mock-third'
    check('mixed v1 restore stays exact with v2 present',
          restored1.returncode == 0 and (dest1/'big.txt').read_bytes() == big_work
          and (dest1/'new.txt').read_bytes() == b'next state\n')
    check('worker inspection covers both schemas',
          unio('save', 'inspect', '--worker', 'mock-source', '--json').returncode == 0)

    def clone(number, worker, source=sid):
        key = '%032x' % number; dest_dir = store/key; shutil.copytree(store/source, dest_dir)
        document = json.loads((dest_dir/'manifest.json').read_text())
        document.update(save_id=key, worker=worker, published_at='2026-11-01T00:00:%02d+00:00' % number)
        (dest_dir/'manifest.json').write_text(json.dumps(document)+'\n')
        return key, dest_dir, document

    key, cloned, document = clone(1, 'corrupt-worker')
    document['zlib_bytes'][big_work_digest] = True
    (cloned/'manifest.json').write_text(json.dumps(document)+'\n')
    check('boolean compressed length refused', refused(cloned, key))
    key, cloned, document = clone(2, 'corrupt-worker')
    document['zlib_bytes']['0'*64] = 100
    (cloned/'manifest.json').write_text(json.dumps(document)+'\n')
    check('unreferenced compressed digest refused', refused(cloned, key))
    key, cloned, document = clone(3, 'corrupt-worker')
    document['zlib_bytes'][noise_digest] = len(noise)
    (cloned/'manifest.json').write_text(json.dumps(document)+'\n')
    check('compressing an incompressible body is refused as not strictly smaller', refused(cloned, key))
    key, cloned, document = clone(4, 'corrupt-worker')
    document['zlib_bytes'] = {}
    (cloned/'manifest.json').write_text(json.dumps(document)+'\n')
    check('schema 2 without any compressed body refused', refused(cloned, key))
    key, cloned, document = clone(5, 'corrupt-worker', source=sid1)
    document['zlib_bytes'] = {big_work_digest: 100}
    (cloned/'manifest.json').write_text(json.dumps(document)+'\n')
    check('schema 1 manifest never carries a zlib map', refused(cloned, key))
    member = (store/sid/'pool'/big_work_digest).read_bytes()
    key, cloned, document = clone(6, 'corrupt-worker')
    (cloned/'pool'/big_work_digest).write_bytes(member + member)
    document['zlib_bytes'][big_work_digest] = 2*len(member)
    (cloned/'manifest.json').write_text(json.dumps(document)+'\n')
    check('trailing concatenated compressed member refused', refused(cloned, key))
    key, cloned, document = clone(7, 'corrupt-worker')
    (cloned/'pool'/big_work_digest).write_bytes(member[:-64])
    document['zlib_bytes'][big_work_digest] = len(member) - 64
    (cloned/'manifest.json').write_text(json.dumps(document)+'\n')
    check('truncated compressed member refused', refused(cloned, key))
    key, cloned, document = clone(8, 'corrupt-worker')
    damaged = member[:32] + bytes(b ^ 0xff for b in member[32:96]) + member[96:]
    (cloned/'pool'/big_work_digest).write_bytes(damaged)
    check('damaged compressed member refused deep', refused(cloned, key))
    check('metadata-only never reads damaged bodies', not refused(cloned, key, False))
    check('provider never invoked in compression fixture', not calls.exists())

# UTF-8 manifest cap regression for #42: accented and CJK paths make the
# serialized manifest larger in bytes than in Python characters, so a
# len()-based candidate gate can accept a schema 2 manifest whose real bytes
# refuse. The cap is lowered only inside this disposable offline fixture,
# just above the fixture's own valid raw v1 manifest.
with tempfile.TemporaryDirectory(prefix='save-utf8-cap-') as directory:
    base = Path(directory)
    env = dict(os.environ, UNIO_BIN_DIR=str(base/'bin'), UNIO_CONF_DIR=str(base/'conf'),
               UNIO_COMPLETION_DIR=str(base/'completion'), UNIO_AUTO_VERIFY='0',
               UNIO_AUTO_SYNC='0', UNIO_SAVE_CAPTURE_TIMEOUT='300',
               GIT_AUTHOR_NAME='mock', GIT_COMMITTER_NAME='mock',
               GIT_AUTHOR_EMAIL='mock@example.invalid', GIT_COMMITTER_EMAIL='mock@example.invalid')
    env.pop('UNIO_SAVE_TEST_FAULT', None)
    env.pop('UNIO_SAVE_COMPRESSION', None)
    subprocess.run(['bash', str(SOURCE/'unio-install.sh')], env=env,
                   check=True, capture_output=True, timeout=120)
    engine = base/'bin/unio'
    calls = base/'provider-calls'
    (base/'conf/agents.conf').write_text("mock=bash -c 'echo invoked >> \\\"%s\\\"; exit 99'\\n" % calls)
    root = base/'project with spaces'; repo = root/'repo'; repo.mkdir(parents=True)

    def git(where, *args):
        return subprocess.check_output(['git', '-C', str(where), *args], env=env, stderr=subprocess.PIPE)

    def unio(*args, compression=None):
        run_env = dict(env)
        if compression is not None:
            run_env['UNIO_SAVE_COMPRESSION'] = compression
        return subprocess.run([str(engine), *args], cwd=repo, env=run_env,
                              capture_output=True, text=True, timeout=180)

    (repo/'file.txt').write_bytes(b'base\n')
    git(repo, 'init', '-q', '-b', 'main'); git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'base')
    check('utf-8 cap fixture workers initialize', unio('init', 'mock-source', 'mock-dest').returncode == 0)
    unio('stop')
    (root/'coord/tasks/T.md').write_text('# T\nOffline only\n')
    wt = root/'wt/mock-source'
    names = ['café-通行证-éàü-批次-%02d.txt' % i for i in range(48)]
    for i, name in enumerate(names):
        (wt/name).write_bytes(('fichier %d\n' % i).encode())
    big = (b'lorem ipsum dolor sit amet, consectetur adipiscing elit. \n') * 128
    (wt/'big-lorem.txt').write_bytes(big)
    created_raw = unio('save', 'create', 'mock-source', 'T', compression='off')
    match = re.search(r'^saved ([0-9a-f]{32}):', created_raw.stdout, re.M)
    check('raw fixture save succeeds', created_raw.returncode == 0 and match is not None)
    sid = match[1]; store = root/'coord/saves'
    raw = (store/sid/'manifest.json').read_bytes()
    doc = json.loads(raw.decode('utf-8'))
    dumped = json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False)
    check('fixture manifest round-trips through the publish serialization',
          dumped.encode('utf-8') + b'\n' == raw)
    entry = {e['path']: e for e in doc['entries']}
    big_digest = entry['big-lorem.txt']['worktree']['sha256']
    member = zlib.compress(big, 1)
    candidate = dict(doc, schema_version=2, zlib_bytes={big_digest: len(member)})
    added = len(json.dumps(candidate, indent=1, sort_keys=True, ensure_ascii=False)) - len(dumped)
    check('accented and CJK paths grow manifest bytes past characters and candidate growth',
          len(raw) - len(dumped) > added + 1 and len(member) + 96 < len(big))
    cap_line = 'MAX_TASK, MAX_MANIFEST = 4 * MIB, 32 * MIB, MIB, MIB'
    engine_text = engine.read_text()
    check('installed engine carries exactly one manifest cap to lower', engine_text.count(cap_line) == 1)
    engine.write_text(engine_text.replace(
        cap_line, 'MAX_TASK, MAX_MANIFEST = 4 * MIB, 32 * MIB, MIB, %d' % len(raw)))
    created = unio('save', 'create', 'mock-source', 'T', compression='zlib')
    match2 = re.search(r'^saved ([0-9a-f]{32}):', created.stdout, re.M)
    check('opt-in capture falls back to raw schema 1 when the candidate exceeds the cap in UTF-8 bytes',
          created.returncode == 0 and match2 is not None and 'exceed' not in created.stderr)
    sid2 = match2[1]
    doc2 = json.loads((store/sid2/'manifest.json').read_bytes().decode('utf-8'))
    check('cap fallback keeps schema 1, original pooled bytes and manifest size',
          doc2['schema_version'] == 1 and 'zlib_bytes' not in doc2
          and (store/sid2/'pool'/big_digest).read_bytes() == big
          and len((store/sid2/'manifest.json').read_bytes()) == len(raw))
    restored = unio('save', 'restore', sid2, 'mock-dest')
    dest = root/'wt/mock-dest'
    check('cap fallback save restores exact original bytes',
          restored.returncode == 0 and (dest/'big-lorem.txt').read_bytes() == big
          and (dest/names[0]).read_bytes() == b'fichier 0\n')
    check('provider never invoked in utf-8 cap fixture', not calls.exists())
print('%d save-performance checks passed' % passed)

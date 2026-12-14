#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Managed session CLI test suite: status, output reconnect, and steering."""
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import time

SOURCE = Path(__file__).resolve().parents[1]

FAKE_APP_SERVER = r'''#!/usr/bin/env python3
import json, os, select, signal, sys, time
from pathlib import Path
assert sys.argv[1:] == ['app-server', '--listen', 'stdio://']
receipt = Path(os.environ['FAKE_RECEIPT'])
with receipt.open('a') as f: f.write(json.dumps({'launch': os.getpid()})+'\n')
effort = 'low'
started = False
def emit(v): print(json.dumps(v), flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    with receipt.open('a') as f: f.write(json.dumps(msg)+'\n')
    method = msg.get('method')
    if method == 'initialized': continue
    if method == 'initialize': result = {}
    elif method == 'account/read': result = {'account':{'type':os.environ.get('FAKE_AUTH','chatgpt')}}
    elif method == 'model/list': result = {'data':[{'id':os.environ.get('FAKE_MODEL','test-sol'),'model':os.environ.get('FAKE_MODEL','test-sol'),'supportedReasoningEfforts':[{'reasoningEffort':v} for v in ['low','high','xhigh','ultra']]}]}
    elif method == 'thread/start': result = {'thread':{'id':'private-thread','reasoningEffort':effort}}
    elif method == 'turn/start':
        assert not started
        started = True
        assert msg['params']['effort'] == 'low'
        assert 'NATIVE-TASK-SENTINEL' in msg['params']['input'][0]['text']
        Path('task-output.txt').write_text('useful edit\n')
        result = {'turn':{'id':'one-turn'}}
        emit({'id':msg['id'],'result':result})
        emit({'method':'item/agentMessage/delta','params':{'threadId':'private-thread','delta':'worker streamed useful output\n'}})
        mode = os.environ.get('FAKE_MODE','hold')
        if mode == 'exit': sys.exit(7)
        if mode == 'failed':
            emit({'method':'turn/completed','params':{'threadId':'private-thread','turn':{'id':'one-turn','status':'failed'}}})
        if mode == 'success':
            emit({'method':'turn/completed','params':{'threadId':'private-thread','turn':{'id':'one-turn','status':'completed'}}})
        continue
    elif method == 'thread/settings/update':
        effort = msg['params']['effort']
        emit({'method':'thread/settings/updated','params':{'threadId':'private-thread','threadSettings':{'effort':effort}}})
        result = {}
    elif method == 'thread/read': result = {'thread':{'reasoningEffort':effort}}
    elif method == 'turn/steer':
        assert set(msg['params']) == {'threadId', 'expectedTurnId', 'input'}
        assert msg['params']['threadId'] == 'private-thread'
        assert msg['params']['expectedTurnId'] == 'one-turn'
        steer_input = msg['params']['input'][0]['text']
        if os.environ.get('FAKE_REJECT_STEER'):
            emit({'id':msg['id'],'error':{'code':-32601,'message':'provider rejected steering'}})
            continue
        if os.environ.get('FAKE_TIMEOUT_STEER'): continue
        result = {'turnId':'wrong-turn' if os.environ.get('FAKE_WRONG_TURN') else 'one-turn'}
        emit({'id':msg['id'],'result':result})
        reply = os.environ.get('FAKE_STEER_REPLY')
        if reply is None:
            reply = f'steered: {steer_input}\n'
        stream = os.environ.get('FAKE_STEER_REPLY_STREAM')
        if stream:
            # A streamed check-in reply: the correlated marker arrives first,
            # real status only in a later delta; marker-only never completes.
            marker_prefix = 'beginning with the token '
            marker = (steer_input.split(marker_prefix, 1)[1].split(' ', 1)[0]
                      if marker_prefix in steer_input else 'ci-unmarked')
            emit({'method':'item/agentMessage/delta','params':{'threadId':'private-thread','delta':marker}})
            time.sleep(float(os.environ.get('FAKE_STEER_STREAM_DELAY', '0.5')))
            if stream == 'marker_status':
                emit({'method':'item/agentMessage/delta','params':{'threadId':'private-thread','delta':' still on the assigned turn after the marker\n'}})
            continue
        for _ in range(int(os.environ.get('FAKE_STEER_BUSY_ROWS', '0'))):
            # A busy turn: command output floods between ack and the reply.
            emit({'method':'item/commandExecution/outputDelta','params':{'threadId':'private-thread','delta':'x' * 64 + '\n'}})
        emit({'method':'item/agentMessage/delta','params':{'threadId':'private-thread','delta':reply}})
        continue
    else: raise AssertionError(method)
    emit({'id':msg['id'],'result':result})
'''

FAKE_VIBE_APP_SERVER = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
assert sys.argv[1:] == [], f'unexpected args: {sys.argv[1:]}'
receipt = Path(os.environ['FAKE_VIBE_RECEIPT'])
with receipt.open('a') as f: f.write(json.dumps({'launch': os.getpid()})+'\n')
started = False
initialized = False
def emit(v): print(json.dumps(v), flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    with receipt.open('a') as f: f.write(json.dumps(msg)+'\n')
    assert msg.get('jsonrpc') == '2.0', msg
    if 'method' not in msg:
        # Response to a server-initiated request (e.g. callback/call).
        continue
    method = msg['method']
    if method == 'initialized':
        assert msg.get('params') == {}
        initialized = True
        continue
    req_id = msg['id']
    assert isinstance(req_id, str) and req_id
    if method == 'initialize':
        p = msg['params']
        assert p['clientInfo']['entrypoint'] == 'programmatic'
        assert p.get('capabilities') == {}
        result = {'serverInfo': {'name': 'vibe-app-server', 'version': '3.1.5'}, 'processId': os.getpid(), 'platformCredentials': False}
    elif method == 'session/start':
        assert initialized
        p = msg['params']
        assert 'firstTurn' not in p
        assert p.get('sessionOnly') is True
        assert p.get('model') == os.environ.get('FAKE_VIBE_MODEL', 'mistral-large-4-0')
        assert p.get('reasoningEffort') == os.environ.get('FAKE_VIBE_EFFORT', 'high')
        ac = p.get('agentConfig', {})
        assert ac.get('cwd') == str(Path.cwd())
        assert 'autoApprove' not in ac and 'approvalPolicy' not in ac and 'trustWorkspace' not in ac
        result = {
            'lastEventId': 0,
            'state': {
                'format': 'vibe.public-session-state/v1',
                'eventId': 0,
                'session': {
                    'id': 'private-vibe-session',
                    'cwd': str(Path.cwd()),
                    'model': None if os.environ.get('FAKE_VIBE_UNPINNED_START') else p['model'],
                    'reasoningEffort': None if os.environ.get('FAKE_VIBE_UNPINNED_START') else p['reasoningEffort'],
                    'status': {'type': 'idle'},
                    'createdAt': 1,
                    'updatedAt': 1,
                },
            },
        }
    elif method == 'providerAuth/read':
        assert msg['params'] == {'sessionId': 'private-vibe-session'}
        auth_mode = os.environ.get('FAKE_VIBE_AUTH', 'cli_oidc')
        if auth_mode == 'unsupported':
            emit({'jsonrpc': '2.0', 'id': req_id, 'error': {'code': 'method_not_found', 'message': 'unsupported'}})
            continue
        auth = {
            'modelDisplayName': 'Mistral Large 4',
            'providerName': 'mistral',
            'apiBase': 'https://api.mistral.ai/v1',
            'authKind': 'api_key',
            'apiKeyEnvVar': 'MISTRAL_API_KEY',
            'envFilePath': '/private/.vibe/.env',
            'sources': [{'kind': 'cli_oidc', 'state': 'in_use'}],
        }
        if auth_mode == 'api_key':
            auth['sources'] = [{'kind': 'process_env', 'state': 'in_use'}]
        elif auth_mode == 'unavailable':
            auth['sources'] = [{'kind': 'cli_oidc', 'state': 'unavailable'}]
        elif auth_mode == 'absent':
            auth['sources'] = []
        elif auth_mode == 'third_party':
            auth['apiBase'] = 'https://proxy.example.invalid/v1'
        result = {'auth': auth}
    elif method == 'turn/start':
        assert not started
        started = True
        p = msg['params']
        assert set(p) == {'sessionId', 'message'}
        assert p['sessionId'] == 'private-vibe-session'
        assert 'NATIVE-TASK-SENTINEL' in p['message'][0]['text']
        Path('task-output.txt').write_text('vibe useful edit\n')
        emit({'jsonrpc': '2.0', 'id': req_id, 'result': {
            'lastEventId': 1,
            'turn': {'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'in_progress', 'startedAt': 1},
        }})
        if os.environ.get('FAKE_VIBE_CALLBACK'):
            emit({'jsonrpc': '2.0', 'id': 1, 'method': 'callback/call', 'params': {
                'callback': {'id': 'cb-1', 'callbackId': 'cb-1', 'sessionId': 'private-vibe-session',
                             'type': 'callback', 'title': 'Approve tool',
                             'detail': {'kind': 'approval'}, 'state': {'status': 'open'}}
            }})
        emit({'jsonrpc': '2.0', 'method': 'history/entryAdded', 'params': {
            'eventId': 2, 'sessionId': 'private-vibe-session', 'emittedAt': 2, 'turnId': 'vibe-turn-1',
            'entry': {'id': 'msg-1', 'sessionId': 'private-vibe-session', 'type': 'message', 'role': 'assistant',
                      'generationStatus': 'in_progress', 'content': [{'type': 'text', 'text': 'vibe '}]}
        }})
        emit({'jsonrpc': '2.0', 'method': 'history/entryUpdated', 'params': {
            'eventId': 3, 'sessionId': 'private-vibe-session', 'emittedAt': 3, 'turnId': 'vibe-turn-1',
            'entryId': 'msg-1', 'patch': [{'op': 'append', 'path': '/content/0/text', 'value': 'streamed output\n'}]
        }})
        mode = os.environ.get('FAKE_VIBE_MODE', 'hold')
        if mode == 'exit': sys.exit(7)
        if mode == 'silent_zero': sys.exit(0)
        if mode == 'failed':
            emit({'jsonrpc': '2.0', 'method': 'turn/completed', 'params': {
                'eventId': 4, 'sessionId': 'private-vibe-session', 'emittedAt': 4,
                'turn': {'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'failed',
                         'error': {'code': 'backend_error', 'message': 'private backend error'}}
            }})
        elif mode == 'limit':
            emit({'jsonrpc': '2.0', 'method': 'turn/completed', 'params': {
                'eventId': 4, 'sessionId': 'private-vibe-session', 'emittedAt': 4,
                'turn': {'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'completed',
                         'stopReason': 'limit'}
            }})
        elif mode == 'success':
            emit({'jsonrpc': '2.0', 'method': 'turn/completed', 'params': {
                'eventId': 4, 'sessionId': 'private-vibe-session', 'emittedAt': 4,
                'turn': {'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'completed'}
            }})
        continue
    elif method == 'turn/steer':
        p = msg['params']
        assert set(p) == {'sessionId', 'expectedTurnId', 'message'}
        assert p['sessionId'] == 'private-vibe-session'
        assert p['expectedTurnId'] == 'vibe-turn-1'
        assert len(p['message']) == 1 and p['message'][0]['type'] == 'text'
        steer_mode = os.environ.get('FAKE_VIBE_STEER_MODE', 'accept')
        if steer_mode == 'stale_turn':
            emit({'jsonrpc': '2.0', 'id': req_id, 'error': {'code': 'stale_turn', 'message': 'turn mismatch'}})
            continue
        if steer_mode == 'method_not_found':
            emit({'jsonrpc': '2.0', 'id': req_id, 'error': {'code': 'method_not_found', 'message': 'unsupported'}})
            continue
        if steer_mode == 'wrong_id':
            emit({'jsonrpc': '2.0', 'id': 'uncorrelated-id', 'result': {'accepted': True, 'lastEventId': 9}})
            continue
        if steer_mode == 'bad_ack':
            emit({'jsonrpc': '2.0', 'id': req_id, 'result': {'accepted': False, 'lastEventId': 9}})
            continue
        if steer_mode == 'accept_reply':
            # Accept, then a real assistant reply entry: acknowledgement and reply are distinct.
            # The built-in check-in question asks for its per-request token, and a
            # compliant reply begins with that marker, which is what correlates it.
            reply_text = 'vibe check-in reply: still on the assigned turn\n'
            marker_prefix = 'beginning with the token '
            if marker_prefix in p['message'][0]['text']:
                reply_text = p['message'][0]['text'].split(marker_prefix, 1)[1].split(' ', 1)[0] + ' ' + reply_text
            emit({'jsonrpc': '2.0', 'id': req_id, 'result': {'accepted': True, 'lastEventId': 9}})
            emit({'jsonrpc': '2.0', 'method': 'history/entryAdded', 'params': {
                'eventId': 10, 'sessionId': 'private-vibe-session', 'emittedAt': 10, 'turnId': 'vibe-turn-1',
                'entry': {'id': 'ci-reply-1', 'sessionId': 'private-vibe-session', 'type': 'message', 'role': 'assistant',
                          'generationStatus': 'in_progress',
                          'content': [{'type': 'text', 'text': reply_text}]}
            }})
            emit({'jsonrpc': '2.0', 'method': 'history/entryUpdated', 'params': {
                'eventId': 11, 'sessionId': 'private-vibe-session', 'emittedAt': 11, 'turnId': 'vibe-turn-1',
                'entryId': 'ci-reply-1',
                'patch': [{'op': 'replace', 'path': '/generationStatus', 'value': 'completed'}]
            }})
            continue
        emit({'jsonrpc': '2.0', 'id': req_id, 'result': {'accepted': True, 'lastEventId': 9}})
        # Echo user steer entry only: acceptance is distinct from an assistant reply.
        emit({'jsonrpc': '2.0', 'method': 'history/entryAdded', 'params': {
            'eventId': 10, 'sessionId': 'private-vibe-session', 'emittedAt': 10, 'turnId': 'vibe-turn-1',
            'entry': {'id': 'usr-' + req_id, 'sessionId': 'private-vibe-session', 'type': 'message', 'role': 'user',
                      'source': 'turn_steer', 'generationStatus': 'completed',
                      'content': [{'type': 'text', 'text': p['message'][0]['text']}]}
        }})
        continue
    else:
        raise AssertionError(method)
    emit({'jsonrpc': '2.0', 'id': req_id, 'result': result})
'''


class SessionHarness:
    def __init__(self, directory):
        self.worker = 'mock'
        self.base = Path(directory)
        self.root = self.base / 'project'
        self.repo = self.root / 'repo'
        self.repo.mkdir(parents=True)
        self.receipt = self.base / 'rpc.jsonl'
        self.vibe_receipt = self.base / 'vibe-rpc.jsonl'
        fake = self.base / 'fake-bin'
        fake.mkdir()
        (fake / 'codex').write_text(FAKE_APP_SERVER)
        (fake / 'codex').chmod(0o755)
        (fake / 'vibe-app-server').write_text(FAKE_VIBE_APP_SERVER)
        (fake / 'vibe-app-server').chmod(0o755)
        self.env = dict(os.environ, UNIO_BIN_DIR=str(self.base/'bin'), UNIO_CONF_DIR=str(self.base/'conf'),
            UNIO_COMPLETION_DIR=str(self.base/'completion'), UNIO_AUTO_VERIFY='0', UNIO_AUTO_OFF='0',
            UNIO_AUTO_SYNC='0', UNIO_TIMEOUT='180', FAKE_RECEIPT=str(self.receipt),
            FAKE_VIBE_RECEIPT=str(self.vibe_receipt),
            GIT_AUTHOR_NAME='mock', GIT_COMMITTER_NAME='mock', GIT_AUTHOR_EMAIL='mock@example.invalid',
            GIT_COMMITTER_EMAIL='mock@example.invalid', PATH=str(fake)+os.pathsep+os.environ['PATH'])
        for key in list(self.env):
            if key.startswith('UNIO_CODEX_'):
                self.env.pop(key)
        for key in ('OPENAI_API_KEY', 'CODEX_API_KEY', 'MISTRAL_API_KEY'):
            self.env.pop(key, None)
        subprocess.run(['bash', str(SOURCE/'unio-install.sh')], env=self.env, check=True, capture_output=True)
        self.unio = str(self.base / 'bin/unio')
        (self.base/'conf/agents.conf').write_text(
            'mock=python3 -I -S -B "$UNIO_CONF_DIR/lib/codex-worker.py" run --model test-sol --effort low\n'
            'vibemgd=python3 -I -S -B "$UNIO_CONF_DIR/lib/codex-worker.py" run --backend vibe --model mistral-large-4-0 --effort high\n'
            'vibestock=true\nlegacy=true\ncodex=true\nvibe=true\n')
        for args in [('init','-q','-b','main'), ('config','user.name','mock'), ('config','user.email','mock@example.invalid')]:
            subprocess.run(['git', *args], cwd=self.repo, env=self.env, check=True, capture_output=True)
        (self.repo / 'seed').write_text('seed')
        for args in [('add', 'seed'), ('commit', '-qm', 'seed')]:
            subprocess.run(['git', *args], cwd=self.repo, env=self.env, check=True, capture_output=True)
        self.call('init', self.worker, 'legacy', 'vibemgd', 'vibestock')
        self.call('account', self.worker, 'codex')
        self.call('account', 'legacy', 'codex')
        self.call('account', 'vibemgd', 'vibe')
        self.call('account', 'vibestock', 'vibe')
        self.call('tier', 'medium')
        self.call('lead', 'codex')
        self.manifest = self.root / ('coord/.locks/codex-worker-' + self.worker + '.json')
        self.process = None
        self.task = 0

    def call(self, *args, code=0):
        result = subprocess.run([self.unio, *args], cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=35)
        assert result.returncode == code, (args, result.returncode, result.stdout[-2500:], result.stderr[-2500:])
        return result

    def start_worker(self, worker, mode='hold', extra=None, timeout='180', mode_env='FAKE_MODE', grant=False):
        self.task += 1
        name = 'TASK-' + str(self.task)
        (self.root / 'coord/tasks' / (name + '.md')).write_text(
            '# Task\nNATIVE-TASK-SENTINEL\n## Allowed scope\n- task-output.txt\n## Validate\n$ test -f task-output.txt\n')
        if grant:
            self.call('lead-budget', 'grant', worker, worker, name, 'run')
        run_env = dict(self.env, UNIO_TIMEOUT=timeout, **(extra or {}))
        run_env[mode_env] = mode
        self.process = subprocess.Popen([self.unio, 'run', worker, name], cwd=self.repo,
            env=run_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        manifest = self.root / ('coord/.locks/codex-worker-' + worker + '.json')
        if mode == 'hold':
            deadline = time.monotonic() + 12
            while not manifest.exists() and time.monotonic() < deadline and self.process.poll() is None:
                time.sleep(.05)
            assert manifest.exists(), self.process.communicate(timeout=5)
            deadline = time.monotonic() + 5
            ready = False
            while time.monotonic() < deadline:
                try:
                    res = json.loads(self.call('session', 'status', worker, '--json').stdout)
                    if res.get('state') == 'active':
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(.05)
            assert ready, 'session status did not become active'
        return name

    def start(self, mode='hold', extra=None, timeout='180'):
        return self.start_worker(self.worker, mode=mode, extra=extra, timeout=timeout, mode_env='FAKE_MODE', grant=True)

    def finish(self, code=None, worker=None):
        out, err = self.process.communicate(timeout=25)
        if code is not None:
            assert self.process.returncode == code, (self.process.returncode, out[-3000:], err[-3000:])
        manifest = self.root / ('coord/.locks/codex-worker-' + (worker or self.worker) + '.json')
        assert not manifest.exists(), 'owned manifest left behind'
        return out, err

    def terminate(self, worker=None):
        self.process.send_signal(signal.SIGTERM)
        self.finish(143, worker=worker)

    def messages(self):
        if not self.receipt.exists():
            return []
        return [json.loads(line) for line in self.receipt.read_text().splitlines()]

    def vibe_messages(self):
        if not self.vibe_receipt.exists():
            return []
        return [json.loads(line) for line in self.vibe_receipt.read_text().splitlines()]


def regressions():
    """Private fake transports and owned process fixtures; never call an AI."""
    import io
    import runpy
    import unittest
    from types import SimpleNamespace
    from unittest.mock import patch
    helper = Path(os.environ.get('MANAGED_HELPER_UNDER_TEST', SOURCE / 'tools/codex-worker.py'))
    m = runpy.run_path(str(helper))
    Server, Refusal = m['Server'], m['Refusal']
    g = Server.run.__globals__

    class Boundaries(unittest.TestCase):
        def setUp(self):
            for number in (signal.SIGTERM, signal.SIGINT):
                self.addCleanup(signal.signal, number, signal.getsignal(number))
            self.tmp = tempfile.TemporaryDirectory(prefix='session-boundary-')
            self.addCleanup(self.tmp.cleanup)
            self.root = Path(self.tmp.name)

        def server(self):
            s = Server(SimpleNamespace(effort='low', model='test-sol', binary='never-invoke'))
            s.doc = {'worker': 'mock', 'task': 'TASK-1', 'nonce': 'nonce'}
            s.session_id, s.turn, s.thread = 'sess-test', 'one-turn', 'thread'
            s.manifest_inode, s.manifest = (1, 2), self.root / 'manifest'
            s.output_fd = os.open(self.root / 'output', os.O_CREAT | os.O_WRONLY, 0o600)
            self.addCleanup(os.close, s.output_fd)
            return s

        def read(self, raw):
            p = self.root / 'transcript'
            p.write_bytes(raw)
            p.chmod(0o600)
            return m['read_session_output'](p)

        def rec(self, cursor):
            return json.dumps({'cursor': cursor, 'kind': 'lifecycle', 'data': {}}).encode() + b'\n'

        def test_corrupt_middle_is_not_skipped(self):
            records, _, _, truncated, gap = self.read(self.rec(1) + b'broken\n' + self.rec(3))
            self.assertTrue(gap and truncated)
            self.assertEqual([r['cursor'] for r in records], [1])

        def test_array_torn_tail_and_cursor_reversal(self):
            for tail in (b'[]\n', b'{"cursor":2', self.rec(1), self.rec(3)):
                with self.subTest(tail=tail):
                    records, _, _, truncated, gap = self.read(self.rec(1) + tail)
                    self.assertTrue(gap and truncated)
                    self.assertEqual(len(records), 1)

        def test_byte_bounds_and_unsupported_records(self):
            for tail in (b'x' * 65537 + b'\n', b'{"cursor":2,"kind":"unknown","data":{}}\n'):
                records, _, _, truncated, gap = self.read(self.rec(1) + tail)
                self.assertTrue(gap and truncated)
                self.assertEqual(len(records), 1)

        def test_page_and_total_archive_bytes_are_bounded(self):
            raw = b''.join((json.dumps({'cursor': n, 'kind': 'agent_message',
                'data': {'delta': 'x' * 50000}}) + '\n').encode() for n in range(1, 41))
            records, _, last, truncated, gap = self.read(raw)
            self.assertLess(sum(len(json.dumps(r)) for r in records), 1024 * 1024)
            self.assertEqual(last, 40)
            self.assertTrue(truncated)
            self.assertFalse(gap)
            # Once the page is full, a later small record must not skip an omitted one.
            records, _, _, truncated, gap = self.read(raw + self.rec(41))
            self.assertEqual([r['cursor'] for r in records], list(range(1, len(records) + 1)))
            p = self.root / 'transcript'
            with p.open('ab') as f: f.truncate(16 * 1024 * 1024 + 1)
            _, _, _, truncated, gap = m['read_session_output'](p)
            self.assertTrue(truncated and gap)

        def test_input_descriptor_refuses_replaced_symlink_and_fifo(self):
            self.archive('active')
            path = self.root / 'input'
            target = self.root / 'target'
            target.write_text('private'); target.chmod(0o600)
            original = os.open
            for kind in ('symlink', 'fifo'):
                path.write_text('hello'); path.chmod(0o600)
                def replace(name, flags, *args):
                    if Path(name) == path:
                        self.assertTrue(flags & os.O_NOFOLLOW)
                        self.assertTrue(flags & os.O_NONBLOCK)
                        path.unlink()
                        if kind == 'symlink': path.symlink_to(target)
                        else: os.mkfifo(path, 0o600)
                    return original(name, flags, *args)
                with patch.object(g['os'], 'open', side_effect=replace):
                    with self.assertRaises((Refusal, OSError)):
                        m['session_client'](self.args('send'))
                path.unlink()

        def test_recorder_cap_keeps_success(self):
            s = self.server()
            s.done = 0
            s.record_output('agent_message', {'delta': 'x' * 70000})
            self.assertLess(os.fstat(s.output_fd).st_size, 65536)
            self.assertEqual(s.done, 0)
            self.assertTrue(s.archive_limited)

        def test_all_group_signals_precede_reap(self):
            s = Server(SimpleNamespace(effort='low'))
            events = []
            s.child = SimpleNamespace(pid=123, wait=lambda **kw: events.append('reap'))
            with patch.object(g['signal'], 'signal'), patch.object(g['os'], 'killpg', side_effect=lambda *a: events.append(a[1])):
                s.close()
            self.assertEqual(events, [signal.SIGTERM, signal.SIGKILL, 'reap'])

        def test_leader_exits_first_cleanup_spares_detached_worker(self):
            s = Server(SimpleNamespace(effort='low'))
            code = "import subprocess; p=subprocess.Popen(['sleep','30'],stdout=subprocess.DEVNULL); print(p.pid,flush=True)"
            child = subprocess.Popen(['python3', '-c', code], stdout=subprocess.PIPE, start_new_session=True)
            descendant = int(child.stdout.readline())
            detached = subprocess.Popen(['sleep', '30'], start_new_session=True)
            s.child = child
            try:
                with self.assertRaises(Refusal): s.message(time.monotonic() + 3)
                s.close()
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    path = Path('/proc', str(descendant), 'stat')
                    if not path.exists() or path.read_text().rsplit(')', 1)[1].split()[0] == 'Z': break
                    time.sleep(.02)
                else: self.fail('owned descendant survived cleanup')
                self.assertIsNone(detached.poll(), 'detached native worker was signalled')
            finally:
                if child.returncode is None: s.close()
                child.stdout.close()
                detached.terminate(); detached.wait()

        def test_eof_does_not_reap(self):
            s = Server(SimpleNamespace(effort='low'))
            child = subprocess.Popen(['python3', '-c', 'raise SystemExit(7)'], stdout=subprocess.PIPE, start_new_session=True)
            s.child = child
            try:
                with self.assertRaises(Refusal):
                    s.message(time.monotonic() + 3)
                self.assertIsNone(child.returncode, 'EOF reaped the leader')
                self.assertEqual(s.done, 7)
            finally:
                s.close()
                child.stdout.close()

        def steer(self, s, text='hello', request_id='req'):
            class Conn:
                def __enter__(self): return self
                def __exit__(self, *args): pass
                def settimeout(self, value): pass
                def recv(self, size):
                    return (json.dumps({'nonce': 'nonce', 'steer': {'request_id': request_id, 'text': text}}) + '\n').encode()
                def sendall(self, data): self.result = json.loads(data)
            c = Conn()
            s.listener = SimpleNamespace(accept=lambda: (c, None))
            with patch.dict(g, read_private=lambda path: (s.doc, s.manifest_inode), identity=lambda doc: None), patch('sys.stderr', io.StringIO()):
                s.control()
            return c.result

        def test_ack_then_archive_error_stays_accepted(self):
            s = self.server()
            calls = []
            s.rpc = lambda *args: calls.append(args) or {'turnId': s.turn}
            original = s.record_output
            def record(kind, data):
                if calls: raise OSError('disk unavailable after acknowledgement')
                original(kind, data)
            s.record_output = record
            self.assertEqual(self.steer(s)['state'], 'accepted')
            self.assertEqual(self.steer(s)['state'], 'accepted')
            self.assertEqual(len(calls), 1)
            self.assertEqual(self.steer(s, text='changed')['state'], 'rejected')

        def test_timeout_and_wrong_turn_are_uncertain_without_replay(self):
            for mode in ('timeout', 'wrong-turn'):
                s = self.server()
                calls = []
                def rpc(*args):
                    calls.append(args)
                    if mode == 'timeout': raise Refusal('provider RPC timeout')
                    return {'turnId': 'wrong-turn'}
                s.rpc = rpc
                self.assertEqual(self.steer(s)['state'], 'uncertain')
                self.assertEqual(self.steer(s)['state'], 'uncertain')
                self.assertEqual(self.steer(s, text='changed')['state'], 'rejected')
                self.assertEqual(len(calls), 1)

        def archive(self, state='completed'):
            d = self.root / 'coord/sessions'
            d.mkdir(parents=True)
            latest = {'session_id': 'sess-test', 'worker': 'mock', 'task': 'TASK-1',
                      'active': state == 'active', 'exit_code': 0 if state == 'completed' else None}
            meta = dict({k: latest[k] for k in ('session_id', 'worker', 'task')},
                        route='codex-app-server', model='test-sol', requested='low', configured=None, effective='Unknown',
                        state=state, exit_code=0 if state == 'completed' else None, output_cursor=0)
            for name, doc in [('latest-mock.json', latest), ('sess-test.json', meta)]:
                p = d / name
                p.write_text(json.dumps(doc)); p.chmod(0o600)
            return d, meta

        def args(self, action):
            return SimpleNamespace(project=str(self.root), worker='mock', session_action=action,
                                   after=0, limit=100, request_id='req', file=str(self.root / 'input'))

        def test_missing_archived_suffix_keeps_validated_prefix(self):
            d, meta = self.archive()
            meta['output_cursor'] = 3
            (d / 'sess-test.json').write_text(json.dumps(meta))
            output = d / 'sess-test.output.jsonl'
            for raw, expected in ((self.rec(1), [1]), (b'', []), (None, [])):
                with self.subTest(raw=raw):
                    if raw is None:
                        output.unlink()
                    else:
                        output.write_bytes(raw); output.chmod(0o600)
                    result = m['session_client'](self.args('output'))
                    self.assertTrue(result['gap'] and result['truncated'])
                    self.assertEqual([r['cursor'] for r in result['records']], expected)
                    self.assertEqual(result['output_cursor'], len(expected))
                    self.assertEqual(result['next_cursor'], len(expected))

        def test_cross_worker_binding_refuses_all_commands(self):
            d, meta = self.archive()
            meta['worker'] = 'other'
            (d / 'sess-test.json').write_text(json.dumps(meta))
            for action in ('status', 'output', 'send'):
                with self.subTest(action=action), self.assertRaises(Refusal):
                    m['session_client'](self.args(action))

        def test_checkin_marker_must_lead_a_new_output_line(self):
            status = m['checkin_status_text']
            marker = 'ci-abc123def456'
            # An echoed question quotes the marker mid-line: never a reply.
            echo = 'beginning with the token ' + marker + ' so the reply can be matched.\n'
            self.assertIsNone(status(echo, marker))
            self.assertIsNone(status(echo + marker, marker))
            # The marker leads its own output line, with optional leading whitespace.
            reply = marker + ' still on the assigned turn'
            self.assertEqual(status(reply + '\n', marker), reply)
            self.assertEqual(status('intro\n  ' + reply + '\n', marker), reply)
            # A marker split across deltas or without substantive status is not yet a reply.
            self.assertIsNone(status('line\n' + marker, marker))
            self.assertIsNone(status('line\n' + marker + ' -\n', marker))
            self.assertIsNone(status('line\n' + marker[:-2] + ' still working\n', marker))
            self.assertIsNone(status('text', None))

        def test_longer_marker_token_is_never_a_reply(self):
            status = m['checkin_status_text']
            marker = 'ci-abc123def456'
            # The exact marker extended by a letter, digit, underscore or its
            # own hyphen is a longer token, not this check-in's marker.
            for extension in ('X', '7', '_', '-extra'):
                with self.subTest(extension=extension):
                    self.assertIsNone(status('line\n' + marker + extension + ' still working\n', marker))
            # A longer token elsewhere is not the marker, so it never masks
            # a later genuine marker-led reply line.
            self.assertEqual(status('line\n' + marker + 'X typo\n' + marker + ' still on turn\n', marker),
                             marker + ' still on turn')

        def test_unicode_extended_marker_token_is_never_a_reply(self):
            status = m['checkin_status_text']
            marker = 'ci-abc123def456'
            # The exact marker extended by any Unicode letter, digit,
            # underscore or its own hyphen is a longer token, never the
            # marker itself; normal punctuation separators still are.
            for extension in ('\u00e9', '\u0663', '_', '-extra'):
                with self.subTest(extension=extension):
                    self.assertIsNone(status('line\n' + marker + extension + ' still working\n', marker))
            for separator in (':', ',', ' \u2014 '):
                with self.subTest(separator=separator):
                    reply = marker + separator + 'still on the assigned turn'
                    self.assertEqual(status('line\n' + reply + '\n', marker), reply)

        def test_status_must_share_the_markers_own_line(self):
            status = m['checkin_status_text']
            marker = 'ci-abc123def456'
            # A marker alone followed by an unrelated line is not a reply:
            # the substantive status must sit on the marker's own line.
            self.assertIsNone(status('line\n' + marker + '\nunrelated chatter\n', marker))
            # A split marker/status pair on a single line is a reply, shown
            # as that single correlated line only.
            self.assertEqual(status('line\n' + marker + ' still\nworking\n', marker),
                             marker + ' still')

        def test_marker_alone_never_masks_a_later_marker_led_line(self):
            status = m['checkin_status_text']
            marker = 'ci-abc123def456'
            # A marker alone on its line is not yet a reply, but it never
            # masks a later marker-led line with status in the same view.
            self.assertEqual(status(marker + '\n' + marker + ' still on turn\n', marker),
                             marker + ' still on turn')
            self.assertEqual(status('line\n' + marker + '\n' + marker + ' drafting\n', marker),
                             marker + ' drafting')

        def test_reply_displays_only_the_single_correlated_line(self):
            status = m['checkin_status_text']
            marker = 'ci-abc123def456'
            # The reply is the marker's own line only; unrelated following
            # lines are never displayed as part of the reply.
            self.assertEqual(status(marker + ' status\nunrelated following line\n', marker),
                             marker + ' status')
            self.assertEqual(status('line\n  ' + marker + ' drafting\nnext line\n', marker),
                             marker + ' drafting')

        def test_classification_runs_before_clipping(self):
            # A genuine marker-led reply longer than the display bound is
            # classified on the whole view before any clipping, so it is
            # observed instead of cropped into an Unknown; the shown reply
            # text stays bounded.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            result = self.busy_checkin(self.busy_rows(marker, 0, 40,
                                                      marker + ' ' + 'a' * 550), marker)
            self.assertEqual(result['state'], 'observed')
            self.assertEqual(result['cursor'], 3)
            self.assertTrue(result['text'].startswith(marker + ' a'))
            self.assertLessEqual(len(result['text']), 512)

        def test_mid_line_quote_at_the_clip_edge_stays_unknown(self):
            # A marker quoted mid-line exactly 512 characters before the end
            # is not a reply, and the cropped activity window never begins
            # with the marker: clipping cannot manufacture a line start.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            quote = 'ordinary quote: ' + marker + ' ' + 'x' * (512 - len(marker) - 1)
            self.assertEqual(len(quote), 512 + len('ordinary quote: '))
            result = self.busy_checkin(self.busy_rows(marker, 0, 40, quote), marker)
            self.assertEqual(result['state'], 'unknown')
            self.assertFalse(result['activity']['text'].startswith(marker))
            self.assertTrue(result['activity']['text'].startswith('\u2026'))

        def test_crop_across_deltas_never_manufactures_a_line_start(self):
            # The marker is quoted mid-line, but the tail crop lands exactly
            # on it; neither classification nor the shown window may then
            # read the marker as the start of a fresh output line.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            raw = (self.busy_rows(marker, 0, 40)
                   + json.dumps({'cursor': 3, 'kind': 'agent_message',
                                 'data': {'delta': 'x' * 497}}) + '\n'
                   + json.dumps({'cursor': 4, 'kind': 'agent_message',
                                 'data': {'delta': marker + ' ' + 'z' * (512 - len(marker) - 1)}}) + '\n')
            result = self.busy_checkin(raw, marker, wait=0.5)
            self.assertEqual(result['state'], 'unknown')
            self.assertFalse(result['activity']['text'].startswith(marker))
            # A later delta after the crop still cannot upgrade the quote.
            output = self.root / 'coord/sessions/sess-test.output.jsonl'
            raw += json.dumps({'cursor': 5, 'kind': 'agent_message',
                               'data': {'delta': ' continues\n'}}) + '\n'
            output.write_text(raw); output.chmod(0o600)
            result = m['checkin_reply'](self.args('checkin'), self.root / 'coord/.locks/none.json',
                                        'sess-test', 0, 'req', 0.5, marker, 'asking\n')
            self.assertEqual(result['state'], 'unknown')
            self.assertFalse(result['activity']['text'].startswith(marker))

        def test_marker_alone_then_unrelated_line_is_not_a_reply(self):
            # End to end: the marker alone on its line followed by an
            # unrelated line stays unconfirmed activity, never a reply.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            result = self.busy_checkin(self.busy_rows(marker, 0, 40,
                                                      marker + '\nunrelated chatter\n'), marker)
            self.assertEqual(result['state'], 'unknown')
            self.assertEqual(result['activity']['text'], marker + '\nunrelated chatter\n')

        def test_marker_alone_delta_then_marker_led_status_delta(self):
            # End to end: a marker alone in one delta never masks the
            # marker-led status line of a later delta.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            raw = (self.busy_rows(marker, 0, 40)
                   + json.dumps({'cursor': 3, 'kind': 'agent_message',
                                 'data': {'delta': marker + '\n'}}) + '\n'
                   + json.dumps({'cursor': 4, 'kind': 'agent_message',
                                 'data': {'delta': marker + ' still on the assigned turn\n'}}) + '\n')
            result = self.busy_checkin(raw, marker)
            self.assertEqual(result, {'state': 'observed', 'cursor': 4,
                                      'text': marker + ' still on the assigned turn'})

        def test_reply_shows_only_the_correlated_line_end_to_end(self):
            # End to end: the observed reply is the single correlated line,
            # never the unrelated line that follows it.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            result = self.busy_checkin(self.busy_rows(marker, 0, 40,
                                                      marker + ' status\nunrelated following line\n'), marker)
            self.assertEqual(result['state'], 'observed')
            self.assertEqual(result['text'], marker + ' status')

        def test_replaced_or_shrunk_archive_stops_correlation_as_unknown(self):
            # End to end: once polling has seen the file, a replacement or an
            # observed shrink is a different archive -- an ack from the
            # previous one never confirms the reply in the new one.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            self.archive('active')
            output = self.root / 'coord/sessions/sess-test.output.jsonl'
            head = self.busy_rows(marker, 0, 40)
            reply = json.dumps({'cursor': 1, 'kind': 'agent_message',
                                'data': {'delta': marker + ' still on the assigned turn\n'}}) + '\n'
            for mode in ('replaced', 'shrunk'):
                with self.subTest(mode=mode):
                    output.write_text(head); output.chmod(0o600)
                    def binding(*args, mode=mode):
                        if mode == 'replaced':
                            tmp = output.with_suffix('.tmp')
                            tmp.write_text(reply); tmp.chmod(0o600)
                            os.replace(tmp, output)
                        else:
                            output.write_text(reply); output.chmod(0o600)
                        return {'state': 'active'}
                    with patch.dict(g, session_binding=binding):
                        result = m['checkin_reply'](self.args('checkin'),
                                                    self.root / 'coord/.locks/none.json',
                                                    'sess-test', 0, 'req', 0.5, marker, 'asking\n')
                    self.assertEqual(result['state'], 'unknown')
                    self.assertNotIn('activity', result)

        def test_scan_floor_never_drops_below_original_after(self):
            # A partially written archive below --after never drops the scan
            # floor, so records at or below the original --after -- including
            # an ack pair and a marker-led reply -- are never replayed into a
            # claimed correlation, while a reply past the floor with its own
            # ack is still observed.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            sent_sha = hashlib.sha256(b'asking\n').hexdigest()
            self.archive('active')
            output = self.root / 'coord/sessions/sess-test.output.jsonl'
            head = self.busy_rows(marker, 1, 40)
            output.write_text(head); output.chmod(0o600)
            def row(cursor, kind, data):
                return json.dumps({'cursor': cursor, 'kind': kind, 'data': data}) + '\n'
            reply = lambda cursor: row(cursor, 'agent_message',
                                       {'delta': marker + ' still on the assigned turn\n'})
            cases = (
                ('ack-below-floor',
                 row(4, 'steer', {'request_id': 'req', 'sha256': sent_sha, 'state': 'intent'})
                 + row(5, 'steer', {'request_id': 'req', 'state': 'accepted'})
                 + reply(6), 'unknown'),
                ('reply-past-floor',
                 row(4, 'command_output', {'delta': 'x' * 40})
                 + row(5, 'command_output', {'delta': 'x' * 40})
                 + row(6, 'steer', {'request_id': 'req', 'sha256': sent_sha, 'state': 'intent'})
                 + row(7, 'steer', {'request_id': 'req', 'state': 'accepted'})
                 + reply(8), 'observed'),
            )
            for name, grown, expected in cases:
                with self.subTest(case=name):
                    output.write_text(head); output.chmod(0o600)
                    def binding(*args, grown=grown):
                        output.write_text(head + grown); output.chmod(0o600)
                        return {'state': 'active'}
                    with patch.dict(g, session_binding=binding):
                        result = m['checkin_reply'](self.args('checkin'),
                                                    self.root / 'coord/.locks/none.json',
                                                    'sess-test', 5, 'req', 0.5, marker, 'asking\n')
                    self.assertEqual(result['state'], expected)

        def busy_rows(self, marker, count, size, reply=None):
            """Ack rows, then a busy run of command output, then the reply."""
            sent_sha = hashlib.sha256(b'asking\n').hexdigest()
            rows = [(1, 'steer', {'request_id': 'req', 'sha256': sent_sha, 'state': 'intent'}),
                    (2, 'steer', {'request_id': 'req', 'state': 'accepted'})]
            rows += [(n, 'command_output', {'delta': 'x' * size}) for n in range(3, count + 3)]
            if reply is not None:
                rows.append((count + 3, 'agent_message', {'delta': reply}))
            return ''.join(json.dumps({'cursor': c, 'kind': k, 'data': d}) + '\n' for c, k, d in rows)

        def busy_checkin(self, raw, marker, wait=1.0):
            self.archive('active')
            output = self.root / 'coord/sessions/sess-test.output.jsonl'
            output.write_text(raw); output.chmod(0o600)
            return m['checkin_reply'](self.args('checkin'), self.root / 'coord/.locks/none.json',
                                      'sess-test', 0, 'req', wait, marker, 'asking\n')

        def test_busy_stream_reply_beyond_first_page_is_observed(self):
            # A reply 513 records in -- two ack rows, 510 command_output rows
            # -- stays past one page, so the scan must page forward.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            result = self.busy_checkin(self.busy_rows(marker, 510, 40,
                                                      marker + ' still on the assigned turn\n'), marker)
            self.assertEqual(result, {'state': 'observed', 'cursor': 513,
                                       'text': marker + ' still on the assigned turn'})

        def test_byte_full_page_before_reply_is_observed(self):
            # The page bound cuts by bytes long before 500 rows: 25 x 60 KiB.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            result = self.busy_checkin(self.busy_rows(marker, 25, 60000,
                                                      marker + ' still on the assigned turn\n'), marker)
            self.assertEqual(result['state'], 'observed')
            self.assertEqual(result['cursor'], 28)

        def test_reply_split_across_pages_is_observed(self):
            # The marker-led line ends page one; its status arrives on page two.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            sent_sha = hashlib.sha256(b'asking\n').hexdigest()
            head = self.busy_rows(marker, 497, 40)
            split = (json.dumps({'cursor': 500, 'kind': 'agent_message', 'data': {'delta': marker}}) + '\n'
                     + json.dumps({'cursor': 501, 'kind': 'agent_message',
                                   'data': {'delta': ' still on the assigned turn\n'}}) + '\n')
            self.archive('active')
            output = self.root / 'coord/sessions/sess-test.output.jsonl'
            output.write_text(head + split); output.chmod(0o600)
            result = m['checkin_reply'](self.args('checkin'), self.root / 'coord/.locks/none.json',
                                        'sess-test', 0, 'req', 1.0, marker, 'asking\n')
            self.assertEqual(result, {'state': 'observed', 'cursor': 501,
                                       'text': marker + ' still on the assigned turn'})

        def test_busy_stream_without_exact_ack_stays_unknown(self):
            # Without the accepted record the reply is never correlated, and
            # no unrelated text is upgraded to a claimed reply.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            sent_sha = hashlib.sha256(b'asking\n').hexdigest()
            raw = (json.dumps({'cursor': 1, 'kind': 'steer',
                               'data': {'request_id': 'req', 'sha256': sent_sha, 'state': 'intent'}}) + '\n'
                   + ''.join(json.dumps({'cursor': n, 'kind': 'command_output',
                                         'data': {'delta': 'x' * 40}}) + '\n' for n in range(2, 512))
                   + json.dumps({'cursor': 512, 'kind': 'agent_message',
                                 'data': {'delta': marker + ' still working\n'}}) + '\n')
            result = self.busy_checkin(raw, marker)
            self.assertEqual(result['state'], 'unknown')
            self.assertNotIn('activity', result)
            self.assertEqual(result['follow'], 'unio session output mock --after 0')

        def test_reply_across_a_gap_stays_unknown(self):
            # A corrupted row stops the validated prefix; a marker-led reply
            # on the far side is never matched across the gap.
            marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:req').hexdigest()[:12]
            lines = self.busy_rows(marker, 3, 40).splitlines()
            raw = '\n'.join(lines[:3] + ['broken'] + lines[3:]) + '\n'
            result = self.busy_checkin(raw + json.dumps({'cursor': 6, 'kind': 'agent_message',
                                                         'data': {'delta': marker + ' still working\n'}}) + '\n',
                                        marker)
            self.assertEqual(result['state'], 'unknown')

        def test_binding_replacement_between_archive_and_control_reads(self):
            _, meta = self.archive('active')
            path = self.root / 'input'
            path.write_text('hello'); path.chmod(0o600)
            manifest = self.root / 'coord/.locks/codex-worker-mock.json'
            manifest.parent.mkdir(parents=True)
            doc = dict(meta, project=str(self.root), pid=os.getpid(), pid_stamp='stamp')
            manifest.write_text(json.dumps(doc)); manifest.chmod(0o600)
            original = g['read_private']
            for action in ('status', 'send'):
                reads = []
                def replaced(path, *args):
                    value, inode = original(path, *args)
                    if Path(path) == manifest:
                        reads.append(1)
                        if len(reads) > 1: value['session_id'] = 'sess-replaced'
                    return value, inode
                def identity(doc):
                    self.fail('replaced binding reached native control validation')
                with patch.dict(g, read_private=replaced, identity=identity, process_stamp=lambda pid: 'stamp'):
                    if action == 'status':
                        self.assertEqual(m['session_client'](self.args(action))['state'], 'stale')
                    else:
                        with self.assertRaises(Refusal): m['session_client'](self.args(action))

        def test_unobserved_active_exit_stays_unknown(self):
            self.archive('active')
            result = m['session_client'](self.args('status'))
            self.assertEqual(result['state'], 'stale')
            self.assertIsNone(result['exit_code'])

        def test_terminal_not_overridden_by_live_cleanup(self):
            _, meta = self.archive()
            manifest = self.root / 'coord/.locks/codex-worker-mock.json'
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps(dict(meta, project=str(self.root), pid=os.getpid(), pid_stamp='stamp')))
            manifest.chmod(0o600)
            with patch.dict(g, identity=lambda d: None, process_stamp=lambda pid: 'stamp'):
                self.assertEqual(m['session_client'](self.args('status'))['state'], 'completed')

        def test_refused_start_does_not_touch_history(self):
            d, _ = self.archive()
            before = {p.name: p.read_bytes() for p in d.iterdir()}
            slot = self.root / 'slot'
            slot.write_text('{}'); slot.chmod(0o600)
            env = dict(UNIO_CODEX_PROJECT=str(self.root), UNIO_CODEX_WORKER='mock', UNIO_CODEX_TASK='TASK-1',
                       UNIO_CODEX_SLOT=str(slot), UNIO_CODEX_HOLDER=str(os.getpid()), UNIO_CODEX_SUPERVISOR='0')
            s = Server(SimpleNamespace(effort='low', model='test-sol'))
            with patch.dict(os.environ, env), patch.dict(g, identity=lambda d: None):
                with self.assertRaises(Refusal): s.run()
                with patch.object(g['signal'], 'signal'): s.close()
            self.assertEqual(before, {p.name: p.read_bytes() for p in d.iterdir()})

        def vibe_server(self):
            s = Server(SimpleNamespace(backend='vibe', effort='high', model='mistral-large-4-0', binary='never-invoke'))
            s.doc = {'worker': 'vibemgd', 'task': 'TASK-1', 'nonce': 'nonce'}
            s.session_id, s.turn, s.thread = 'sess-vibe', 'vibe-turn-1', 'private-vibe-session'
            s.manifest_inode, s.manifest = (1, 2), self.root / 'manifest'
            s.output_fd = os.open(self.root / 'vibe-output', os.O_CREAT | os.O_WRONLY, 0o600)
            self.addCleanup(os.close, s.output_fd)
            return s

        def test_vibe_provider_auth_gate(self):
            validate = m['validate_vibe_provider_auth']
            valid = {
                'auth': {
                    'modelDisplayName': 'Mistral Large 4',
                    'providerName': 'mistral',
                    'apiBase': 'https://api.mistral.ai/v1',
                    'authKind': 'api_key',
                    'apiKeyEnvVar': 'MISTRAL_API_KEY',
                    'envFilePath': '/private/.vibe/.env',
                    'sources': [{'kind': 'cli_oidc', 'state': 'in_use'}],
                }
            }
            validate(valid)
            for host in ('https://api.eu.mistral.ai/v1', 'https://api.us.mistral.ai/v1'):
                doc = json.loads(json.dumps(valid))
                doc['auth']['apiBase'] = host
                validate(doc)
            bad_cases = [
                {},
                {'auth': None},
                dict(valid, auth=dict(valid['auth'], providerName='llamacpp')),
                dict(valid, auth=dict(valid['auth'], apiBase='https://proxy.example.invalid/v1')),
                dict(valid, auth=dict(valid['auth'], apiBase='http://api.mistral.ai/v1')),
                dict(valid, auth=dict(valid['auth'], apiBase='https://api.mistral.ai:8443/v1')),
                dict(valid, auth=dict(valid['auth'], apiBase=None)),
                dict(valid, auth=dict(valid['auth'], authKind='none')),
                dict(valid, auth=dict(valid['auth'], authKind='google_adc')),
                dict(valid, auth=dict(valid['auth'], apiKeyEnvVar='OTHER_KEY')),
                dict(valid, auth=dict(valid['auth'], sources=[])),
                dict(valid, auth=dict(valid['auth'], sources=[{'kind': 'cli_oidc', 'state': 'unavailable'}])),
                dict(valid, auth=dict(valid['auth'], sources=[{'kind': 'cli_oidc', 'state': 'available'}])),
                dict(valid, auth=dict(valid['auth'], sources=[{'kind': 'process_env', 'state': 'in_use'}])),
                dict(valid, auth=dict(valid['auth'], sources=[{'kind': 'vibe_home_env_file', 'state': 'in_use'}])),
                dict(valid, auth=dict(valid['auth'], sources=[{'kind': 'os_keyring', 'state': 'in_use'}])),
                dict(valid, auth=dict(valid['auth'], sources=[
                    {'kind': 'cli_oidc', 'state': 'in_use'},
                    {'kind': 'os_keyring', 'state': 'unavailable'},
                ])),
            ]
            for payload in bad_cases:
                with self.subTest(payload=payload), self.assertRaises(Refusal):
                    validate(payload)

        def test_vibe_steer_correlation_and_schema(self):
            s = self.vibe_server()
            sent = []
            s.send = sent.append
            replies = iter([
                {'jsonrpc': '2.0', 'id': 'wrong-id', 'result': {'accepted': True, 'lastEventId': 1}},
                {'jsonrpc': '2.0', 'id': 'unio-1', 'result': {'accepted': True, 'lastEventId': 2}},
            ])
            s.message = lambda deadline: next(replies)
            res = self.steer(s, text='check tests', request_id='vibe-corr')
            self.assertEqual(res['state'], 'accepted')
            self.assertEqual(sent[0]['method'], 'turn/steer')
            self.assertEqual(sent[0]['jsonrpc'], '2.0')
            self.assertEqual(sent[0]['id'], 'unio-1')
            self.assertEqual(sent[0]['params'], {
                'sessionId': 'private-vibe-session',
                'expectedTurnId': 'vibe-turn-1',
                'message': [{'type': 'text', 'text': 'check tests'}],
            })
            # Reject explicit protocol error codes cleanly, keep internal_error and bad acks uncertain.
            for code, expected in (('stale_turn', 'rejected'), ('not_steerable', 'rejected'),
                                   ('method_not_found', 'rejected'), ('internal_error', 'uncertain')):
                s2 = self.vibe_server()
                s2.send = lambda data: None
                s2.message = lambda deadline, c=code: {'jsonrpc': '2.0', 'id': 'unio-1', 'error': {'code': c, 'message': 'err'}}
                self.assertEqual(self.steer(s2, request_id='req-' + code)['state'], expected)
            for bad_result in ({'accepted': False}, {'accepted': 1}, {'lastEventId': 2}, {'accepted': True, 'lastEventId': -1}):
                s3 = self.vibe_server()
                s3.send = lambda data: None
                s3.message = lambda deadline, r=bad_result: {'jsonrpc': '2.0', 'id': 'unio-1', 'result': r}
                self.assertEqual(self.steer(s3, request_id='req-bad')['state'], 'uncertain')

        def test_vibe_output_uses_bounded_text_cursor(self):
            import hashlib
            s = self.vibe_server()
            s.thread = 'private-vibe-session'
            events = []
            s._emit_delta = lambda kind, delta: events.append((kind, delta))

            s._vibe_event('history/entryAdded', {
                'sessionId': 'private-vibe-session',
                'entry': {
                    'id': 'eff-1',
                    'type': 'effect',
                    'generationStatus': 'in_progress',
                    'state': {'outputText': 'boot\n'},
                },
            })
            s._vibe_event('history/entryUpdated', {
                'sessionId': 'private-vibe-session',
                'entryId': 'eff-1',
                'patch': [
                    {'op': 'append', 'path': '/state/outputText', 'value': 'ok\n'},
                    {'op': 'replace', 'path': '/state/outputText', 'value': 'boot\nok\ndone\n'},
                    {'op': 'replace', 'path': '/state/outputText', 'value': 'reset:'},
                ],
            })

            self.assertEqual(events, [
                ('command_output', 'boot\n'),
                ('command_output', 'ok\n'),
                ('command_output', 'done\n'),
                ('command_output', ''),
            ])

            cursor = s.vibe_entries['eff-1']['output']
            self.assertEqual(set(vars(cursor)), {'length', '_hash'})
            self.assertEqual(cursor.length, len('reset:'))
            self.assertEqual(cursor.hexdigest(), hashlib.sha256(b'reset:').hexdigest())

            chunk = 'x' * (256 * 1024)
            expected_hash = hashlib.sha256(b'reset:')
            for _ in range(8):
                events.clear()
                s._vibe_event('history/entryUpdated', {
                    'sessionId': 'private-vibe-session',
                    'entryId': 'eff-1',
                    'patch': [{'op': 'append', 'path': '/state/outputText', 'value': chunk}],
                })
                expected_hash.update(chunk.encode('utf-8'))
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0][0], 'command_output')
                self.assertEqual(len(events[0][1]), len(chunk))
                events.clear()

            self.assertEqual(set(vars(cursor)), {'length', '_hash'})
            self.assertEqual(cursor.length, len('reset:') + 8 * len(chunk))
            self.assertEqual(cursor.hexdigest(), expected_hash.hexdigest())

        def test_vibe_events_turn_states_and_callback_refusal(self):
            for turn, expected in (
                ({'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'completed'}, 0),
                ({'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'completed', 'stopReason': 'limit'}, 1),
                ({'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'completed', 'stopReason': 'length'}, 1),
                ({'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'completed', 'rejectReason': 'hook'}, 1),
                ({'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'completed', 'skipReason': 'hook'}, 1),
                ({'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'failed', 'error': {'code': 'backend_error', 'message': 'secret'}}, 1),
                ({'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'interrupted'}, 130),
                ({'id': 'vibe-turn-1', 'sessionId': 'private-vibe-session', 'status': 'in_progress'}, None),
                ({'id': 'other-turn', 'sessionId': 'private-vibe-session', 'status': 'completed'}, None),
                ({'id': 'vibe-turn-1', 'sessionId': 'other-session', 'status': 'completed'}, None),
            ):
                s = self.vibe_server()
                s.event({'jsonrpc': '2.0', 'method': 'turn/completed', 'params': {'sessionId': turn['sessionId'], 'turn': turn}})
                self.assertEqual(s.done, expected, turn)
            s = self.vibe_server()
            sent = []
            s.send = sent.append
            s.event({'jsonrpc': '2.0', 'id': 7, 'method': 'callback/call', 'params': {'callback': {'callbackId': 'cb-7'}}})
            self.assertEqual(sent, [{'jsonrpc': '2.0', 'id': 7, 'error': {'code': 'method_not_found', 'message': 'Noninteractive Source request unsupported'}}])
            # User steer echoes must never be emitted as assistant replies; assistant and effect deltas do emit.
            records = []
            s.record_output = lambda kind, data: records.append((kind, data))
            with patch('sys.stdout', io.StringIO()):
                s.event({'jsonrpc': '2.0', 'method': 'history/entryAdded', 'params': {
                    'sessionId': 'private-vibe-session',
                    'entry': {'id': 'u1', 'type': 'message', 'role': 'user', 'source': 'turn_steer',
                              'content': [{'type': 'text', 'text': 'steer echo'}]}
                }})
                s.event({'jsonrpc': '2.0', 'method': 'history/entryAdded', 'params': {
                    'sessionId': 'private-vibe-session',
                    'entry': {'id': 'a1', 'type': 'message', 'role': 'assistant', 'generationStatus': 'in_progress',
                              'content': [{'type': 'text', 'text': 'hello '}]}
                }})
                s.event({'jsonrpc': '2.0', 'method': 'history/entryUpdated', 'params': {
                    'sessionId': 'private-vibe-session', 'entryId': 'a1',
                    'patch': [{'op': 'append', 'path': '/content/0/text', 'value': 'world'}]
                }})
                s.event({'jsonrpc': '2.0', 'method': 'history/entryAdded', 'params': {
                    'sessionId': 'private-vibe-session',
                    'entry': {'id': 'e1', 'type': 'effect', 'generationStatus': 'in_progress',
                              'state': {'status': 'running', 'outputText': 'cmd1\n'}}
                }})
                s.event({'jsonrpc': '2.0', 'method': 'history/entryUpdated', 'params': {
                    'sessionId': 'private-vibe-session', 'entryId': 'e1',
                    'patch': [{'op': 'append', 'path': '/state/outputText', 'value': 'cmd2\n'}]
                }})
            self.assertEqual(records, [
                ('agent_message', {'delta': 'hello '}),
                ('agent_message', {'delta': 'world'}),
                ('command_output', {'delta': 'cmd1\n'}),
                ('command_output', {'delta': 'cmd2\n'}),
            ])

        def test_vibe_cli_flag_guardrails(self):
            for flag in (['--sandbox', 'workspace-write'], ['--approval-policy', 'never']):
                proc = subprocess.run(
                    ['python3', '-I', '-S', '-B', str(helper), 'run', '--backend', 'vibe',
                     '--model', 'mistral-large-4-0', '--effort', 'high', *flag],
                    capture_output=True, text=True, timeout=5)
                self.assertEqual(proc.returncode, 2)

    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Boundaries))
    if not result.wasSuccessful():
        raise AssertionError('managed boundary regressions failed')


def main():
    regressions()
    with tempfile.TemporaryDirectory(prefix='unio-session-test-') as directory:
        h = SessionHarness(directory)
        try:
            # 1. Pre-launch checks: unsupported routes and invalid arguments refuse with no provider launch
            res = json.loads(h.call('session', 'status', 'legacy', '--json', code=2).stdout)
            assert res['state'] == 'unsupported' and res['worker'] == 'legacy'
            res = json.loads(h.call('session', 'output', 'legacy', '--json', code=2).stdout)
            assert res['state'] == 'unsupported'
            h.call('session', 'status', 'nonexistent', '--json', code=2)
            h.call('session', 'status', 'bad/label', '--json', code=2)
            h.call('session', 'output', 'mock', '--after', '-1', '--json', code=2)
            h.call('session', 'output', 'mock', '--limit', '0', '--json', code=2)
            h.call('session', 'output', 'mock', '--limit', '501', '--json', code=2)
            dummy_file = h.base / 'dummy.txt'
            dummy_file.write_text('test')
            dummy_file.chmod(0o600)
            h.call('session', 'send', 'legacy', '--file', str(dummy_file), '--request-id', 'req1', '--json', code=2)
            h.call('session', 'send', 'mock', '--file', str(dummy_file), '--request-id', 'bad id spaces', '--json', code=2)
            h.call('session', 'send', 'mock', '--file', str(h.base / 'nonexistent'), '--request-id', 'req1', '--json', code=2)

            empty_file = h.base / 'empty.txt'
            empty_file.write_text('')
            empty_file.chmod(0o600)
            h.call('session', 'send', 'mock', '--file', str(empty_file), '--request-id', 'req1', '--json', code=2)

            large_file = h.base / 'large.txt'
            large_file.write_text('x' * 8193)
            large_file.chmod(0o600)
            h.call('session', 'send', 'mock', '--file', str(large_file), '--request-id', 'req1', '--json', code=2)

            symlink_file = h.base / 'symlink.txt'
            symlink_file.symlink_to(dummy_file)
            h.call('session', 'send', 'mock', '--file', str(symlink_file), '--request-id', 'req1', '--json', code=2)

            world_readable = h.base / 'world.txt'
            world_readable.write_text('content')
            world_readable.chmod(0o644)
            h.call('session', 'send', 'mock', '--file', str(world_readable), '--request-id', 'req1', '--json', code=2)

            invalid_utf8 = h.base / 'invalid-utf8.txt'
            invalid_utf8.write_bytes(b'\xff')
            invalid_utf8.chmod(0o600)
            h.call('session', 'send', 'mock', '--file', str(invalid_utf8), '--request-id', 'req1', '--json', code=2)

            # Before launch: sending to mock refuses
            h.call('session', 'send', 'mock', '--file', str(dummy_file), '--request-id', 'req1', '--json', code=2)
            unsupported = h.call('steer', 'legacy', 'no-live-session', '--now',
                                 '--file', str(dummy_file), '--request-id', 'req-now',
                                 '--json', code=2)
            assert json.loads(unsupported.stdout)['state'] == 'unsupported'
            # Check-in convenience: unsupported routes and invalid bounds refuse before launch.
            unsupported_ci = json.loads(h.call('check-in', 'legacy', '--json', code=2).stdout)
            assert unsupported_ci['state'] == 'unsupported'
            assert unsupported_ci['checkin'] == {'request_id': None, 'state': 'unsupported'}
            assert 'cannot receive live input' in unsupported_ci['note']
            assert unsupported_ci['follow'] == 'unio session status legacy'
            # Out-of-range --wait/--tail and an explicitly empty or invalid
            # --request-id refuse with a precise static note in both views.
            bad_wait = json.loads(h.call('check-in', 'mock', '--wait', '301', '--json', code=2).stdout)
            assert bad_wait['state'] == 'stale-or-invalid' and bad_wait['effective'] == 'Unknown'
            assert 'invalid --wait value; accepted range is 0-300' == bad_wait['note']
            assert 'checkin' not in bad_wait
            bad_wait_text = h.call('check-in', 'mock', '--wait', '-1', code=2).stdout
            assert 'state=stale-or-invalid' in bad_wait_text
            assert 'invalid --wait value; accepted range is 0-300' in bad_wait_text
            bad_tail = json.loads(h.call('check-in', 'mock', '--tail', '0', '--json', code=2).stdout)
            assert bad_tail['state'] == 'stale-or-invalid'
            assert 'invalid --tail value; accepted range is 1-100' == bad_tail['note']
            bad_tail_text = h.call('check-in', 'mock', '--tail', '101', code=2).stdout
            assert 'invalid --tail value; accepted range is 1-100' in bad_tail_text
            empty_id = json.loads(h.call('check-in', 'mock', '--request-id', '', '--json', code=2).stdout)
            assert empty_id['state'] == 'stale-or-invalid'
            assert 'invalid --request-id value' in empty_id['note']
            assert 'checkin' not in empty_id, 'explicit empty request id generated an automatic id'
            invalid_id = h.call('check-in', 'mock', '--request-id', 'bad id spaces', code=2).stdout
            assert 'invalid --request-id value' in invalid_id
            h.call('check-in', 'bad/label', '--json', code=2)
            assert len(h.messages()) == 0, 'pre-checks emitted provider calls'
            print('ok unsupported routes, invalid bounds, unsafe files refuse before launch', flush=True)

            # 2. Live managed run: status, active-turn steering, duplicate idempotency, output reconnect
            task_name = h.start('hold')
            status = json.loads(h.call('session', 'status', 'mock', '--json').stdout)
            assert status['state'] == 'active' and status['exit_code'] is None
            assert status['worker'] == 'mock' and status['task'] == task_name
            assert status['route'] == 'codex-app-server' and status['effective'] == 'Unknown'
            assert status['model'] == 'test-sol'
            session_id = status['session_id']
            assert session_id.startswith('sess-')
            assert status['output_cursor'] >= 1

            # Plain text status formatting
            status_text = h.call('session', 'status', 'mock').stdout
            assert f'session_id={session_id}' in status_text and 'state=active' in status_text

            # A second helper with the same live native slot must lose the exclusive claim
            # without altering any archive bytes or latest pointer.
            owned_doc = json.loads(h.manifest.read_text())
            archive = h.root / 'coord/sessions'
            snapshot = {p.name: p.read_bytes() for p in archive.iterdir()}
            duplicate_env = dict(h.env, UNIO_CODEX_PROJECT=str(h.root), UNIO_CODEX_WORKER='mock',
                UNIO_CODEX_TASK=task_name, UNIO_CODEX_SLOT=owned_doc['slot'],
                UNIO_CODEX_HOLDER=str(owned_doc['holder']), UNIO_CODEX_SUPERVISOR=str(os.getpid()),
                TASKFILE=str(h.root / 'coord/reports' / (task_name + '.prompt.md')))
            duplicate = subprocess.run(['python3', '-I', '-S', '-B', str(SOURCE / 'tools/codex-worker.py'),
                'run', '--model', 'test-sol', '--effort', 'low'], cwd=h.root / 'wt/mock',
                env=duplicate_env, capture_output=True, timeout=5)
            assert duplicate.returncode == 2, duplicate.stderr
            assert snapshot == {p.name: p.read_bytes() for p in archive.iterdir()}, 'duplicate changed owned history'
            assert len([m for m in h.messages() if 'launch' in m]) == 1
            print('ok duplicate native startup preserves existing archive bytes', flush=True)

            # A stale explicit session ID refuses before sending an RPC
            steer_file = h.base / 'steer1.txt'
            steer_file.write_text('focus on test validation first\n')
            steer_file.chmod(0o600)
            stale_res = h.call('steer', 'mock', 'stale-session-id', '--file', str(steer_file),
                               '--request-id', 'steer-stale', '--now', '--json', code=2)
            assert stale_res.returncode == 2
            assert json.loads(stale_res.stdout)['state'] == 'stale'
            assert not [m for m in h.messages() if m.get('method') == 'turn/steer']

            h.call('session', 'send', 'mock', '--now', '--file', str(steer_file), '--request-id', 'steer-no-id', code=2)
            assert not any(m.get('method') == 'turn/steer' for m in h.messages())

            # Send valid steering text using the common steer command
            send_res = json.loads(h.call('steer', 'mock', session_id, '--file', str(steer_file),
                                         '--request-id', 'steer-01', '--now', '--json').stdout)
            assert send_res['state'] == 'accepted'
            assert send_res['session_id'] == session_id
            assert send_res['request_id'] == 'steer-01'

            steer_msgs = [m for m in h.messages() if m.get('method') == 'turn/steer']
            assert len(steer_msgs) == 1
            assert steer_msgs[0]['params']['input'][0]['text'] == 'focus on test validation first\n'
            assert steer_msgs[0]['params']['expectedTurnId'] == 'one-turn'
            assert steer_msgs[0]['params']['threadId'] == 'private-thread'

            # Repeated identical steering request: returns recorded result without second provider RPC
            send_repeat = json.loads(h.call('session', 'send', 'mock', '--file', str(steer_file),
                                            '--request-id', 'steer-01', '--json').stdout)
            assert send_repeat['state'] == 'accepted'
            assert send_repeat['request_id'] == 'steer-01'
            assert len([m for m in h.messages() if m.get('method') == 'turn/steer']) == 1, 'repeated identical request triggered RPC'

            # Changed content for existing request-id refuses without provider call
            changed_file = h.base / 'changed.txt'
            changed_file.write_text('different content\n')
            changed_file.chmod(0o600)
            send_conflict = json.loads(h.call('session', 'send', 'mock', '--file', str(changed_file),
                                              '--request-id', 'steer-01', '--json', code=2).stdout)
            assert send_conflict['state'] == 'rejected'
            assert len([m for m in h.messages() if m.get('method') == 'turn/steer']) == 1, 'conflicting request triggered RPC'

            # Second distinct steering request
            steer2_file = h.base / 'steer2.txt'
            steer2_file.write_text('next steering message\n')
            steer2_file.chmod(0o600)
            send_res2 = json.loads(h.call('session', 'send', 'mock', '--file', str(steer2_file),
                                          '--request-id', 'steer-02', '--json').stdout)
            assert send_res2['state'] == 'accepted'
            assert len([m for m in h.messages() if m.get('method') == 'turn/steer']) == 2

            # Output retrieval
            out = json.loads(h.call('session', 'output', 'mock', '--json').stdout)
            assert out['session_id'] == session_id
            assert out['worker'] == 'mock'
            assert len(out['records']) >= 3
            assert out['truncated'] is False
            assert out['gap'] is False
            kinds = [r['kind'] for r in out['records']]
            assert 'lifecycle' in kinds and 'agent_message' in kinds and 'steer' in kinds

            # Output reconnect pagination
            p1 = json.loads(h.call('session', 'output', 'mock', '--after', '0', '--limit', '2', '--json').stdout)
            assert len(p1['records']) == 2
            assert p1['next_cursor'] == p1['records'][-1]['cursor']
            assert p1['truncated'] is True

            p2 = json.loads(h.call('session', 'output', 'mock', '--after', str(p1['next_cursor']), '--limit', '10', '--json').stdout)
            assert len(p2['records']) > 0
            assert p2['records'][0]['cursor'] > p1['next_cursor']

            # Gap reporting
            gap_out = json.loads(h.call('session', 'output', 'mock', '--after', '500', '--json').stdout)
            assert gap_out['gap'] is True
            assert len(gap_out['records']) == 0

            # Text format output
            text_out = h.call('session', 'output', 'mock').stdout
            assert f'session_id={session_id}' in text_out and 'output_cursor=' in text_out

            # Full 8 KiB UTF-8 and worst-case JSON escaping must fit the wire unchanged.
            for request_id, content in [('unicode-8k', 'é' * 4096), ('escaped-8k', '\x00' * 8192)]:
                steer_file.write_text(content)
                wide = json.loads(h.call('session', 'send', 'mock', '--file', str(steer_file),
                                         '--request-id', request_id, '--json').stdout)
                assert wide['state'] == 'accepted'
                last = [m for m in h.messages() if m.get('method') == 'turn/steer'][-1]
                assert last['params']['input'][0]['text'] == content
            print('ok full 8KiB UTF-8 and JSON-escaped input delivered unchanged', flush=True)

            # 2b. Exact-session check-in convenience: observation, one live question, ack distinct from reply.
            ci_file = h.base / 'checkin.txt'
            ci_file.write_text('what are you doing right now?\n')
            ci_file.chmod(0o600)
            ci = json.loads(h.call('check-in', 'mock', '--file', str(ci_file),
                                   '--request-id', 'ci-01', '--wait', '5', '--json').stdout)
            assert ci['state'] == 'active' and ci['session_id'] == session_id
            assert ci['route'] == 'codex-app-server' and ci['effective'] == 'Unknown'
            assert ci['exit_code'] is None
            assert ci['checkin'] == {'request_id': 'ci-01', 'state': 'accepted'}
            # Caller-owned bytes carry no marker, so the echoed question is
            # unconfirmed activity, never a claimed reply.
            assert ci['reply']['state'] == 'unknown'
            assert 'steered: what are you doing right now?' in ci['reply']['activity']['text']
            ci_steer = [m for m in h.messages() if m.get('method') == 'turn/steer'][-1]
            assert ci_steer['params']['input'][0]['text'] == 'what are you doing right now?\n'
            ci_kinds = [r['kind'] for r in ci['activity']['records']]
            assert 'agent_message' in ci_kinds and 'steer' in ci_kinds and 'lifecycle' in ci_kinds
            # The built-in status question is used when no file is given, and
            # only its unique per-request marker correlates the reply. The
            # echoed question quotes the marker mid-line, so the question
            # itself stays unconfirmed activity, never a claimed reply.
            ci_default = json.loads(h.call('check-in', 'mock', '--wait', '1', '--json').stdout)
            assert ci_default['checkin']['state'] == 'accepted'
            assert ci_default['checkin']['request_id'].startswith('ci-')
            default_text = [m for m in h.messages() if m.get('method') == 'turn/steer'][-1]['params']['input'][0]['text']
            assert 'one short line' in default_text and 'Do not start new work' in default_text
            assert ci_default['reply']['state'] == 'unknown' and 'text' not in ci_default['reply']
            assert 'so the reply can be matched' in ci_default['reply']['activity']['text']
            # Text mode keeps acknowledgement, unconfirmed activity and a copyable follow command distinguishable.
            ci_text = h.call('check-in', 'mock', '--file', str(ci_file),
                             '--request-id', 'ci-02', '--wait', '5').stdout
            assert 'state=active' in ci_text and 'channel acknowledgement' in ci_text
            assert 'reply: not observed' in ci_text and 'unconfirmed activity, not a check-in reply' in ci_text
            assert 'follow: unio session output mock --after' in ci_text
            print('ok exact-session check-in observes activity, asks live, separates ack from reply', flush=True)

            h.terminate()
            print('ok live status, active-turn steering, duplicate idempotency, output reconnect', flush=True)

            # 3. Post-run historical inspection: survives termination and normal exit
            hist = json.loads(h.call('session', 'status', 'mock', '--json').stdout)
            assert hist['state'] == 'interrupted' and hist['exit_code'] == 143
            assert hist['session_id'] == session_id

            hist_out = json.loads(h.call('session', 'output', 'mock', '--json').stdout)
            assert hist_out['session_id'] == session_id
            last_record = hist_out['records'][-1]
            assert last_record['kind'] == 'lifecycle'
            assert last_record['data']['event'] == 'session_completed'
            assert last_record['data']['exit_code'] == 143

            # Completed source refuses new steering
            before_steer = len([m for m in h.messages() if m.get('method') == 'turn/steer'])
            h.call('session', 'send', 'mock', '--file', str(steer_file), '--request-id', 'steer-late', '--json', code=2)
            assert len([m for m in h.messages() if m.get('method') == 'turn/steer']) == before_steer

            # A finished session cannot receive live check-in input; nothing is queued.
            ci_done = json.loads(h.call('check-in', 'mock', '--json', code=2).stdout)
            assert ci_done['state'] == 'interrupted' and ci_done['session_id'] == session_id
            assert ci_done['checkin'] == {'request_id': None, 'state': 'unsupported'}
            assert 'cannot receive live input' in ci_done['note']
            assert len([m for m in h.messages() if m.get('method') == 'turn/steer']) == before_steer

            # Observation works under STOP
            stop_file = h.root / 'coord/STOP'
            stop_file.touch()
            stop_hist = json.loads(h.call('session', 'status', 'mock', '--json').stdout)
            assert stop_hist['state'] == 'interrupted' and stop_hist['exit_code'] == 143
            stop_out = json.loads(h.call('session', 'output', 'mock', '--json').stdout)
            assert stop_out['session_id'] == session_id
            stop_file.unlink()
            print('ok historical inspection survives completion and works under STOP; late input refuses', flush=True)

            # 3a. A corrupt binding keeps the JSON and text states the same:
            # uncertain/stale-or-invalid is never relabelled unsupported.
            latest_binding = h.root / 'coord/sessions/latest-mock.json'
            original_binding = latest_binding.read_text()
            latest_binding.write_text('{}')
            corrupt_json = json.loads(h.call('check-in', 'mock', '--wait', '1', '--json', code=2).stdout)
            assert corrupt_json['state'] == 'stale-or-invalid'
            corrupt_text = h.call('check-in', 'mock', '--wait', '1', code=2).stdout
            assert 'state=stale-or-invalid' in corrupt_text
            assert 'state=unsupported' not in corrupt_text
            assert 'no readable managed session binding' in corrupt_text
            latest_binding.write_text(original_binding)
            print('ok a corrupt binding reports its actual state in JSON and text views', flush=True)

            # 3b. Demonstrated negative condition: a custom file saying
            # "continue" is not answered by unrelated assistant output that
            # merely contains those bytes; no substring or echo claims a reply.
            h.start('hold', extra={'FAKE_STEER_REPLY': 'I will continue\nwith the ongoing task text\n'})
            cont_file = h.base / 'continue.txt'
            cont_file.write_text('continue\n')
            cont_file.chmod(0o600)
            neg = json.loads(h.call('check-in', 'mock', '--file', str(cont_file),
                                    '--request-id', 'ci-neg', '--wait', '2', '--json').stdout)
            assert neg['state'] == 'active'
            assert neg['checkin'] == {'request_id': 'ci-neg', 'state': 'accepted'}
            neg_steer = [m for m in h.messages() if m.get('method') == 'turn/steer'][-1]
            assert neg_steer['params']['input'][0]['text'] == 'continue\n'
            assert neg['reply']['state'] == 'unknown'
            assert 'I will continue' in neg['reply']['activity']['text']
            assert neg['follow'] == 'unio session output mock --after ' + str(neg['reply']['activity']['cursor'])
            h.terminate()
            print('ok custom check-in bytes inside unrelated output stay unconfirmed activity', flush=True)

            # 3c. Streamed check-in replies: a marker-only chunk is not yet a
            # useful reply, so observed arrives only once real status follows
            # the marker; a marker alone until the deadline stays Unknown.
            stream_marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:ci-stream').hexdigest()[:12]
            h.start('hold', extra={'FAKE_STEER_REPLY_STREAM': 'marker_status'})
            streamed = json.loads(h.call('check-in', 'mock', '--request-id', 'ci-stream',
                                         '--wait', '5', '--json').stdout)
            assert streamed['checkin'] == {'request_id': 'ci-stream', 'state': 'accepted'}
            assert streamed['reply']['state'] == 'observed'
            assert streamed['reply']['text'] == stream_marker + ' still on the assigned turn after the marker'
            h.terminate()
            h.start('hold', extra={'FAKE_STEER_REPLY_STREAM': 'marker_only'})
            mark_marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:ci-mark').hexdigest()[:12]
            marker_only = json.loads(h.call('check-in', 'mock', '--request-id', 'ci-mark',
                                            '--wait', '1', '--json').stdout)
            assert marker_only['checkin'] == {'request_id': 'ci-mark', 'state': 'accepted'}
            assert marker_only['reply']['state'] == 'unknown' and 'text' not in marker_only['reply']
            assert marker_only['reply']['activity']['text'] == mark_marker
            h.terminate()
            print('ok streamed check-in waits for status after the marker; marker alone stays Unknown', flush=True)

            # 3d. An echoed question embeds the marker mid-line, so it is never
            # itself a reply; only the later marker-led status line is observed.
            echo_marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:ci-echo').hexdigest()[:12]
            question = ('Operator live check-in: reply with one short line describing what you are '
                        'doing right now, beginning with the token ' + echo_marker + ' so the reply '
                        'can be matched to this check-in. Do not start new work, do not change your '
                        'plan, and do not treat this as a new task.\n')
            h.start('hold', extra={'FAKE_STEER_REPLY': question + echo_marker + ' finishing the assigned turn\n'})
            echoed = json.loads(h.call('check-in', 'mock', '--request-id', 'ci-echo',
                                       '--wait', '5', '--json').stdout)
            assert echoed['checkin'] == {'request_id': 'ci-echo', 'state': 'accepted'}
            assert echoed['reply']['state'] == 'observed'
            assert echoed['reply']['text'] == echo_marker + ' finishing the assigned turn'
            h.terminate()
            print('ok an echoed question stays unconfirmed while a later marker-led reply is observed', flush=True)

            # 3e. A busy stream floods command output between the ack and the
            # reply, so the reply lands beyond the first output page; the
            # live check-in still observes the marker-led status line.
            busy_marker = 'ci-' + hashlib.sha256(b'unio-live-check-in:ci-busy').hexdigest()[:12]
            h.start('hold', extra={'FAKE_STEER_BUSY_ROWS': '510',
                                   'FAKE_STEER_REPLY': busy_marker + ' still on the assigned turn\n'})
            busy = json.loads(h.call('check-in', 'mock', '--request-id', 'ci-busy',
                                     '--wait', '5', '--json').stdout)
            assert busy['checkin'] == {'request_id': 'ci-busy', 'state': 'accepted'}
            assert busy['reply']['state'] == 'observed'
            assert busy['reply']['text'] == busy_marker + ' still on the assigned turn'
            assert busy['follow'] == 'unio session output mock --after ' + str(busy['reply']['cursor'])
            h.terminate()
            print('ok busy-stream check-in observes a reply beyond the first output page', flush=True)

            # 4. Normal success and failure exits preserved in session records
            h.start('success')
            h.finish(0)
            succ_status = json.loads(h.call('session', 'status', 'mock', '--json').stdout)
            assert succ_status['state'] == 'completed' and succ_status['exit_code'] == 0

            h.start('exit')
            h.finish(7)
            fail_status = json.loads(h.call('session', 'status', 'mock', '--json').stdout)
            assert fail_status['state'] == 'failed' and fail_status['exit_code'] == 7
            print('ok real success and failed exit statuses preserved in session records', flush=True)

            # 5. Failed transport steering: no silent replay of uncertain request
            h.start('hold', extra={'FAKE_REJECT_STEER': '1'})
            before = len([m for m in h.messages() if m.get('method') == 'turn/steer'])
            reject_file = h.base / 'reject.txt'
            reject_file.write_text('reject steer\n')
            reject_file.chmod(0o600)
            res = json.loads(h.call('session', 'send', 'mock', '--file', str(reject_file),
                                    '--request-id', 'steer-fail', '--json', code=2).stdout)
            assert res['state'] == 'rejected'
            assert len([m for m in h.messages() if m.get('method') == 'turn/steer']) == before + 1

            # Replaying the failed request ID must NOT send another provider RPC
            res2 = json.loads(h.call('session', 'send', 'mock', '--file', str(reject_file),
                                     '--request-id', 'steer-fail', '--json', code=2).stdout)
            assert res2['state'] == 'rejected'
            assert len([m for m in h.messages() if m.get('method') == 'turn/steer']) == before + 1, 'uncertain/failed request was replayed'
            h.terminate()
            print('ok failed steering transport is not silently replayed', flush=True)

            for extra in ({'FAKE_TIMEOUT_STEER': '1'}, {'FAKE_WRONG_TURN': '1'}):
                h.start('hold', extra=extra)
                before = len([m for m in h.messages() if m.get('method') == 'turn/steer'])
                for _ in range(2):
                    res = json.loads(h.call('session', 'send', 'mock', '--file', str(reject_file),
                        '--request-id', 'uncertain', '--json', code=2).stdout)
                    assert res['state'] == 'uncertain'
                assert len([m for m in h.messages() if m.get('method') == 'turn/steer']) == before + 1
                h.terminate()
            print('ok native timeout and mismatched acknowledgement stay uncertain without replay', flush=True)

            # 6. Opt-in managed Vibe live route through the common unio steer command
            # Stock headless Vibe route stays untouched and reports unsupported without launching app-server.
            stock_steer = json.loads(h.call('steer', 'vibestock', 'no-live-session', '--now',
                                            '--file', str(dummy_file), '--request-id', 'vibe-stock',
                                            '--json', code=2).stdout)
            assert stock_steer['state'] == 'unsupported'
            assert len(h.vibe_messages()) == 0
            # Stock headless Vibe check-in reports unsupported without launching app-server.
            stock_ci = json.loads(h.call('check-in', 'vibestock', '--json', code=2).stdout)
            assert stock_ci['state'] == 'unsupported'
            assert stock_ci['checkin'] == {'request_id': None, 'state': 'unsupported'}
            assert 'cannot receive live input' in stock_ci['note']
            assert len(h.vibe_messages()) == 0

            # Owner hold blocks managed Vibe admission before launching vibe-app-server.
            h.call('off', 'vibemgd')
            h.start_worker('vibemgd', mode='success', mode_env='FAKE_VIBE_MODE')
            h.finish(code=None, worker='vibemgd')
            assert h.process.returncode != 0
            assert len(h.vibe_messages()) == 0
            h.call('on', 'vibemgd')

            # API-key environment refuses before spawning vibe-app-server and never logs the secret.
            h.start_worker('vibemgd', mode='success', mode_env='FAKE_VIBE_MODE',
                           extra={'MISTRAL_API_KEY': 'vibe-secret-never-log'})
            out, err = h.finish(2, worker='vibemgd')
            assert 'vibe-secret-never-log' not in out and 'vibe-secret-never-log' not in err
            assert len(h.vibe_messages()) == 0

            # providerAuth/read refusals happen before turn/start (zero inference).
            for auth_mode in ('api_key', 'unavailable', 'absent', 'third_party', 'unsupported'):
                before_vibe = len(h.vibe_messages())
                h.start_worker('vibemgd', mode='success', mode_env='FAKE_VIBE_MODE',
                               extra={'FAKE_VIBE_AUTH': auth_mode})
                h.finish(2, worker='vibemgd')
                new_msgs = h.vibe_messages()[before_vibe:]
                assert any(m.get('method') == 'providerAuth/read' for m in new_msgs), auth_mode
                assert not any(m.get('method') == 'turn/start' for m in new_msgs), auth_mode
            print('ok Vibe auth gate refuses key, absent, unavailable, third-party and unsupported auth before inference', flush=True)

            # Live managed Vibe run: route/capabilities, privacy, callback refusal, unsupported effort, and steer --now.
            before_vibe = len(h.vibe_messages())
            vibe_task = h.start_worker('vibemgd', mode='hold', mode_env='FAKE_VIBE_MODE',
                                       extra={'FAKE_VIBE_CALLBACK': '1', 'FAKE_VIBE_UNPINNED_START': '1'})
            vstatus_raw = h.call('session', 'status', 'vibemgd', '--json').stdout
            vstatus = json.loads(vstatus_raw)
            assert vstatus['state'] == 'active' and vstatus['exit_code'] is None
            assert vstatus['worker'] == 'vibemgd' and vstatus['task'] == vibe_task
            assert vstatus['route'] == 'vibe-app-server' and vstatus['effective'] == 'Unknown'
            assert vstatus['capabilities'] == ['status', 'output', 'steer_now']
            assert vstatus['model'] == 'mistral-large-4-0' and vstatus['requested'] == 'high'
            assert vstatus['configured'] is None
            for private_val in ('private-vibe-session', 'vibe-turn-1', '/private/.vibe/.env', 'api.mistral.ai'):
                assert private_val not in vstatus_raw
            vsid = vstatus['session_id']

            # Unsupported worker-effort control on Vibe reports actual route with empty supported list and zero RPCs.
            before_effort = len(h.vibe_messages())
            eff_q = json.loads(h.call('worker-effort', 'vibemgd', '--json', code=2).stdout)
            assert eff_q['route'] == 'vibe-app-server' and eff_q['supported'] == [] and eff_q['state'] == 'unsupported'
            eff_set = json.loads(h.call('worker-effort', 'vibemgd', 'low', '--json', code=2).stdout)
            assert eff_set['route'] == 'vibe-app-server' and eff_set['supported'] == [] and eff_set['state'] == 'rejected'
            assert len(h.vibe_messages()) == before_effort

            # Stale session ID refuses without sending turn/steer.
            vibe_steer_file = h.base / 'vibe-steer.txt'
            vibe_steer_file.write_text('check vibe wire contract first\n')
            vibe_steer_file.chmod(0o600)
            vstale = json.loads(h.call('steer', 'vibemgd', 'stale-vibe-session', '--now',
                                       '--file', str(vibe_steer_file), '--request-id', 'vibe-stale',
                                       '--json', code=2).stdout)
            assert vstale['state'] == 'stale'
            assert not any(m.get('method') == 'turn/steer' for m in h.vibe_messages()[before_vibe:])

            # Steer via common entry point with --now.
            vsend_raw = h.call('steer', 'vibemgd', vsid, '--now',
                               '--file', str(vibe_steer_file), '--request-id', 'vibe-steer-01', '--json').stdout
            vsend = json.loads(vsend_raw)
            assert vsend == {'session_id': vsid, 'worker': 'vibemgd', 'task': vibe_task,
                             'request_id': 'vibe-steer-01', 'state': 'accepted'}
            for private_val in ('private-vibe-session', 'vibe-turn-1'):
                assert private_val not in vsend_raw

            vsteer_msgs = [m for m in h.vibe_messages()[before_vibe:] if m.get('method') == 'turn/steer']
            assert len(vsteer_msgs) == 1
            assert vsteer_msgs[0]['jsonrpc'] == '2.0'
            assert vsteer_msgs[0]['params'] == {
                'sessionId': 'private-vibe-session',
                'expectedTurnId': 'vibe-turn-1',
                'message': [{'type': 'text', 'text': 'check vibe wire contract first\n'}],
            }

            # Verify acceptance did not fabricate an assistant reply; only the initial streamed assistant output appears.
            vout = json.loads(h.call('session', 'output', 'vibemgd', '--json').stdout)
            agent_text = ''.join(r['data']['delta'] for r in vout['records'] if r['kind'] == 'agent_message')
            assert agent_text == 'vibe streamed output\n'
            assert any(r['kind'] == 'steer' and r['data'].get('state') == 'accepted' for r in vout['records'])

            # Idempotent repeat and conflicting content for the same request ID.
            vrepeat = json.loads(h.call('steer', 'vibemgd', vsid, '--now',
                                        '--file', str(vibe_steer_file), '--request-id', 'vibe-steer-01', '--json').stdout)
            assert vrepeat['state'] == 'accepted'
            assert len([m for m in h.vibe_messages()[before_vibe:] if m.get('method') == 'turn/steer']) == 1

            vconflict = json.loads(h.call('steer', 'vibemgd', vsid, '--now',
                                          '--file', str(changed_file), '--request-id', 'vibe-steer-01',
                                          '--json', code=2).stdout)
            assert vconflict['state'] == 'rejected'
            assert len([m for m in h.vibe_messages()[before_vibe:] if m.get('method') == 'turn/steer']) == 1

            # Verify startup callback/call was refused with JSON-RPC 2.0 ProtocolError, never approved.
            cb_replies = [m for m in h.vibe_messages()[before_vibe:] if m.get('id') == 1 and 'error' in m]
            assert cb_replies and cb_replies[0]['error']['code'] == 'method_not_found'

            # Full 8 KiB UTF-8 steer text delivered unchanged on Vibe.
            vibe_steer_file.write_text('é' * 4096)
            vwide = json.loads(h.call('steer', 'vibemgd', vsid, '--now',
                                      '--file', str(vibe_steer_file), '--request-id', 'vibe-utf8-8k', '--json').stdout)
            assert vwide['state'] == 'accepted'
            last_vsteer = [m for m in h.vibe_messages()[before_vibe:] if m.get('method') == 'turn/steer'][-1]
            assert last_vsteer['params']['message'][0]['text'] == 'é' * 4096

            h.terminate(worker='vibemgd')
            vhist = json.loads(h.call('session', 'status', 'vibemgd', '--json').stdout)
            assert vhist['state'] == 'interrupted' and vhist['exit_code'] == 143 and vhist['route'] == 'vibe-app-server'
            before_late = len([m for m in h.vibe_messages() if m.get('method') == 'turn/steer'])
            h.call('steer', 'vibemgd', vsid, '--now', '--file', str(vibe_steer_file),
                   '--request-id', 'vibe-late', '--json', code=2)
            assert len([m for m in h.vibe_messages() if m.get('method') == 'turn/steer']) == before_late
            print('ok managed Vibe live steer, capabilities, privacy, callback refusal and idempotency', flush=True)

            # 6b. Managed Vibe check-in: acknowledgement, then a visible and distinct reply.
            before_ci = len(h.vibe_messages())
            h.start_worker('vibemgd', mode='hold', mode_env='FAKE_VIBE_MODE',
                           extra={'FAKE_VIBE_STEER_MODE': 'accept_reply'})
            vci = json.loads(h.call('check-in', 'vibemgd', '--request-id', 'ci-vibe-01',
                                     '--wait', '5', '--json').stdout)
            assert vci['state'] == 'active' and vci['route'] == 'vibe-app-server'
            assert vci['session_id'].startswith('sess-') and vci['effective'] == 'Unknown'
            assert vci['checkin'] == {'request_id': 'ci-vibe-01', 'state': 'accepted'}
            assert vci['reply']['state'] == 'observed'
            assert 'vibe check-in reply' in vci['reply']['text']
            # Ack and reply are distinct records in the existing output stream.
            vci_out = json.loads(h.call('session', 'output', 'vibemgd', '--json').stdout)
            ack_recs = [r for r in vci_out['records'] if r['kind'] == 'steer' and r['data'].get('state') == 'accepted']
            assert ack_recs and vci['reply']['cursor'] > ack_recs[-1]['cursor']
            reply_recs = [r for r in vci_out['records'] if r['kind'] == 'agent_message' and r['cursor'] > ack_recs[-1]['cursor']]
            # The displayed reply is the single correlated line of those records.
            assert ''.join(r['data']['delta'] for r in reply_recs).split('\n', 1)[0] == vci['reply']['text']
            ci_msgs = [m for m in h.vibe_messages()[before_ci:] if m.get('method') == 'turn/steer']
            assert len(ci_msgs) == 1 and 'one short line' in ci_msgs[0]['params']['message'][0]['text']
            # Text mode labels acknowledgement and reply separately with a copyable follow command.
            ci_text = h.call('check-in', 'vibemgd', '--request-id', 'ci-vibe-02', '--wait', '5').stdout
            assert 'channel acknowledgement' in ci_text and 'reply: observed' in ci_text
            assert 'follow: unio session output vibemgd --after' in ci_text
            # No visible reply within a bounded wait stays honestly Unknown, never fabricated.
            h.terminate(worker='vibemgd')
            h.start_worker('vibemgd', mode='hold', mode_env='FAKE_VIBE_MODE')
            noreply = json.loads(h.call('check-in', 'vibemgd', '--request-id', 'ci-vibe-none',
                                        '--wait', '1', '--json').stdout)
            assert noreply['checkin']['state'] == 'accepted'
            assert noreply['reply']['state'] == 'unknown' and 'text' not in noreply['reply']
            assert noreply['follow'].startswith('unio session output vibemgd --after ')
            # A finished session cannot receive live check-in input; nothing is queued or sent.
            h.terminate(worker='vibemgd')
            steers_done = len([m for m in h.vibe_messages() if m.get('method') == 'turn/steer'])
            done_ci = json.loads(h.call('check-in', 'vibemgd', '--json', code=2).stdout)
            assert done_ci['state'] == 'interrupted'
            assert done_ci['checkin'] == {'request_id': None, 'state': 'unsupported'}
            assert 'cannot receive live input' in done_ci['note']
            assert len([m for m in h.vibe_messages() if m.get('method') == 'turn/steer']) == steers_done
            print('ok managed Vibe check-in ack then visible reply, honest Unknown, finished refusal', flush=True)

            # Vibe observed exits: clean completion, limit stopReason, failed turn, crash exit, premature silent zero.
            for mode, code, expected_state in (
                ('success', 0, 'completed'),
                ('limit', 1, 'failed'),
                ('failed', 1, 'failed'),
                ('exit', 7, 'failed'),
                ('silent_zero', 1, 'failed'),
            ):
                h.start_worker('vibemgd', mode=mode, mode_env='FAKE_VIBE_MODE')
                h.finish(code, worker='vibemgd')
                st = json.loads(h.call('session', 'status', 'vibemgd', '--json').stdout)
                assert st['state'] == expected_state and st['exit_code'] == code and st['route'] == 'vibe-app-server', (mode, st)
            print('ok Vibe observed exits and indeterminate exit preserved', flush=True)

            # Vibe wrong-turn, unsupported method, uncorrelated RPC ID and non-accepted ack handling without replay.
            for steer_mode, expected_state in (
                ('stale_turn', 'rejected'),
                ('method_not_found', 'rejected'),
                ('wrong_id', 'uncertain'),
                ('bad_ack', 'uncertain'),
            ):
                h.start_worker('vibemgd', mode='hold', mode_env='FAKE_VIBE_MODE',
                               extra={'FAKE_VIBE_STEER_MODE': steer_mode})
                vsid = json.loads(h.call('session', 'status', 'vibemgd', '--json').stdout)['session_id']
                before = len([m for m in h.vibe_messages() if m.get('method') == 'turn/steer'])
                for _ in range(2):
                    res = json.loads(h.call('steer', 'vibemgd', vsid, '--now',
                                            '--file', str(reject_file), '--request-id', 'vibe-' + steer_mode,
                                            '--json', code=2).stdout)
                    assert res['state'] == expected_state, (steer_mode, res)
                assert len([m for m in h.vibe_messages() if m.get('method') == 'turn/steer']) == before + 1
                h.terminate(worker='vibemgd')
            print('ok Vibe wrong-turn, unsupported method, uncorrelated ID and bad ack handled without replay', flush=True)


        finally:
            if h.process is not None and h.process.poll() is None:
                h.process.terminate()
                h.process.communicate(timeout=25)


if __name__ == '__main__':
    main()

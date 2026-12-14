#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Owned native managed app-server Source (Codex and opt-in Vibe) and control client."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
import uuid

LEVELS = ('low', 'medium', 'high', 'xhigh')
VIBE_LEVELS = ('off', 'low', 'medium', 'high', 'xhigh', 'max')
BACKENDS = ('codex', 'vibe')
ROUTE_FOR_BACKEND = {'codex': 'codex-app-server', 'vibe': 'vibe-app-server'}
ROUTE_LEVELS = {'codex-app-server': LEVELS, 'vibe-app-server': VIBE_LEVELS}
ROUTE_CAPABILITIES = {
    'codex-app-server': ('status', 'output', 'steer_now', 'worker_effort'),
    'vibe-app-server': ('status', 'output', 'steer_now'),
}
VIBE_MISTRAL_HOSTS = frozenset({'api.mistral.ai', 'api.eu.mistral.ai', 'api.us.mistral.ai'})
VIBE_CREDENTIAL_KINDS = frozenset({'process_env', 'vibe_home_env_file', 'os_keyring', 'cli_oidc'})
VIBE_CREDENTIAL_STATES = frozenset({'in_use', 'available', 'unavailable'})
VIBE_REJECT_CODES = frozenset({
    'invalid_request', 'invalid_params', 'not_initialized', 'not_found',
    'conflict', 'stale_turn', 'not_steerable', 'unauthorized', 'forbidden',
    'method_not_found', 'not_implemented',
})
VIBE_TURN_STATUSES = frozenset({'in_progress', 'completed', 'failed', 'interrupted'})
VIBE_STOP_REASONS = frozenset({'limit', 'length'})
VIBE_MAX_ENTRIES = 512
BOUND = 16384
MAX_STEER_TEXT = 8192
CHECKIN_TEXT = ('Operator live check-in: reply with one short line describing what you '
                'are doing right now, beginning with the token {marker} so the reply can '
                'be matched to this check-in. Do not start new work, do not change your '
                'plan, and do not treat this as a new task.\n')
CHECKIN_WAIT_MAX = 300
CHECKIN_TAIL_MAX = 100
CHECKIN_ACTIVITY_BOUND = 512
WIRE_BOUND = 65536
ARCHIVE_BOUND = 16 * 1024 * 1024
RECORD_BOUND = 65536
PAGE_BOUND = 1024 * 1024
LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')

class Refusal(Exception):
    pass


class RPCRejected(Refusal):
    pass


class Cancelled(Exception):
    pass


def safe_path(path):
    path = Path(path).absolute()
    for part in [*reversed(path.parents), path]:
        if part.is_symlink():
            raise Refusal('unsafe path')
    return path


def read_private(path, private=True):
    safe_path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid()
                or st.st_size > BOUND or (private and st.st_mode & 0o077)):
            raise Refusal('unsafe metadata')
        data = os.read(fd, BOUND + 1)
        if len(data) > BOUND:
            raise Refusal('metadata bound exceeded')
        doc = json.loads(data)
        if not isinstance(doc, dict):
            raise Refusal('invalid metadata shape')
        return doc, (st.st_dev, st.st_ino)
    finally:
        os.close(fd)


def sessions_dir(root):
    path = safe_path(Path(root) / 'coord/sessions')
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def parse_session_record(line, last):
    """One archive line: the next cursor of a supported kind with a dict
    payload. Anything else -- oversized, unterminated, unparseable,
    unsupported or unordered -- is corruption, never skipped."""
    if len(line) > RECORD_BOUND or not line.endswith(b'\n'):
        raise ValueError('unterminated or oversized record')
    rec = json.loads(line)
    cur = rec.get('cursor') if isinstance(rec, dict) else None
    if (type(cur) is not int or cur != last + 1
            or rec.get('kind') not in ('agent_message', 'command_output', 'lifecycle', 'steer', 'archive_limit')
            or not isinstance(rec.get('data'), dict)
            or (rec['kind'] in ('agent_message', 'command_output')
                and not isinstance(rec['data'].get('delta'), str))):
        raise ValueError('unsupported or unordered record')
    return rec


def read_session_output(path, after=0, limit=100):
    safe_path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
                or st.st_uid != os.getuid() or st.st_mode & 0o077):
            raise Refusal('unsafe output file')
        records, last, size, page = [], 0, 0, 0
        gap, truncated = False, st.st_size > ARCHIVE_BOUND
        page_full = False
        with os.fdopen(fd, 'rb') as stream:
            fd = None
            while size < ARCHIVE_BOUND:
                line = stream.readline(min(RECORD_BOUND + 1, ARCHIVE_BOUND - size))
                if not line:
                    break
                size += len(line)
                # Stop at the first unknown byte range. Never skip corruption.
                try:
                    rec = parse_session_record(line, last)
                except (ValueError, UnicodeError, RecursionError):
                    gap = truncated = True
                    break
                cur = rec['cursor']
                last = cur
                if rec['kind'] == 'archive_limit':
                    gap = truncated = True
                if cur > after:
                    if not page_full and len(records) < limit and page + len(line) <= PAGE_BOUND:
                        records.append(rec)
                        page += len(line)
                    else:
                        page_full = truncated = True
        gap |= after > last
        return records, records[-1]['cursor'] if records else after, last, truncated, gap
    finally:
        if fd is not None:
            os.close(fd)


def process_stamp(pid):
    return Path('/proc', str(pid), 'stat').read_text().rsplit(')', 1)[1].split()[19]


def identity(doc):
    root = safe_path(doc['project'])
    for key in ('worker', 'task'):
        if not isinstance(doc[key], str) or not LABEL.fullmatch(doc[key]):
            raise Refusal('invalid native label')
    slot = safe_path(doc['slot'])
    if slot.parent.parent != root / 'coord/.locks/work-policy-slots':
        raise Refusal('slot outside native admission')
    meta, inode = read_private(slot)
    if list(inode) != doc['slot_inode'] or any(meta.get(k) != doc[k] for k in ('worker', 'task')) or meta.get('kind') != 'run':
        raise Refusal('stale native slot')
    holder = doc['holder']
    if process_stamp(holder) != doc['holder_stamp']:
        raise Refusal('stale admission holder')
    owned = False
    for path in Path('/proc', str(holder), 'fd').iterdir():
        try:
            st = path.stat()
            owned |= (st.st_dev, st.st_ino) == inode
        except OSError:
            pass
    if not owned:
        raise Refusal('holder does not own slot')
    fd = os.open(slot, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        raise Refusal('native slot is not locked')
    finally:
        os.close(fd)


def endpoint(root, worker):
    if not LABEL.fullmatch(worker):
        raise Refusal('invalid worker')
    return safe_path(Path(root) / 'coord/.locks' / ('codex-worker-' + worker + '.json'))


def validate_vibe_provider_auth(result):
    """Require a typed first-party Mistral provider with active CLI OIDC."""
    if not isinstance(result, dict):
        raise Refusal('invalid providerAuth/read response')
    auth = result.get('auth')
    if not isinstance(auth, dict):
        raise Refusal('missing Vibe provider auth snapshot')
    if (auth.get('providerName') != 'mistral'
            or auth.get('authKind') != 'api_key'
            or auth.get('apiKeyEnvVar') != 'MISTRAL_API_KEY'):
        raise Refusal('Vibe first-party Mistral subscription source required')
    api_base = auth.get('apiBase')
    if not isinstance(api_base, str) or not api_base:
        raise Refusal('Vibe first-party Mistral API base required')
    try:
        parsed = urlsplit(api_base)
        port = parsed.port
    except ValueError:
        raise Refusal('invalid Vibe API base')
    host = (parsed.hostname or '').rstrip('.').lower()
    if (parsed.scheme != 'https' or parsed.username is not None or parsed.password is not None
            or port is not None or parsed.query or parsed.fragment
            or host not in VIBE_MISTRAL_HOSTS):
        raise Refusal('Vibe first-party Mistral API host required')
    sources = auth.get('sources')
    if not isinstance(sources, list) or not sources:
        raise Refusal('Vibe CLI OIDC credential required')
    in_use = []
    for source in sources:
        if (not isinstance(source, dict)
                or source.get('kind') not in VIBE_CREDENTIAL_KINDS
                or source.get('state') not in VIBE_CREDENTIAL_STATES):
            raise Refusal('invalid Vibe credential source snapshot')
        if source['state'] == 'unavailable':
            raise Refusal('Vibe credential source unavailable')
        if source['state'] == 'in_use':
            in_use.append(source['kind'])
    if in_use != ['cli_oidc']:
        raise Refusal('Vibe active CLI OIDC subscription required')


class TextCursor:
    """Bounded cursor tracking character length and incremental UTF-8 SHA-256."""

    def __init__(self, initial=''):
        self.length = 0
        self._hash = self._sha256()
        if initial:
            self.append(initial)

    @staticmethod
    def _sha256(value=''):
        return hashlib.sha256(value.encode('utf-8'))

    def hexdigest(self):
        return self._hash.hexdigest()

    def append(self, value):
        if value:
            self._hash.update(value.encode('utf-8'))
            self.length += len(value)
        return value

    def replace(self, value):
        if self.length == 0:
            return self.append(value)
        if len(value) >= self.length:
            prefix = value[:self.length]
            if self._sha256(prefix).digest() == self._hash.digest():
                suffix = value[self.length:]
                return self.append(suffix)
        self.length = len(value)
        self._hash = self._sha256(value)
        return ''


class Server:
    def __init__(self, args):
        self.args = args
        self.backend = getattr(args, 'backend', 'codex')
        if self.backend not in ROUTE_FOR_BACKEND:
            raise Refusal('unsupported backend')
        self.route = ROUTE_FOR_BACKEND[self.backend]
        self.capabilities = list(ROUTE_CAPABILITIES[self.route])
        self.binary = getattr(args, 'binary', None) or ('vibe-app-server' if self.backend == 'vibe' else 'codex')
        self.child = None
        self.listener = None
        self.directory = None
        self.manifest = None
        self.manifest_fd = None
        self.manifest_inode = None
        self.buffer = b''
        self.counter = 0
        self.done = None
        self.thread = None
        self.turn = None
        self.requested = args.effort
        self.configured = None
        self.pending = False
        self.supported = []
        self.stop_code = None
        self.doc = None
        self.session_id = None
        self.sessions_directory = None
        self.output_fd = None
        self.output_cursor = 0
        self.steer_history = {}
        self.output_bytes = 0
        self.archive_limited = False
        self.vibe_entries = {}
        self.vibe_completed_turns = {}

    def stop(self, number, frame):
        # Native supervision and timeout can both forward cancellation. A
        # second exception while unwinding can interrupt entry into close().
        if self.stop_code is not None:
            return
        self.stop_code = 128 + number
        raise Cancelled('interrupted')

    def send(self, data):
        self.child.stdin.write((json.dumps(data) + '\n').encode())
        self.child.stdin.flush()

    def write_meta(self, state=None, exit_code=None):
        if not self.sessions_directory or not self.session_id or not self.doc:
            return
        if state is None:
            state = 'active' if self.done is None else ('completed' if self.done == 0 else ('interrupted' if self.done in (130, 143) else 'failed'))
        if exit_code is None:
            exit_code = self.done
        meta = {
            'session_id': self.session_id,
            'worker': self.doc['worker'],
            'task': self.doc['task'],
            'route': self.route,
            'capabilities': list(self.capabilities),
            'model': self.args.model,
            'requested': self.requested,
            'configured': self.configured,
            'effective': 'Unknown',
            'state': state,
            'exit_code': exit_code,
            'output_cursor': self.output_cursor
        }
        tmp_meta = self.sessions_directory / f".tmp-{self.session_id}.json"
        fd = os.open(tmp_meta, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(meta, f)
        tmp_meta.replace(self.sessions_directory / f"{self.session_id}.json")

        latest = {
            'session_id': self.session_id,
            'worker': self.doc['worker'],
            'task': self.doc['task'],
            'active': (state == 'active'),
            'exit_code': exit_code
        }
        tmp_latest = self.sessions_directory / f".tmp-latest-{self.doc['worker']}.json"
        fd = os.open(tmp_latest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(latest, f)
        tmp_latest.replace(self.sessions_directory / f"latest-{self.doc['worker']}.json")

    def record_output(self, kind, data):
        if self.output_fd is None:
            return
        if self.archive_limited:
            return
        rec = {'cursor': self.output_cursor + 1, 'kind': kind, 'data': data,
               'timestamp': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
        line = (json.dumps(rec, ensure_ascii=False) + '\n').encode('utf-8')
        if len(line) > RECORD_BOUND or self.output_bytes + len(line) > ARCHIVE_BOUND - 1024:
            self.archive_limited = True
            rec['kind'], rec['data'] = 'archive_limit', {'history': 'truncated; subsequent output Unknown'}
            line = (json.dumps(rec) + '\n').encode()
        # A recorder failure must not change the provider's observed outcome.
        try:
            view = memoryview(line)
            while view:
                written = os.write(self.output_fd, view)
                if not written:
                    raise OSError('short archive write')
                view = view[written:]
            self.output_cursor += 1
            self.output_bytes += len(line)
            self.write_meta()
        except OSError:
            self.archive_limited = True

    def _emit_delta(self, kind, delta):
        if isinstance(delta, str) and delta:
            print(delta, end='', flush=True)
            self.record_output(kind, {'delta': delta})

    def _vibe_turn_completion(self, turn):
        status = turn.get('status')
        stop_reason = turn.get('stopReason')
        clean_completed = (
            status == 'completed'
            and stop_reason is None
            and turn.get('rejectReason') is None
            and turn.get('skipReason') is None
            and turn.get('error') is None
        )
        if clean_completed:
            code = 0
        elif status == 'interrupted':
            code = 130
        else:
            code = 1
        data = {'event': 'turn_completed', 'status': status if isinstance(status, str) else 'unknown'}
        if stop_reason in VIBE_STOP_REASONS:
            data['stop_reason'] = stop_reason
        return code, data

    def _vibe_event(self, method, p):
        if not method or self.thread is None or p.get('sessionId') != self.thread:
            return

        def parse_index(raw):
            if raw and len(raw) <= 6 and raw.isascii() and raw.isdigit():
                return int(raw)
            return None

        def track_entry(entry_id, record):
            if entry_id not in self.vibe_entries and len(self.vibe_entries) >= VIBE_MAX_ENTRIES:
                self.vibe_entries.pop(next(iter(self.vibe_entries)))
            self.vibe_entries[entry_id] = record

        if method == 'session/snapshot':
            state = p.get('state')
            session = state.get('session') if isinstance(state, dict) else None
            if isinstance(session, dict) and session.get('id') == self.thread:
                effort = session.get('reasoningEffort')
                if effort in VIBE_LEVELS and effort != self.configured:
                    self.configured = effort
                    self.write_meta()
        elif method == 'session/updated':
            patch = p.get('patch')
            if isinstance(patch, list):
                for op in patch:
                    if (isinstance(op, dict) and op.get('op') in ('add', 'replace')
                            and op.get('path') == '/reasoningEffort'
                            and op.get('value') in VIBE_LEVELS):
                        self.configured = op['value']
                        self.write_meta()
        elif method == 'history/entryAdded':
            entry = p.get('entry')
            if not isinstance(entry, dict):
                return
            entry_id = entry.get('id')
            if not isinstance(entry_id, str) or not entry_id:
                return
            if entry.get('type') == 'message' and entry.get('role') == 'assistant':
                texts = {}
                content = entry.get('content')
                if isinstance(content, list):
                    for idx, block in enumerate(content):
                        if (isinstance(block, dict) and block.get('type') == 'text'
                                and isinstance(block.get('text'), str)):
                            if len(texts) >= 128:
                                break
                            texts[idx] = TextCursor(block['text'])
                            self._emit_delta('agent_message', block['text'])
                if entry.get('generationStatus') != 'completed':
                    track_entry(entry_id, {'kind': 'agent_message', 'texts': texts})
            elif entry.get('type') == 'effect':
                state = entry.get('state')
                output = state.get('outputText') if isinstance(state, dict) and isinstance(state.get('outputText'), str) else ''
                if output:
                    self._emit_delta('command_output', output)
                if entry.get('generationStatus') != 'completed':
                    track_entry(entry_id, {'kind': 'command_output', 'output': TextCursor(output)})
        elif method == 'history/entryUpdated':
            entry_id = p.get('entryId')
            patch = p.get('patch')
            tracked = self.vibe_entries.get(entry_id) if isinstance(entry_id, str) else None
            if tracked is None or not isinstance(patch, list):
                return
            for op in patch:
                if not isinstance(op, dict):
                    continue
                kind_op, path, value = op.get('op'), op.get('path'), op.get('value')
                if not isinstance(path, str):
                    continue
                if tracked['kind'] == 'agent_message':
                    if path.startswith('/content/') and path.endswith('/text'):
                        idx = parse_index(path[len('/content/'):-len('/text')])
                        if idx is not None and isinstance(value, str) and kind_op in ('append', 'add', 'replace'):
                            cursor = tracked['texts'].get(idx)
                            if cursor is None:
                                if len(tracked['texts']) >= 128:
                                    continue
                                cursor = TextCursor()
                                tracked['texts'][idx] = cursor
                            delta = cursor.append(value) if kind_op == 'append' else cursor.replace(value)
                            self._emit_delta('agent_message', delta)
                    elif path.startswith('/content/') and path.count('/') == 2 and kind_op in ('add', 'replace'):
                        idx_raw = path[len('/content/'):]
                        if isinstance(value, dict) and value.get('type') == 'text' and isinstance(value.get('text'), str):
                            idx = (max(tracked['texts'], default=-1) + 1) if idx_raw == '-' else parse_index(idx_raw)
                            if idx is not None and (idx in tracked['texts'] or len(tracked['texts']) < 128):
                                text = value['text']
                                tracked['texts'][idx] = TextCursor(text)
                                self._emit_delta('agent_message', text)
                elif tracked['kind'] == 'command_output':
                    if path == '/state/outputText' and isinstance(value, str):
                        if kind_op == 'append':
                            self._emit_delta('command_output', tracked['output'].append(value))
                        elif kind_op in ('add', 'replace'):
                            self._emit_delta('command_output', tracked['output'].replace(value))
                    elif path == '/state' and kind_op in ('add', 'replace') and isinstance(value, dict):
                        text = value.get('outputText')
                        if isinstance(text, str):
                            self._emit_delta('command_output', tracked['output'].replace(text))
                if path == '/generationStatus' and kind_op in ('add', 'replace') and value == 'completed':
                    self.vibe_entries.pop(entry_id, None)
                    break
        elif method == 'turn/completed':
            turn = p.get('turn')
            if not isinstance(turn, dict):
                return
            if turn.get('sessionId') not in (None, self.thread):
                return
            if turn.get('status') == 'in_progress':
                return
            turn_id = turn.get('id')
            code, data = self._vibe_turn_completion(turn)
            if self.turn is None:
                if isinstance(turn_id, str) and turn_id and len(self.vibe_completed_turns) < 16:
                    self.vibe_completed_turns[turn_id] = (code, data)
            elif turn_id == self.turn:
                self.done = code
                self.record_output('lifecycle', data)

    def event(self, msg):
        method, p = msg.get('method'), msg.get('params', {})
        if 'id' in msg and method:
            # Noninteractive Source never auto-approves requests from provider.
            if self.backend == 'vibe':
                self.send({'jsonrpc': '2.0', 'id': msg['id'],
                           'error': {'code': 'method_not_found', 'message': 'Noninteractive Source request unsupported'}})
            else:
                self.send({'id': msg['id'], 'error': {'code': -32601, 'message': 'Noninteractive Source request unsupported'}})
            return
        if self.backend == 'vibe':
            self._vibe_event(method, p)
            return
        if p.get('threadId') != self.thread:
            return
        if method == 'thread/settings/updated':
            effort = p.get('threadSettings', {}).get('effort')
            if effort in LEVELS:
                self.configured = effort
                self.write_meta()
        if method in ('item/agentMessage/delta', 'item/commandExecution/outputDelta'):
            delta = p.get('delta')
            if isinstance(delta, str):
                print(delta, end='', flush=True)
                kind = 'agent_message' if method == 'item/agentMessage/delta' else 'command_output'
                self.record_output(kind, {'delta': delta})
        if method == 'turn/completed':
            turn = p.get('turn', {})
            if self.turn is None or turn.get('id') == self.turn:
                self.done = {'completed': 0, 'failed': 1, 'interrupted': 130}.get(turn.get('status'), 1)
                self.record_output('lifecycle', {'event': 'turn_completed', 'status': turn.get('status')})

    def message(self, deadline):
        while b'\n' not in self.buffer:
            if time.monotonic() >= deadline:
                raise Refusal('provider RPC timeout')
            ready, _, _ = select.select([self.child.stdout], [], [], min(.2, max(0, deadline-time.monotonic())))
            if not ready:
                continue
            data = os.read(self.child.stdout.fileno(), 65536)
            if not data:
                exit_deadline = min(deadline, time.monotonic() + .2)
                while True:
                    info = os.waitid(os.P_PID, self.child.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
                    if info is not None or time.monotonic() >= exit_deadline:
                        break
                    time.sleep(.01)
                code = (info.si_status if info.si_code == os.CLD_EXITED else -info.si_status) if info else 2
                self.done = code if code > 0 else (128-code if code < 0 else 1)
                raise Refusal('provider exited')
            self.buffer += data
            if len(self.buffer) > 2 * 1024 * 1024:
                raise Refusal('provider message bound exceeded')
        line, self.buffer = self.buffer.split(b'\n', 1)
        msg = json.loads(line)
        if (not isinstance(msg, dict)
                or ('method' in msg and (not isinstance(msg['method'], str)
                                        or not isinstance(msg.get('params', {}), dict)))):
            raise Refusal('invalid provider message')
        return msg

    def rpc(self, method, params):
        self.counter += 1
        if self.backend == 'vibe':
            request_id = f'unio-{self.counter}'
            self.send({'jsonrpc': '2.0', 'id': request_id, 'method': method, 'params': params})
        else:
            request_id = self.counter
            self.send({'id': request_id, 'method': method, 'params': params})
        deadline = time.monotonic() + 8
        while True:
            msg = self.message(deadline)
            if type(msg.get('id')) is type(request_id) and msg.get('id') == request_id and 'method' not in msg:
                if self.backend == 'vibe':
                    if msg.get('jsonrpc') != '2.0' or ('error' in msg and 'result' in msg):
                        raise Refusal('invalid provider response envelope')
                    if 'error' in msg:
                        err = msg['error']
                        if isinstance(err, dict) and err.get('code') in VIBE_REJECT_CODES:
                            raise RPCRejected('provider rejected RPC')
                        raise Refusal('provider RPC error')
                    result = msg.get('result')
                    if not isinstance(result, dict):
                        raise Refusal('invalid provider response result')
                    return result
                if 'error' in msg:
                    raise RPCRejected('provider rejected RPC')
                return msg.get('result', {})
            self.event(msg)

    def _steer_turn(self, text):
        if self.backend == 'vibe':
            ack = self.rpc('turn/steer', {
                'sessionId': self.thread, 'expectedTurnId': self.turn,
                'message': [{'type': 'text', 'text': text}]
            })
            if (not isinstance(ack, dict) or ack.get('accepted') is not True
                    or ('lastEventId' in ack and (type(ack['lastEventId']) is not int or ack['lastEventId'] < 0))):
                raise Refusal('unverified steering acknowledgement')
            return
        ack = self.rpc('turn/steer', {
            'threadId': self.thread, 'expectedTurnId': self.turn,
            'input': [{'type': 'text', 'text': text}]
        })
        if not isinstance(ack, dict) or ack.get('turnId') != self.turn:
            raise Refusal('unverified steering acknowledgement')

    def view(self, state='observed'):
        return {'worker': self.doc['worker'], 'task': self.doc['task'],
                'route': self.route, 'model': self.args.model,
                'requested': self.requested, 'configured': self.configured,
                'pending_next_turn': self.pending, 'effective': 'Unknown',
                'supported': self.supported, 'state': state}

    def control(self):
        conn, _ = self.listener.accept()
        with conn:
            conn.settimeout(2)
            is_steer = False
            steer_req_id = None
            try:
                data = b''
                while b'\n' not in data:
                    chunk = conn.recv(WIRE_BOUND + 1 - len(data))
                    if not chunk or len(data) + len(chunk) > WIRE_BOUND:
                        raise Refusal('invalid request bounds')
                    data += chunk
                if data.count(b'\n') != 1 or not data.endswith(b'\n'):
                    raise Refusal('invalid request framing')
                req = json.loads(data)
                if not isinstance(req, dict) or set(req) not in ({'nonce'}, {'nonce', 'effort'}, {'nonce', 'steer'}):
                    raise Refusal('forbidden settings')
                current, inode = read_private(self.manifest)
                if current != self.doc or inode != self.manifest_inode or req['nonce'] != self.doc['nonce']:
                    raise Refusal('stale or replaced channel')
                identity(self.doc)
                if 'steer' in req:
                    is_steer = True
                    steer = req['steer']
                    if not isinstance(steer, dict) or set(steer) != {'request_id', 'text'}:
                        raise Refusal('invalid steer parameters')
                    steer_req_id = steer['request_id']
                    if not isinstance(steer_req_id, str) or not LABEL.fullmatch(steer_req_id):
                        raise Refusal('invalid request id')
                    text = steer['text']
                    if not isinstance(text, str) or not text or len(text.encode('utf-8')) > MAX_STEER_TEXT:
                        raise Refusal('invalid steer text')
                    text_sha = hashlib.sha256(text.encode('utf-8')).hexdigest()
                    if steer_req_id in self.steer_history:
                        prev = self.steer_history[steer_req_id]
                        if prev['sha256'] != text_sha:
                            raise Refusal('changed content for request id')
                        result = prev['result']
                    else:
                        if self.turn is None or self.done is not None:
                            raise Refusal('turn already finished')
                        result = {'session_id': self.session_id, 'worker': self.doc['worker'],
                                  'task': self.doc['task'], 'request_id': steer_req_id, 'state': 'uncertain'}
                        self.steer_history[steer_req_id] = {'sha256': text_sha, 'result': result}
                        # Cache before any effect; refuse if bounded history cannot store intent.
                        if self.archive_limited:
                            result['state'] = 'rejected'
                            raise Refusal('steering history unavailable')
                        try:
                            self.record_output('steer', {'request_id': steer_req_id, 'sha256': text_sha, 'state': 'intent'})
                            if self.archive_limited:
                                raise Refusal('steering history unavailable')
                            os.fsync(self.output_fd)
                        except (Refusal, OSError):
                            result['state'] = 'rejected'
                            raise
                        try:
                            self._steer_turn(text)
                        except RPCRejected:
                            result['state'] = 'rejected'
                        except (Refusal, OSError, ValueError, TypeError, KeyError):
                            pass  # Delivery may have occurred; never replay this ID.
                        else:
                            result['state'] = 'accepted'
                        try:
                            self.record_output('steer', {'request_id': steer_req_id, 'state': result['state']})
                        except OSError:
                            pass  # An acknowledged delivery stays acknowledged.

                else:
                    if self.backend == 'vibe':
                        if 'effort' in req:
                            raise Refusal('unsupported effort')
                        result = self.view('unsupported')
                    else:
                        state = 'observed'
                        if 'effort' in req:
                            effort = req['effort']
                            if effort not in self.supported:
                                raise Refusal('unsupported effort')
                            if self.done is not None:
                                raise Refusal('turn already finished')
                            self.requested = effort
                            self.rpc('thread/settings/update', {'threadId': self.thread, 'effort': effort})
                            self.pending = True
                            # Empty response is only RPC success; readback establishes configuration.
                            state = 'unverified'
                        try:
                            thread = self.rpc('thread/read', {'threadId': self.thread, 'includeTurns': False}).get('thread', {})
                            if thread.get('reasoningEffort') in LEVELS:
                                self.configured = thread['reasoningEffort']
                                self.write_meta()
                        except Refusal:
                            if self.done is not None:
                                raise
                        if 'effort' in req and self.configured == req['effort']:
                            state = 'acknowledged'
                        result = self.view(state)
            except (Refusal, OSError, ValueError, KeyError, TypeError, RecursionError):
                if is_steer:
                    result = {
                        'session_id': self.session_id if self.session_id else 'unknown',
                        'worker': self.doc['worker'] if self.doc else 'unknown',
                        'task': self.doc['task'] if self.doc else 'unknown',
                        'request_id': steer_req_id if steer_req_id else 'unknown',
                        'state': 'rejected'
                    }
                else:
                    result = self.view('rejected')
            if is_steer:
                receipt = dict(result, recorded_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
                print('unio session receipt: ' + json.dumps(receipt), file=sys.stderr, flush=True)
            else:
                cli_name = 'Vibe app-server' if self.backend == 'vibe' else 'Codex app-server'
                receipt = dict(result, recorded_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                               cli=cli_name, cli_version='Unknown', effective_model='Unknown')
                print('unio worker-effort receipt: ' + json.dumps(receipt), file=sys.stderr, flush=True)
            try:
                conn.sendall((json.dumps(result) + '\n').encode())
            except OSError:
                pass  # Client disappearance cannot cancel the assigned provider turn.

    def _check_provider_env(self, env):
        if self.backend == 'vibe':
            if env.get('MISTRAL_API_KEY'):
                raise Refusal('subscription Source refuses API-key environment')
            return
        if env.get('OPENAI_API_KEY') or env.get('CODEX_API_KEY'):
            raise Refusal('subscription Source refuses API-key environment')

    def _start_codex(self, prompt_text):
        self.child = subprocess.Popen([self.binary, 'app-server', '--listen', 'stdio://'],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      start_new_session=True)
        self.rpc('initialize', {'clientInfo': {'name': 'unio-managed-source', 'version': '1'},
                                'capabilities': {'experimentalApi': True}})
        self.send({'method': 'initialized', 'params': {}})
        account = self.rpc('account/read', {'refreshToken': False}).get('account')
        if not isinstance(account, dict) or account.get('type') != 'chatgpt':
            raise Refusal('ChatGPT subscription login required')
        cursor = None
        for _ in range(16):
            catalog = self.rpc('model/list', {'cursor': cursor, 'limit': 100})
            for model in catalog.get('data', []):
                if model.get('model') == self.args.model or model.get('id') == self.args.model:
                    self.supported = list(dict.fromkeys(x['reasoningEffort'] for x in model.get('supportedReasoningEfforts', [])
                                      if x.get('reasoningEffort') in LEVELS))
            cursor = catalog.get('nextCursor')
            if self.supported or not cursor:
                break
        if self.args.effort not in self.supported:
            raise Refusal('initial effort unsupported by model catalog')
        startup = {'model': self.args.model, 'modelProvider': 'openai', 'cwd': str(Path.cwd()),
                   'allowProviderModelFallback': False, 'experimentalRawEvents': False}
        # Omission inherits CLI permissions; only explicit startup choices override them.
        if self.args.sandbox is not None:
            startup['sandbox'] = self.args.sandbox
        if self.args.approval_policy is not None:
            startup['approvalPolicy'] = self.args.approval_policy
        started = self.rpc('thread/start', startup)
        self.thread = started['thread']['id']
        configured = started['thread'].get('reasoningEffort')
        self.configured = configured if configured in LEVELS else None
        turn = self.rpc('turn/start', {'threadId': self.thread, 'effort': self.args.effort,
                                     'input': [{'type': 'text', 'text': prompt_text}]})
        self.turn = turn['turn']['id']
        self.record_output('lifecycle', {'event': 'turn_started', 'model': self.args.model, 'effort': self.args.effort})

    def _start_vibe(self, prompt_text):
        self.child = subprocess.Popen([self.binary],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      start_new_session=True)
        init = self.rpc('initialize', {
            'clientInfo': {
                'name': 'unio-managed-source',
                'version': '1',
                'entrypoint': 'programmatic',
            },
            'capabilities': {},
        })
        server_info = init.get('serverInfo')
        if (not isinstance(server_info, dict)
                or server_info.get('name') != 'vibe-app-server'
                or not isinstance(server_info.get('version'), str)
                or not server_info['version']):
            raise Refusal('invalid Vibe app-server initialize response')
        self.send({'jsonrpc': '2.0', 'method': 'initialized', 'params': {}})
        cwd = str(Path.cwd())
        started = self.rpc('session/start', {
            'agentConfig': {'cwd': cwd, 'headless': True},
            'model': self.args.model,
            'reasoningEffort': self.args.effort,
            'sessionOnly': True,
        })
        state = started.get('state')
        session = state.get('session') if isinstance(state, dict) else None
        if not isinstance(session, dict):
            raise Refusal('invalid Vibe session/start response')
        provider_sid = session.get('id')
        if not isinstance(provider_sid, str) or not provider_sid:
            raise Refusal('missing Vibe session identity')
        if session.get('cwd') != cwd:
            raise Refusal('Vibe session cwd mismatch')
        if session.get('model') is not None and session.get('model') != self.args.model:
            raise Refusal('Vibe session model mismatch')
        configured = session.get('reasoningEffort')
        if configured is not None:
            if configured not in VIBE_LEVELS or configured != self.args.effort:
                raise Refusal('Vibe session startup effort mismatch')
            self.configured = configured
        else:
            self.configured = None
        self.thread = provider_sid
        self.supported = []
        self.write_meta('active')
        validate_vibe_provider_auth(self.rpc('providerAuth/read', {'sessionId': self.thread}))
        turn_resp = self.rpc('turn/start', {
            'sessionId': self.thread,
            'message': [{'type': 'text', 'text': prompt_text}],
        })
        turn = turn_resp.get('turn')
        if (not isinstance(turn, dict)
                or not isinstance(turn.get('id'), str) or not turn['id']
                or turn.get('sessionId') != self.thread
                or turn.get('status') not in VIBE_TURN_STATUSES):
            raise Refusal('invalid Vibe turn/start response')
        self.turn = turn['id']
        self.record_output('lifecycle', {'event': 'turn_started', 'model': self.args.model, 'effort': self.args.effort})
        early = self.vibe_completed_turns.pop(self.turn, None)
        if early is not None:
            self.done, early_data = early
            self.record_output('lifecycle', early_data)
        elif turn['status'] != 'in_progress':
            self.done, turn_data = self._vibe_turn_completion(turn)
            self.record_output('lifecycle', turn_data)

    def _start_provider(self, prompt_text):
        if self.backend == 'vibe':
            self._start_vibe(prompt_text)
        else:
            self._start_codex(prompt_text)

    def publish_manifest(self):
        payload = json.dumps(self.doc).encode()
        # Refuse overbound serialized metadata before creating anything, so
        # the private BOUND is honored without leaving an oversized artifact.
        if len(payload) > BOUND:
            raise Refusal('metadata bound exceeded')
        # Pin the exclusively created manifest with an open descriptor from
        # creation until shutdown. The descriptor is a lifetime identity: the
        # owned file is this creation file, so an unlinked original can never
        # be recycled into a later false ownership match while the adapter
        # still uses its identity. This is not atomicity against concurrent
        # path swaps; every endpoint reader revalidates the path itself.
        self.manifest_fd = os.open(self.manifest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        view = memoryview(payload)
        while view:
            view = view[os.write(self.manifest_fd, view):]
        st = os.fstat(self.manifest_fd)
        if not stat.S_ISREG(st.st_mode):
            raise Refusal('unsafe manifest')
        self.manifest_inode = (st.st_dev, st.st_ino)
        # Startup validation contract, before the provider launch: the
        # endpoint path must resolve through read_private's bounded private
        # metadata checks to this same pinned creation file.
        if read_private(self.manifest)[1] != self.manifest_inode:
            raise Refusal('replaced manifest')

    def run(self):
        env = os.environ
        root, worker, task, slot, holder = [env.get('UNIO_CODEX_' + k) for k in ('PROJECT', 'WORKER', 'TASK', 'SLOT', 'HOLDER')]
        if not all((root, worker, task, slot, holder)):
            raise Refusal('managed native run required')
        _, inode = read_private(slot)
        self.doc = {'project': root, 'worker': worker, 'task': task, 'slot': slot,
                    'slot_inode': list(inode), 'holder': int(holder), 'holder_stamp': process_stamp(int(holder)),
                    'pid': os.getpid(), 'pid_stamp': process_stamp(os.getpid()), 'nonce': uuid.uuid4().hex}
        identity(self.doc)
        self.session_id = f"sess-{uuid.uuid4().hex[:16]}"
        self.doc['session_id'] = self.session_id
        supervisor = int(env.get('UNIO_CODEX_SUPERVISOR', '0'))
        ancestor = os.getppid()
        while ancestor > 1 and ancestor != supervisor:
            ancestor = int(Path('/proc', str(ancestor), 'stat').read_text().rsplit(')', 1)[1].split()[1])
        if supervisor <= 1 or ancestor != supervisor or Path.cwd() != Path(root) / 'wt' / worker:
            raise Refusal('not owned by native Source supervisor')
        prompt_path = safe_path(env['TASKFILE'])
        if prompt_path != Path(root) / 'coord/reports' / (task + '.prompt.md'):
            raise Refusal('task binding mismatch')
        prompt_fd = os.open(prompt_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(prompt_fd, 'rb') as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1:
                raise Refusal('unsafe task file')
            prompt = f.read(2 * 1024 * 1024 + 1)
        if len(prompt) > 2 * 1024 * 1024:
            raise Refusal('task too large')
        self._check_provider_env(env)
        # Explicitly retain child zombies even if the launcher ignored SIGCHLD.
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        self.directory = Path(tempfile.mkdtemp(prefix='unio-codex-'))
        self.listener = socket.socket(socket.AF_UNIX)
        socket_path = self.directory / 'control.sock'
        directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # Resolve through our own directory fd to honor even a long TMPDIR.
            self.listener.bind(f'/proc/self/fd/{directory_fd}/control.sock')
        finally:
            os.close(directory_fd)
        os.chmod(socket_path, 0o600)
        self.listener.listen(4)
        self.doc['socket'] = str(socket_path)
        self.manifest = endpoint(root, worker)
        self.publish_manifest()
        self.sessions_directory = sessions_dir(root)
        self.output_file = self.sessions_directory / f"{self.session_id}.output.jsonl"
        self.output_fd = os.open(self.output_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        self.doc['session_id'] = self.session_id
        self.write_meta('active')
        self._start_provider(prompt.decode('utf-8'))
        while self.done is None:
            if b'\n' in self.buffer:
                self.event(self.message(time.monotonic() + 8))
                continue
            ready, _, _ = select.select([self.child.stdout, self.listener], [], [], .2)
            if self.child.stdout in ready:
                self.event(self.message(time.monotonic() + 8))
            if self.listener in ready and self.done is None:
                self.control()
        self.record_output('lifecycle', {'event': 'session_completed', 'exit_code': self.done})
        self.write_meta()
        return self.done

    def close(self):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        if self.sessions_directory is not None:
            exit_code = self.stop_code if self.stop_code is not None else (self.done if self.done is not None else 2)
            self.done = exit_code
            state = 'completed' if exit_code == 0 else ('interrupted' if exit_code in (130, 143) else 'failed')
            try:
                self.record_output('lifecycle', {'event': 'session_completed', 'exit_code': exit_code})
            except OSError:
                pass
            try:
                self.write_meta(state, exit_code)
            except OSError:
                pass
        if getattr(self, 'output_fd', None) is not None:
            try:
                os.close(self.output_fd)
            except OSError:
                pass
            self.output_fd = None
        if self.child:
            # Keep the session leader unreaped (including a zombie leader) until
            # every group signal is complete; its PID/PGID cannot be recycled.
            try:
                os.killpg(self.child.pid, signal.SIGTERM)
                deadline = time.monotonic() + .2
                while time.monotonic() < deadline:
                    time.sleep(.01)
                os.killpg(self.child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                self.child.wait()
        if self.listener:
            self.listener.close()
        if self.manifest is not None:
            try:
                path = safe_path(self.manifest)
                if self.manifest_fd is not None:
                    # Ownership identity is the pinned creation descriptor, so
                    # only the genuine file's own name is removed; a replacement
                    # at the same path never matches and always survives.
                    pinned = os.fstat(self.manifest_fd)
                    if read_private(path)[1] != (pinned.st_dev, pinned.st_ino):
                        raise Refusal('replaced manifest')
                elif not self.manifest_inode or read_private(path)[1] != self.manifest_inode:
                    raise Refusal('replaced manifest')
                path.unlink()
            except (OSError, Refusal, ValueError):
                pass
        if self.manifest_fd is not None:
            try:
                os.close(self.manifest_fd)
            except OSError:
                pass
            self.manifest_fd = None
        if self.directory:
            try:
                (self.directory / 'control.sock').unlink()
                self.directory.rmdir()
            except OSError:
                pass


def effort_info_audit(args):
    # Only a fresh native command audit supplies facts. Caller JSON is never evidence.
    alias = args.worker.split('-', 1)[0]
    facts = dict(provenance='static_agents_conf', scope='future_launch', alias=alias,
                 tool='Unknown', requested_effort='Unknown', requested_model='Unknown',
                 reason='static_evidence_unavailable')
    conf_dir = os.environ.get('UNIO_CONF_DIR') or str(Path.home() / '.config' / 'unio')
    project_conf = Path(args.project) / 'coord' / 'agents.conf'
    global_conf = Path(conf_dir) / 'agents.conf'
    if not os.path.lexists(project_conf) and not os.path.lexists(global_conf):
        facts['reason'] = 'missing_agents_conf'
        return facts
    cli = os.environ.get('UNIO_EFFORT_CLI')
    if not cli:
        return facts
    try:
        # doctor uses command_audit's bounded, nonexecuting conservative parser.
        # Spool its bounded output rather than accepting an argv JSON handoff.
        with tempfile.TemporaryFile() as output:
            completed = subprocess.run([cli, 'doctor', '--commands', '--json'],
                                       cwd=args.project, stdout=output,
                                       stderr=subprocess.DEVNULL, timeout=15)
            if completed.returncode or output.tell() > 131072:
                raise ValueError('invalid audit')
            output.seek(0)
            audit = json.loads(output.read(131073))
        keys = {'schema_version', 'source', 'authentication', 'capacity',
                'effective_model', 'effective_effort', 'agents'}
        if (not isinstance(audit, dict) or set(audit) != keys
                or type(audit['schema_version']) is not int or audit['schema_version'] != 1
                or audit['source'] != 'local_static'
                or any(audit[k] != 'Unknown' for k in
                       ('authentication', 'capacity', 'effective_model', 'effective_effort'))
                or not isinstance(audit['agents'], list) or len(audit['agents']) > 128):
            raise ValueError('invalid audit')
        matched = []
        row_keys = {'alias', 'tool', 'requested_model', 'requested_effort', 'transport',
                    'authentication', 'capacity', 'effective_model', 'effective_effort', 'issues'}
        codes = {'command_unknown', 'whole_taskfile_argv', 'legacy_opencode_permission',
                 'transport_unknown', 'selector_unknown', 'effort_ambiguous', 'auto_balance'}
        for row in audit['agents']:
            if (not isinstance(row, dict) or set(row) != row_keys
                    or any(not isinstance(row[k], str) or len(row[k]) > 128
                           for k in row_keys - {'issues'})
                    or row['tool'] not in ('Unknown', 'codex', 'claude', 'opencode', 'grok', 'agy', 'vibe', 'copilot')
                    or row['requested_effort'] not in (*LEVELS, 'Unknown')
                    or not isinstance(row['issues'], list) or len(row['issues']) > len(codes)
                    or any(not isinstance(it, dict) or set(it) != {'code', 'remedy'}
                           or not isinstance(it['code'], str) or it['code'] not in codes
                           or not isinstance(it['remedy'], str) or len(it['remedy']) > 256
                           for it in row['issues'])):
                raise ValueError('invalid audit')
            if row['alias'] == alias:
                matched.append(row)
        if len(matched) > 1:
            raise ValueError('invalid audit')
        if not matched:
            facts['reason'] = 'missing_alias'
            return facts
        row = matched[0]
        facts.update({k: row[k] for k in ('tool', 'requested_model', 'requested_effort')})
        facts['reason'] = None
        if row['requested_effort'] == 'Unknown':
            issues = {it['code'] for it in row['issues']}
            facts['reason'] = next((c for c in ('effort_ambiguous', 'auto_balance',
                                                'command_unknown', 'selector_unknown')
                                    if c in issues), 'unknown_effort')
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.TimeoutExpired):
        facts.update(tool='Unknown', requested_model='Unknown', requested_effort='Unknown',
                     reason='invalid_agents_conf')
    return facts


def effort_info_unsupported_result(args):
    config_facts = effort_info_audit(args)
    return {
        'worker': args.worker,
        'state': 'unsupported',
        'live_control': 'unsupported',
        'channel': 'none',
        'effective': 'Unknown',
        'current_configuration': config_facts,
    }


def effort_info_present(result):
    if result.get('state') != 'unsupported' or 'current_configuration' not in result:
        return ' '.join(f'{k}={v}' for k, v in result.items())
    worker = result.get('worker', '')
    state = result.get('state', 'unsupported')
    live = result.get('live_control', 'unsupported')
    chan = result.get('channel', 'none')
    eff = result.get('effective', 'Unknown')
    cfg = result.get('current_configuration', {})
    effort = cfg.get('requested_effort', 'Unknown')
    reason = cfg.get('reason')
    prov = cfg.get('provenance', 'static_agents_conf')
    scope = cfg.get('scope', 'future_launch')
    line1 = f'worker={worker} state={state} live_control={live} channel={chan} effective={eff}'
    reason_clause = f' reason={reason}' if reason else ''
    line2 = f'current_configuration: effort={effort}{reason_clause} provenance={prov} scope={scope} (model reasoning effort, distinct from coordination tier and review pace)'
    return f'{line1}\n{line2}'


def client(args):
    manifest = endpoint(args.project, args.worker)
    if not os.path.lexists(manifest):
        return effort_info_unsupported_result(args)
    doc, inode = read_private(manifest)
    if doc['project'] != str(Path(args.project).absolute()) or doc['worker'] != args.worker:
        raise Refusal('channel binding mismatch')
    identity(doc)
    if process_stamp(doc['pid']) != doc['pid_stamp']:
        raise Refusal('stale backend')
    path = safe_path(doc['socket'])
    st, parent = path.lstat(), path.parent.stat()
    if (not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077
            or parent.st_uid != os.getuid() or parent.st_mode & 0o077):
        raise Refusal('unsafe channel')
    request = {'nonce': doc['nonce']}
    if args.effort:
        request['effort'] = args.effort
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(20)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if (os.fstat(directory_fd).st_dev, os.fstat(directory_fd).st_ino) != (parent.st_dev, parent.st_ino):
                raise Refusal('replaced socket directory')
            connection.connect(f'/proc/self/fd/{directory_fd}/control.sock')
        finally:
            os.close(directory_fd)
        peer_pid, peer_uid, _ = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if peer_pid != doc['pid'] or peer_uid != os.getuid():
            raise Refusal('replaced socket peer')
        if read_private(manifest) != (doc, inode):
            raise Refusal('replaced channel')
        wire = (json.dumps(request, ensure_ascii=False) + '\n').encode('utf-8')
        if len(wire) > WIRE_BOUND:
            raise Refusal('request wire bound exceeded')
        connection.sendall(wire)
        data = b''
        while b'\n' not in data:
            chunk = connection.recv(BOUND + 1 - len(data))
            if not chunk or len(data) + len(chunk) > BOUND:
                raise Refusal('invalid response bounds')
            data += chunk
    result = json.loads(data)
    allowed = {'worker', 'task', 'route', 'model', 'requested', 'configured', 'pending_next_turn', 'effective', 'supported', 'state'}
    if not isinstance(result, dict) or set(result) != allowed or result['worker'] != args.worker or result['task'] != doc['task']:
        raise Refusal('invalid response')
    route = result.get('route')
    if route not in ROUTE_LEVELS:
        raise Refusal('invalid response settings')
    valid_levels = ROUTE_LEVELS[route]
    allowed_states = ('unsupported', 'rejected') if route == 'vibe-app-server' else ('observed', 'acknowledged', 'unverified', 'rejected')
    if (result['state'] not in allowed_states
            or result['effective'] != 'Unknown'
            or result['requested'] not in valid_levels or result['configured'] not in (*valid_levels, None)
            or type(result['pending_next_turn']) is not bool
            or not isinstance(result['supported'], list) or any(v not in valid_levels for v in result['supported'])
            or (route == 'vibe-app-server' and result['supported'])
            or not isinstance(result['model'], str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,127}', result['model'])):
        raise Refusal('invalid response settings')
    return result


def session_binding(args, manifest):
    latest_path = safe_path(Path(args.project) / 'coord/sessions' / f'latest-{args.worker}.json')
    if not os.path.lexists(latest_path):
        if os.path.lexists(manifest):
            doc, _ = read_private(manifest)
            if doc.get('session_id'):
                raise Refusal('missing session binding')
        return None
    latest, _ = read_private(latest_path)
    if (not isinstance(latest, dict)
            or set(latest) != {'session_id', 'worker', 'task', 'active', 'exit_code'}
            or type(latest.get('active')) is not bool
            or latest.get('worker') != args.worker
            or not isinstance(latest.get('session_id'), str)
            or not LABEL.fullmatch(latest['session_id'])
            or not isinstance(latest.get('task'), str) or not LABEL.fullmatch(latest['task'])):
        raise Refusal('invalid latest binding')
    sid = latest['session_id']
    meta, _ = read_private(safe_path(latest_path.parent / f'{sid}.json'))
    base_keys = {'session_id', 'worker', 'task', 'route', 'model', 'requested',
                 'configured', 'effective', 'state', 'exit_code', 'output_cursor'}
    route = meta.get('route') if isinstance(meta, dict) else None
    valid_levels = ROUTE_LEVELS.get(route)
    if (not isinstance(meta, dict)
            or set(meta) not in (base_keys, base_keys | {'capabilities'})
            or valid_levels is None
            or ('capabilities' in meta and meta['capabilities'] != list(ROUTE_CAPABILITIES[route]))
            or meta.get('effective') != 'Unknown'
            or latest['active'] != (meta.get('state') == 'active')
            or latest['exit_code'] != meta.get('exit_code')
            or any(meta.get(k) != latest[k] for k in ('session_id', 'worker', 'task'))
            or meta.get('state') not in ('active', 'completed', 'failed', 'interrupted')
            or type(meta.get('output_cursor')) is not int or meta['output_cursor'] < 0
            or meta.get('requested') not in valid_levels or meta.get('configured') not in (*valid_levels, None)
            or not isinstance(meta.get('model'), str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,127}', meta['model'])
            or (meta.get('exit_code') is not None and type(meta['exit_code']) is not int)
            or (meta['state'] == 'active' and meta.get('exit_code') is not None)
            or (meta['state'] != 'active' and meta.get('exit_code') is None)):
        raise Refusal('invalid archive binding')
    if os.path.lexists(manifest):
        doc, _ = read_private(manifest)
        if (not isinstance(doc, dict) or doc.get('project') != str(Path(args.project).absolute())
                or any(doc.get(k) != latest[k] for k in ('session_id', 'worker', 'task'))):
            raise Refusal('replaced archive binding')
    return meta


def read_steer_text(path):
    """Read bounded private steer input through an owned regular descriptor."""
    file_path = safe_path(path)
    fd = os.open(file_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
                or st.st_uid != os.getuid() or st.st_mode & 0o077):
            raise Refusal('unsafe file permissions')
        if st.st_size <= 0 or st.st_size > MAX_STEER_TEXT:
            raise Refusal('invalid file bounds')
        data = os.read(fd, MAX_STEER_TEXT + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_STEER_TEXT or not data:
        raise Refusal('invalid file bounds')
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        raise Refusal('invalid utf-8 text')
    if not text:
        raise Refusal('empty text')
    return text


def session_activity(args, meta, count):
    """Latest observable records of the exact session, honestly bounded."""
    output_file = safe_path(Path(args.project) / 'coord/sessions' / f"{meta['session_id']}.output.jsonl")
    if not os.path.lexists(output_file):
        gap = meta['output_cursor'] > 0
        return [], meta['output_cursor'], gap, gap
    # One bounded scan establishes the validated prefix cursor, so the shown
    # window is the newest contiguous history, never a fabricated tail.
    _, _, last, _, _ = read_session_output(output_file, after=0, limit=1)
    after = max(0, last - count)
    records, _, last, truncated, gap = read_session_output(output_file, after=after, limit=count)
    if last < meta['output_cursor']:
        gap = truncated = True
    return records, last, truncated, gap


def checkin_marker(request_id):
    """Small unique per-request token; only the built-in question asks for it back."""
    return 'ci-' + hashlib.sha256(('unio-live-check-in:' + request_id).encode('utf-8')).hexdigest()[:12]


def checkin_status_scan(text, marker, anchored):
    """Ordered reply anchors: every marker that begins a new output line (with
    optional leading whitespace) as an exact standalone token. A marker
    quoted mid-line -- an echoed check-in question -- or extended into a
    longer token is never this check-in's marker, so the scan continues
    past it. The view's first character only counts as a line start when it
    truly begins one (`anchored`), so a cropped tail can never manufacture a
    reply."""
    if marker is None:
        return
    lead = r'(?:^|\n)' if anchored else r'\n'
    for match in re.finditer(lead + r'[ \t]*' + re.escape(marker), text):
        # A word character -- any Unicode letter, digit or underscore -- or
        # the marker's own hyphen directly after the token lengthens it;
        # that occurrence is not the marker.
        if re.match(r'[\w-]', text[match.end():]):
            continue
        yield match


def checkin_status_match(text, marker, anchored=True):
    """The first reply anchor of the bounded scan; None when there is none."""
    for match in checkin_status_scan(text, marker, anchored):
        return match
    return None


def checkin_status_text(text, marker, anchored=True):
    """Marker-led status text: the marker must begin a new output line (with
    optional leading whitespace) as an exact standalone token, so a marker
    quoted mid-line -- an echoed check-in question -- or lengthened into a
    longer token is never a reply. The status itself is substantive text on
    the marker's own line, and a marker alone on its line never masks a
    later marker-led line, in the same or a later delta. The reply is that
    single correlated line only -- never unrelated following lines. A marker
    still split across deltas or followed by punctuation/formatting only is
    not yet a useful check-in reply."""
    for match in checkin_status_scan(text, marker, anchored):
        line = text[match.end():].split('\n', 1)[0]
        if not any(ch.isalnum() for ch in line):
            continue
        reply = text[match.end() - len(marker):]
        end = reply.find('\n')
        return reply if end < 0 else reply[:end]
    return None


def checkin_retain(text, marker, anchored):
    """Bounded retention of the pending view: a marker that already leads its
    own line stays anchored while the whole pending region is short enough to
    still become the promised one-line reply; anything else keeps only the
    tail. The tail remembers whether its first character truly begins a line,
    so clipping never manufactures a line start, even across deltas."""
    if len(text) <= CHECKIN_ACTIVITY_BOUND:
        return text, anchored
    match = checkin_status_match(text, marker, anchored)
    if (match is not None and not any(ch.isalnum() for ch in text[match.end():])
            and len(text) - match.start() <= CHECKIN_ACTIVITY_BOUND):
        return text[match.start():], True
    cut = len(text) - CHECKIN_ACTIVITY_BOUND
    return text[cut:], text[cut - 1] == '\n'


def checkin_display(view, anchored):
    """Bounded display of the retained view: a tail that begins mid-line is
    introduced by an ellipsis, so a cropped window itself can never be read
    as the start of a fresh output line."""
    if anchored or not view:
        return view
    return '\u2026' + view[1:]


def checkin_archive_pass(path, key, offset, last, scan, consume):
    """One bounded forward pass over the valid archive prefix: validates only
    the bytes appended since the previous pass -- the whole file again when
    it was replaced -- through the shared record validation, and hands every
    valid record past `scan` to `consume` in order until it asks to stop. The
    pass never advances past an unknown byte range, so corruption is never
    skipped, and it stays bounded by the archive and record byte caps. A
    file already seen that was replaced or shrank below the validated
    prefix is a different archive: the pass reads nothing and reports the
    change, so the caller rejects correlation conservatively."""
    safe_path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
                or st.st_uid != os.getuid() or st.st_mode & 0o077):
            raise Refusal('unsafe output file')
        identity = (st.st_dev, st.st_ino)
        if key is not None and (identity != key or st.st_size < offset):
            return key, offset, last, True
        if identity != key or st.st_size < offset:
            key, offset, last = identity, 0, 0
        with os.fdopen(fd, 'rb') as stream:
            fd = None
            stream.seek(offset)
            size = offset
            while size < ARCHIVE_BOUND:
                line = stream.readline(min(RECORD_BOUND + 1, ARCHIVE_BOUND - size))
                if not line:
                    break
                # Stop at the first unknown byte range. Never skip corruption.
                try:
                    rec = parse_session_record(line, last)
                except (ValueError, UnicodeError, RecursionError):
                    break
                size += len(line)
                offset = size
                last = rec['cursor']
                if rec['cursor'] > scan and not consume(rec):
                    break
        return key, offset, last, False
    finally:
        if fd is not None:
            os.close(fd)


def checkin_reply(args, manifest, session_id, after, request_id, wait, marker, sent_text):
    """Observe a demonstrably correlated reply with status text; unconfirmed output stays activity."""
    output_file = safe_path(Path(args.project) / 'coord/sessions' / f'{session_id}.output.jsonl')
    deadline = time.monotonic() + wait
    sent_sha = hashlib.sha256(sent_text.encode('utf-8')).hexdigest()
    ack_cursor = None
    intent_seen = False
    activity = None
    observed = None
    scan = after
    # The retained view is bounded and remembers whether its first character
    # truly begins a line; classification always runs on the full pending
    # view BEFORE any clipping, so a long reply or a mid-line quote is judged
    # on the real line structure, never on a cropped window.
    view, anchored, key, offset, last = '', True, None, 0, 0

    def consume(rec):
        nonlocal ack_cursor, intent_seen, activity, view, anchored, observed
        if ack_cursor is None:
            # The acknowledgement must be the exact native record for these bytes.
            if rec['kind'] != 'steer' or rec['data'].get('request_id') != request_id:
                return True
            state = rec['data'].get('state')
            if state == 'intent' and rec['data'].get('sha256') == sent_sha:
                intent_seen = True
            elif state == 'accepted' and intent_seen:
                ack_cursor = rec['cursor']
        elif rec['kind'] == 'agent_message':
            # A stream can hold only the marker so far: without status text
            # after it there is no useful reply yet, so the bounded wait
            # continues and the partial output stays activity. Caller-owned
            # --file bytes stay intact, and the transport attaches no
            # response to this request, so assistant text -- even an exact
            # echo inside unrelated output -- is unconfirmed activity, never
            # a claimed reply.
            view += rec['data'].get('delta', '')
            status = checkin_status_text(view, marker, anchored)
            if status is not None:
                observed = {'state': 'observed', 'cursor': rec['cursor'],
                            'text': status[:CHECKIN_ACTIVITY_BOUND]}
                return False
            view, anchored = checkin_retain(view, marker, anchored)
            activity = {'cursor': rec['cursor'], 'text': checkin_display(view, anchored)}
        return True

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(.2, remaining))
        if not os.path.lexists(output_file):
            continue
        # A busy stream pages the acknowledgement away from the reply, so
        # each poll makes one bounded forward pass that consumes only the
        # records appended since the previous pass: every record is examined
        # exactly once, never rescanned from the start, and an invalid byte
        # range stops the validated prefix, so no reply is ever matched
        # across one. A file that was already seen and then replaced or
        # shrunk is a different archive -- an ack from the previous one can
        # never confirm a reply in it -- so correlation stops as Unknown.
        key, offset, last, replaced = checkin_archive_pass(output_file, key, offset, last, scan, consume)
        if replaced:
            break
        # The scan floor never drops, and never below the original --after,
        # so a small or partially written archive cannot replay records.
        if last > scan:
            scan = last
        if observed is not None:
            return observed
        # A finished turn will not reply; stop instead of claiming one later.
        try:
            fresh = session_binding(args, manifest)
        except (Refusal, OSError, ValueError, KeyError):
            break
        if fresh is None or fresh['state'] != 'active':
            break
    follow_after = (activity['cursor'] if activity is not None
                    else ack_cursor if ack_cursor is not None else after)
    result = {'state': 'unknown', 'waited': wait,
              'follow': f'unio session output {args.worker} --after {follow_after}'}
    if activity is not None:
        result['activity'] = activity
    return result


def checkin_option_note(args):
    """Static corrective note for one invalid explicit check-in option; None
    when every option is usable. The note names only the option and its
    accepted shape -- never the supplied value, a path or a raw exception --
    and the CLI handler and direct callers share this one check, so the
    refusal reason is identical everywhere."""
    wait = 30 if args.wait is None else args.wait
    tail = 20 if args.tail is None else args.tail
    if wait < 0 or wait > CHECKIN_WAIT_MAX:
        return f'invalid --wait value; accepted range is 0-{CHECKIN_WAIT_MAX}'
    if tail < 1 or tail > CHECKIN_TAIL_MAX:
        return f'invalid --tail value; accepted range is 1-{CHECKIN_TAIL_MAX}'
    if args.request_id is not None and not LABEL.fullmatch(args.request_id):
        return ('invalid --request-id value; accepted shape is 1-64 characters of '
                'letters, digits, dots, underscores or hyphens starting with a '
                'letter or digit; omit --request-id to use an automatic id')
    return None


def checkin_client(args, meta, manifest):
    """Exact-session live check-in: observe, ask once live, never queue or start work."""
    note = checkin_option_note(args)
    if note is not None:
        raise Refusal(note)
    wait = 30 if args.wait is None else args.wait
    tail = 20 if args.tail is None else args.tail
    # An automatic id exists only for an absent --request-id; an explicitly
    # empty or invalid value was already refused by the shared option check.
    request_id = ('ci-' + uuid.uuid4().hex[:16]) if args.request_id is None else args.request_id
    if meta is None:
        return {'worker': args.worker, 'task': None, 'session_id': None, 'route': None,
                'state': 'unsupported', 'exit_code': None, 'effective': 'Unknown',
                'activity': None, 'checkin': {'request_id': None, 'state': 'unsupported'},
                'reply': None, 'follow': f'unio session status {args.worker}',
                'note': 'no managed session record; this route cannot receive live input'}
    state = meta['state']
    if state == 'active':
        try:
            doc, _ = read_private(manifest)
            if any(doc.get(k) != meta[k] for k in ('session_id', 'worker', 'task')):
                raise Refusal('replaced archive binding')
            if process_stamp(doc['pid']) != doc['pid_stamp']:
                raise Refusal('stale backend')
            identity(doc)
        except (Refusal, OSError, KeyError, ValueError):
            state = 'stale'
    records, cursor, truncated, gap = session_activity(args, meta, tail)
    result = {'worker': args.worker, 'task': meta['task'], 'session_id': meta['session_id'],
              'route': meta['route'], 'state': state, 'exit_code': meta['exit_code'],
              'effective': 'Unknown',
              'activity': {'records': records, 'output_cursor': cursor,
                           'truncated': truncated, 'gap': gap},
              'checkin': {'request_id': None, 'state': 'unsupported'}, 'reply': None}
    if state != 'active' or 'steer_now' not in (meta.get('capabilities') or []):
        result['note'] = ('this session cannot receive live input' if state != 'active'
                          else 'this route cannot receive live input')
        result['follow'] = f'unio session output {args.worker} --after {cursor}'
        return result
    if args.file is not None:
        # Caller-supplied bytes stay intact: no marker is added, and the
        # transport attaches no response to this request, so a reply to these
        # bytes can never be confirmed from assistant text alone.
        message_path, created = args.file, None
        marker, sent_text = None, read_steer_text(args.file)
    else:
        marker = checkin_marker(request_id)
        sent_text = CHECKIN_TEXT.format(marker=marker)
        fd, created = tempfile.mkstemp(prefix='unio-checkin-')
        message_path = created
        try:
            os.write(fd, sent_text.encode('utf-8'))
        finally:
            os.close(fd)
    try:
        # Reuse the hardened live send contract: exact session pin, private
        # input validation, idempotent request id, no queueing or new turns.
        send_args = argparse.Namespace(project=args.project, worker=args.worker, session_action='send',
                                       after=0, limit=100, request_id=request_id, file=message_path,
                                       expect_session_id=meta['session_id'], now=True, json=args.json)
        try:
            send_result = session_client(send_args)
        except Refusal:
            # The turn ended between observation and delivery; never queue.
            send_result = {'session_id': meta['session_id'], 'worker': args.worker,
                           'task': meta['task'], 'request_id': request_id, 'state': 'rejected'}
    finally:
        if created is not None:
            try:
                os.unlink(created)
            except OSError:
                pass
    result['checkin'] = {'request_id': request_id, 'state': send_result['state']}
    if send_result['state'] == 'accepted':
        result['reply'] = checkin_reply(args, manifest, meta['session_id'], cursor,
                                        request_id, wait, marker, sent_text)
        if result['reply'].get('state') == 'observed':
            result['follow'] = f"unio session output {args.worker} --after {result['reply']['cursor']}"
        else:
            result['follow'] = result['reply'].get('follow') or f"unio session output {args.worker} --after {cursor}"
    else:
        result['follow'] = f'unio session status {args.worker}'
    return result


def session_client(args):
    if not LABEL.fullmatch(args.worker):
        raise Refusal('invalid worker')
    latest_path = safe_path(Path(args.project) / 'coord/sessions' / f'latest-{args.worker}.json')
    manifest = endpoint(args.project, args.worker)

    meta = session_binding(args, manifest)
    if args.session_action == 'checkin':
        return checkin_client(args, meta, manifest)
    if args.session_action == 'send' and getattr(args, 'expect_session_id', None) is not None:
        if meta is None:
            return {'worker': args.worker, 'state': 'unsupported', 'effective': 'Unknown'}
        if meta['session_id'] != args.expect_session_id:
            return {'worker': args.worker, 'state': 'stale', 'effective': 'Unknown'}
    if args.session_action == 'status':
        if meta is None:
            return {'worker': args.worker, 'state': 'unsupported', 'effective': 'Unknown'}
        state = meta['state']
        if state == 'active':
            try:
                doc, _ = read_private(manifest)
                if any(doc.get(k) != meta[k] for k in ('session_id', 'worker', 'task')):
                    raise Refusal('replaced archive binding')
                if process_stamp(doc['pid']) != doc['pid_stamp']:
                    raise Refusal('stale backend')
                identity(doc)
            except (Refusal, OSError, KeyError, ValueError):
                state = 'stale'
        return dict(meta, state=state, effective='Unknown')

    elif args.session_action == 'output':
        after = 0 if args.after is None else args.after
        limit = 100 if args.limit is None else args.limit
        if after < 0 or limit < 1 or limit > 500:
            raise Refusal('invalid bounds')

        if meta is None:
            return {'worker': args.worker, 'state': 'unsupported', 'effective': 'Unknown'}
        session_id = meta['session_id']
        output_file = safe_path(Path(args.project) / 'coord/sessions' / f'{session_id}.output.jsonl')
        if not os.path.lexists(output_file):
            records, next_cursor, last_cursor, truncated, gap = [], after, 0, False, meta['output_cursor'] > 0
        else:
            records, next_cursor, last_cursor, truncated, gap = read_session_output(output_file, after=after, limit=limit)
        # Metadata can precede this read while output appends, so a newer
        # transcript is valid. A shorter validated prefix proves missing history.
        if last_cursor < meta['output_cursor']:
            gap = truncated = True

        return {
            'session_id': session_id,
            'worker': meta['worker'],
            'task': meta['task'],
            'after': after,
            'limit': limit,
            'next_cursor': next_cursor,
            'output_cursor': last_cursor,
            'records': records,
            'truncated': truncated,
            'gap': gap
        }

    elif args.session_action == 'send':
        if meta is None or meta['state'] != 'active':
            raise Refusal('turn already finished')
        if not LABEL.fullmatch(args.request_id):
            raise Refusal('invalid request id')
        text = read_steer_text(args.file)

        if not os.path.lexists(manifest):
            raise Refusal('turn already finished')
        doc, inode = read_private(manifest)
        if (doc['project'] != str(Path(args.project).absolute())
                or any(doc.get(k) != meta[k] for k in ('session_id', 'worker', 'task'))):
            raise Refusal('channel binding mismatch')
        identity(doc)
        if process_stamp(doc['pid']) != doc['pid_stamp']:
            raise Refusal('stale backend')
        path = safe_path(doc['socket'])
        st, parent = path.lstat(), path.parent.stat()
        if (not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077
                or parent.st_uid != os.getuid() or parent.st_mode & 0o077):
            raise Refusal('unsafe channel')

        request = {
            'nonce': doc['nonce'],
            'steer': {
                'request_id': args.request_id,
                'text': text
            }
        }
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(20)
            directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                if (os.fstat(directory_fd).st_dev, os.fstat(directory_fd).st_ino) != (parent.st_dev, parent.st_ino):
                    raise Refusal('replaced socket directory')
                connection.connect(f'/proc/self/fd/{directory_fd}/control.sock')
            finally:
                os.close(directory_fd)
            peer_pid, peer_uid, _ = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if peer_pid != doc['pid'] or peer_uid != os.getuid():
                raise Refusal('replaced socket peer')
            if read_private(manifest) != (doc, inode):
                raise Refusal('replaced channel')
            wire = (json.dumps(request, ensure_ascii=False) + '\n').encode('utf-8')
            if len(wire) > WIRE_BOUND:
                raise Refusal('request wire bound exceeded')
            try:
                connection.sendall(wire)
                data = b''
                while b'\n' not in data:
                    chunk = connection.recv(BOUND + 1 - len(data))
                    if not chunk or len(data) + len(chunk) > BOUND:
                        raise OSError('unverified control response')
                    data += chunk
            except OSError:
                return {'session_id': doc['session_id'], 'worker': args.worker,
                        'task': doc['task'], 'request_id': args.request_id, 'state': 'uncertain'}
        try:
            result = json.loads(data)
            allowed = {'session_id', 'worker', 'task', 'request_id', 'state'}
            if (not isinstance(result, dict) or set(result) != allowed
                    or result['worker'] != args.worker or result['task'] != doc['task']
                    or result['state'] not in ('accepted', 'rejected', 'uncertain')
                    or result['session_id'] != doc['session_id'] or result['request_id'] != args.request_id):
                raise Refusal('invalid response')
        except (Refusal, ValueError, TypeError, KeyError, RecursionError):
            return {'session_id': doc['session_id'], 'worker': args.worker,
                    'task': doc['task'], 'request_id': args.request_id, 'state': 'uncertain'}
        return result



def checkin_present(result):
    """Text view: status observation, latest activity, ack distinct from reply."""
    checkin = result.get('checkin') or {}
    reply = result.get('reply')
    lines = []
    if result.get('session_id') is None:
        # The binding decides the state, not the view: an unreadable or stale
        # binding is reported as such, never relabelled as unsupported.
        state = result.get('state', 'unsupported')
        note = result.get('note')
        if note is None:
            note = ('this route cannot receive live input' if state == 'unsupported'
                    else 'no readable managed session binding')
        lines.append(f"worker={result['worker']} state={state} effective=Unknown")
        lines.append(f"check-in: not delivered ({note})")
    else:
        exit_code = result.get('exit_code')
        lines.append(' '.join((
            f"worker={result['worker']}", f"task={result['task']}",
            f"session_id={result['session_id']}", f"route={result['route']}",
            f"state={result['state']}",
            f"exit_code={'Unknown' if exit_code is None else exit_code}", 'effective=Unknown')))
        activity = result.get('activity') or {}
        records = activity.get('records') or []
        lines.append(f"activity: {len(records)} latest records up to cursor "
                     f"{activity.get('output_cursor', 0)} (truncated={activity.get('truncated')} "
                     f"gap={activity.get('gap')})")
        for rec in records:
            kind, data = rec.get('kind', 'unknown'), rec.get('data', {})
            if 'delta' in data:
                lines.append(f"[{rec.get('cursor')}] {kind}: {data['delta']}".rstrip())
            else:
                lines.append(f"[{rec.get('cursor')}] {kind}: {json.dumps(data)}")
        state = checkin.get('state')
        if state == 'accepted':
            lines.append(f"check-in: request_id={checkin.get('request_id')} state=accepted "
                         "(channel acknowledgement; an assistant reply is separate)")
            if reply and reply.get('state') == 'observed':
                lines.append(f"reply: observed at cursor {reply['cursor']}: {reply['text']}".rstrip())
            elif reply:
                lines.append(f"reply: not observed within {reply.get('waited')}s "
                             "(Unknown; it may still arrive later)")
                if reply.get('activity'):
                    lines.append(f"latest activity: [{reply['activity']['cursor']}] "
                                  f"{reply['activity']['text']}".rstrip()
                                  + ' (unconfirmed activity, not a check-in reply)')
        else:
            lines.append(f"check-in: not delivered (state={state}; "
                         f"{result.get('note', 'live input unavailable')})")
    if result.get('follow'):
        lines.append('follow: ' + result['follow'])
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    run = sub.add_parser('run')
    run.add_argument('--backend', default='codex', choices=BACKENDS)
    run.add_argument('--model', required=True)
    run.add_argument('--effort', required=True, choices=VIBE_LEVELS)
    # Fixed string variants from Codex CLI 0.162.1 ThreadStartParams.
    run.add_argument('--sandbox', choices=('read-only', 'workspace-write', 'danger-full-access'),
                     help='explicit startup sandbox; omitted inherits CLI settings')
    run.add_argument('--approval-policy', choices=('untrusted', 'on-request', 'never'),
                     help='explicit startup approval policy; omitted inherits CLI settings')
    run.add_argument('--binary', default=None)
    get = sub.add_parser('effort')
    get.add_argument('worker')
    get.add_argument('effort', nargs='?', choices=LEVELS)
    get.add_argument('--project', required=True)
    get.add_argument('--audit-json', default=None)
    get.add_argument('--json', action='store_true')

    sess = sub.add_parser('session')
    sess.add_argument('--project', required=True)
    sess_sub = sess.add_subparsers(dest='session_action', required=True)

    st = sess_sub.add_parser('status')
    st.add_argument('worker')
    st.add_argument('--json', action='store_true')

    out = sess_sub.add_parser('output')
    out.add_argument('worker')
    out.add_argument('--after', type=int, default=None)
    out.add_argument('--limit', type=int, default=None)
    out.add_argument('--json', action='store_true')

    snd = sess_sub.add_parser('send')
    snd.add_argument('worker')
    snd.add_argument('--file', required=True)
    snd.add_argument('--request-id', required=True)
    snd.add_argument('--expect-session-id')
    snd.add_argument('--now', action='store_true', help='Send immediately')
    snd.add_argument('--json', action='store_true')

    chk = sess_sub.add_parser('checkin')
    chk.add_argument('worker')
    chk.add_argument('--file', default=None,
                     help='check-in message file; default is the built-in status question')
    chk.add_argument('--request-id', default=None)
    chk.add_argument('--wait', type=int, default=None,
                    help='bounded seconds to wait for a visible assistant reply (0-%d)' % CHECKIN_WAIT_MAX)
    chk.add_argument('--tail', type=int, default=None,
                    help='latest activity records to show (1-%d)' % CHECKIN_TAIL_MAX)
    chk.add_argument('--json', action='store_true')

    args = parser.parse_args()
    if args.action == 'session' and args.session_action == 'send' and args.now and not args.expect_session_id:
        parser.error('--now requires an explicit session ID; use: unio steer WORKER SESSION_ID --now')
    if args.action == 'effort' and args.audit_json is not None:
        parser.error('--audit-json is not accepted from callers')
    if args.action == 'run' and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,127}', args.model):
        parser.error('invalid model label')
    if args.action == 'run' and args.backend == 'codex' and args.effort not in LEVELS:
        parser.error('codex backend effort must be one of: ' + ', '.join(LEVELS))
    if args.action == 'run' and args.backend == 'vibe' and (args.sandbox is not None or args.approval_policy is not None):
        parser.error('--sandbox and --approval-policy are not supported for the vibe backend')
    if args.action == 'run':
        server = Server(args)
        try:
            return server.run()
        except (Cancelled, Refusal, OSError, ValueError, KeyError, TypeError, RecursionError) as error:
            reason = str(error) if isinstance(error, (Cancelled, Refusal)) else 'invalid or unavailable provider transport'
            label = 'vibe' if args.backend == 'vibe' else 'codex'
            print(f'unio {label} Source: failed (no replay): ' + reason, file=sys.stderr)
            return server.stop_code or server.done or 2
        finally:
            server.close()
    if args.action == 'session':
        # Invalid explicit check-in options refuse before any session read or
        # delivery, with the same shared note the worker itself would raise.
        option_note = checkin_option_note(args) if args.session_action == 'checkin' else None
        if option_note is not None:
            result = {'worker': args.worker, 'state': 'stale-or-invalid',
                      'effective': 'Unknown', 'note': option_note}
        else:
            try:
                result = session_client(args)
            except (Refusal, OSError, ValueError, KeyError, TypeError, RecursionError):
                result = {'worker': args.worker, 'state': 'stale-or-invalid', 'effective': 'Unknown'}
        if args.json:
            print(json.dumps(result))
        elif args.session_action == 'checkin':
            print(checkin_present(result))
        elif args.session_action == 'output' and 'records' in result:
            for rec in result['records']:
                kind = rec.get('kind', 'unknown')
                data = rec.get('data', {})
                if 'delta' in data:
                    print(f"[{rec.get('cursor')}] {kind}: {data['delta']}", end='')
                    if not data['delta'].endswith('\n'):
                        print()
                else:
                    print(f"[{rec.get('cursor')}] {kind}: {json.dumps(data)}")
            print(f"session_id={result['session_id']} next_cursor={result['next_cursor']} output_cursor={result['output_cursor']} count={len(result['records'])}")
        else:
            print(' '.join(f'{k}={v}' for k, v in result.items()))
        if args.session_action == 'status':
            return 0 if result.get('state') in ('active', 'completed', 'failed', 'interrupted') else 2
        elif args.session_action == 'output':
            return 0 if 'records' in result else 2
        elif args.session_action == 'send':
            return 0 if result.get('state') == 'accepted' else 2
        elif args.session_action == 'checkin':
            return 0 if (result.get('checkin') or {}).get('state') == 'accepted' else 2
        return 2

    try:
        result = client(args)
    except (Refusal, OSError, ValueError, KeyError, TypeError, RecursionError):
        result = {'worker': args.worker, 'state': 'stale-or-invalid', 'effective': 'Unknown'}
    print(json.dumps(result) if args.json else effort_info_present(result))
    return 0 if result['state'] in ('observed', 'acknowledged', 'unverified') else 2

if __name__ == '__main__':
    sys.exit(main())

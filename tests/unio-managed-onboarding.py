#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Guided setup at managed lead start tests (issue #31).

Offline installed-engine fixtures only: an isolated temp install of the
real standalone installer, fake agents metadata, a fake owned transport
and a mock native policy runner. No real provider, codex binary, auth or
network is ever touched. Proves the managed-start offer contract:

- the first interactive managed start (real pseudo-terminal) offers
  guided setup, reuses the onboarding planner's four owner-ordered
  questions with the requested goal file as the editable goal default,
  previews current versus proposed choices, and applies only confirmed
  proposals through the real native policy CLI — the resulting
  coord/work-policy.json is checked natively; a confirmed typed goal is
  used for that start only (the goal file itself is never rewritten),
  including a goal-only change, and declining a typed goal keeps the
  requested goal file exactly;
- the route's codex requirement is displayed before anything can change,
  and a confirmed non-codex lead is refused without running, so the
  original lead registration and account mappings are preserved and the
  start still proceeds through the native admission; an invalid required
  start argument refuses before the offer, so no policy can be mutated by
  a start that cannot run;
- declining the preview, skipping the offer or ended input applies
  nothing, calls no provider, starts no worker and never changes the
  requested CLI model or lead;
- later interactive starts show a short summary and may reopen setup;
  declining the reopen prints one short plain confirmation that the
  requested goal and settings are unchanged, without any goal text;
- noninteractive invocations (redirected stdin, --json), existing owner
  sessions, help and automation never wait for answers;
- real account mappings are preserved and owner holds stay enforced by
  the native admission after any apply;
- the native setter shim accepts only the planner's exact bounded
  command shapes and reports the engine's own verdicts, including
  refusals and timeouts, honestly;
- the optional tracking choice (issue #30 plan integration) follows
  the same contract: typing 'tracking' at the advanced prompt only
  previews current versus proposed tracking with a clear destination
  and one `unio track mode` proposal, applies only after the existing
  explicit confirmation through the narrow validated setter shape (a
  mock native runner records the exact argv; untrusted repo strings,
  options and control characters refuse before anything runs), never
  grants permission, never changes the pace/tier/model, and a decline
  preserves everything; the narrow gate matches the native setter's
  own destination shape (1-99 characters per part, leading letter or
  digit, never ending in '.' or '.git'), and a known configured active
  different destination with a requested non-off change is refused
  honestly before any executable setter is offered (explicit
  `unio track mode off` then the new repository, neither run); a
  confirmed off choice applies through the installed `unio track
  mode` setter on a real PTY with the real native runner: all four
  proposed settings apply with no refusal, the session starts, and
  the resulting coord/tracking.json is checked natively.
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import pty
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL = 'gpt-5.4-codex'

# Test fixtures must live outside any real Unio project: an ambient
# TMPDIR/TEMP/TMP inside a coord/+wt/ layout would make find_root and the
# planner's read-only project walk-up find the real project instead of the
# isolated fixtures.
for _temp_var in ('TMPDIR', 'TEMP', 'TMP'):
    os.environ.pop(_temp_var, None)


def load_tool(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ManagedStartOnboarding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='guided-start install ')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.install = Path(cls.temp.name)
        cls.env = {k: v for k, v in os.environ.items()
                   if not k.startswith(('UNIO_', 'PYTHON', 'GIT_')) and k != 'BASH_ENV'}
        tmp = cls.install / 'tmp'
        tmp.mkdir()
        cls.env.update(UNIO_BIN_DIR=str(cls.install / 'bin'),
                       UNIO_CONF_DIR=str(cls.install / 'conf'),
                       UNIO_COMPLETION_DIR=str(cls.install / 'completion'),
                       UNIO_AUTO_VERIFY='0', UNIO_AUTO_OFF='0', UNIO_AUTO_SYNC='0',
                       UNIO_CLI_UPDATES_OFFLINE='1',
                       UNIO_TIMEOUT='30', GIT_CONFIG_GLOBAL='/dev/null',
                       GIT_CONFIG_NOSYSTEM='1', GIT_AUTHOR_NAME='mock',
                       GIT_COMMITTER_NAME='mock', GIT_AUTHOR_EMAIL='mock@test.invalid',
                       GIT_COMMITTER_EMAIL='mock@test.invalid',
                       PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(tmp),
                       LC_ALL='C.UTF-8', LANG='C.UTF-8')
        copy = cls.install / 'copied standalone installer.sh'
        copy.write_bytes((ROOT / 'unio-install.sh').read_bytes())
        p = subprocess.run(['bash', str(copy)], cwd=cls.install, env=cls.env,
                           capture_output=True, text=True, timeout=180)
        assert p.returncode == 0, p.stderr
        cls.engine = str(cls.install / 'bin' / 'unio')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix='guided-start case ', dir=self.__class__.env['TMPDIR'])
        self.addCleanup(self.temp.cleanup)
        self.case = Path(self.temp.name)
        self.env = dict(self.__class__.env)
        self.env['TMPDIR'] = str(self.case)
        self.conf_dir = self.case / 'conf'
        self.conf_dir.mkdir()
        shutil.copytree(self.install / 'conf' / 'templates',
                        self.conf_dir / 'templates')
        shutil.copytree(self.install / 'conf' / 'lib', self.conf_dir / 'lib')
        self.env['UNIO_CONF_DIR'] = str(self.conf_dir)
        (self.conf_dir / 'agents.conf').write_text(
            'mock=bash -c "exit 0"\n'
            'codex=codex exec x\n'
            'claude=claude -p\n', encoding='utf-8')

    # ------------------------------------------------------------ helpers

    def workspace(self, policy=None, off_hold=None):
        """One isolated native workspace: coord/ + wt/ layout only."""
        ws = self.case / ('workspace-%d' % len(list(self.case.iterdir())))
        (ws / 'coord').mkdir(parents=True)
        (ws / 'wt').mkdir()
        if policy is not None:
            (ws / 'coord' / 'work-policy.json').write_text(
                json.dumps(policy) + '\n', encoding='utf-8')
        if off_hold:
            (ws / 'coord' / 'off').mkdir()
            (ws / 'coord' / 'off' / 'codex').write_text(
                off_hold, encoding='utf-8')
        return ws

    def goal_file(self, ws, text='deliver the guided setup slice\n'):
        path = ws / 'goal.txt'
        path.write_text(text, encoding='utf-8')
        return str(path)

    def start_args(self, ws, goal, transport='fake'):
        args = ['lead-session', 'start', '--goal', goal, '--model', MODEL]
        if transport:
            args += ['--transport', transport]
        return args

    def unio(self, *args, code=0, cwd, env=None, timeout=90):
        p = subprocess.run([self.engine, *args], cwd=str(cwd),
                           env=env or self.env, capture_output=True,
                           text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        if code is not None:
            self.assertEqual(p.returncode, code,
                             (args, p.stdout[-4000:], p.stderr[-2000:]))
        return p

    def policy(self, ws):
        return json.loads(self.unio('policy', '--json', cwd=ws).stdout)

    def run_pty(self, args, feed, cwd, timeout=90, env=None, cmd=None):
        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.chdir(str(cwd))
                if cmd is not None:
                    os.execve(cmd[0], cmd, env or self.env)
                os.execve(self.engine, ['unio', *args], env or self.env)
            except OSError:
                os._exit(127)
        try:
            time.sleep(0.3)
            for chunk in feed:
                os.write(fd, chunk.encode('utf-8'))
                time.sleep(0.15)
            output = []
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                ready, _, _ = select.select([fd], [], [], 1.0)
                if not ready:
                    try:
                        done, _ = os.waitpid(pid, os.WNOHANG)
                        if done:
                            break
                    except ChildProcessError:
                        break
                    continue
                try:
                    piece = os.read(fd, 65536)
                except OSError:
                    break
                if not piece:
                    break
                output.append(piece.decode('utf-8', 'replace'))
            try:
                os.close(fd)
            except OSError:
                pass
            _, status = os.waitpid(pid, 0)
            return ''.join(output).replace('\r\n', '\n'), status
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def owner_session(self, ws):
        doc = json.loads((ws / 'coord' / 'lead-effort'
                          / 'owner.json').read_text())
        return doc['session_id']

    def session_state(self, ws, sid):
        return json.loads((ws / 'coord' / 'lead-effort'
                           / (sid + '.json')).read_text())

    def retire(self, ws, reason='test done'):
        sid = self.owner_session(ws)
        self.unio('lead-session', 'stop', '--json', cwd=ws)
        self.unio('lead-session', 'retire', '--session', sid,
                  '--reason', reason, '--json', cwd=ws)

    # ------------------------------------------- first interactive start

    def test_first_start_offer_apply_and_preserve_model(self):
        ws = self.workspace()
        goal = self.goal_file(ws)
        feed = ['\n',                # offer [Y/n]: Enter = run guided setup
                'codex claude\n',    # 1. tools/subscriptions
                'codex\n',           # 2. lead
                '\n',                # 3. goal: Enter = keep the goal file
                '1\n',               # 4. pace fast
                'unknown\n',         # shared subscription follow-up
                'n\n',               # advanced settings
                'y\n']               # explicit apply confirmation
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('first managed lead start in this workspace', output)
        self.assertIn('1. Which AI subscriptions or tools will you use?',
                      output)
        self.assertIn('goal (Enter = keep the existing goal: '
                      'deliver the guided setup slice)', output)
        self.assertIn('== guided setup: current versus proposed '
                      '(preview only; nothing applied yet) ==', output)
        self.assertIn('current  : no coord/work-policy.json yet', output)
        self.assertIn('proposed : pace Fast (stored mode yolo), tier low',
                      output)
        self.assertIn('$ unio mode fast', output)
        self.assertIn('$ unio tier low', output)
        self.assertIn('$ unio lead codex', output)
        self.assertIn('applied: unio mode fast', output)
        self.assertIn('applied: unio tier low', output)
        self.assertIn('applied: unio lead codex', output)
        self.assertIn('guided setup applied 3 of 3 proposed setting(s)',
                      output)
        self.assertIn('lead session started', output)
        self.assertIn(MODEL, output)
        # The applied settings are the real native policy state.
        policy = self.policy(ws)
        self.assertEqual(policy['mode'], 'yolo')
        self.assertEqual(policy['tier'], 'low')
        self.assertEqual(policy['lead_agent'], 'codex')
        # The requested CLI model and the goal are unchanged by the setup.
        sid = self.owner_session(ws)
        state = self.session_state(ws, sid)
        self.assertEqual(state['model'], MODEL)
        self.assertEqual(state['goal_sha256'],
                         hashlib.sha256(
                             Path(goal).read_bytes()).hexdigest())

    def test_first_start_offer_declined_applies_nothing(self):
        ws = self.workspace()
        goal = self.goal_file(ws)
        feed = ['\n', 'codex claude\n', 'codex\n', '\n', '2\n',
                'unknown\n', 'n\n', 'n\n']   # decline the apply
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('$ unio mode balanced', output)
        self.assertIn('declined; nothing was applied', output)
        self.assertNotIn('applied: ', output)
        self.assertIn('lead session started', output)
        self.assertFalse((ws / 'coord' / 'work-policy.json').exists())

    def test_first_start_skip_and_eof_skip(self):
        for feed, note in ((['n\n'], 'guided setup skipped; nothing was '
                          'applied'),
                           (['\x04'], 'guided setup skipped; nothing was '
                            'applied')):
            ws = self.workspace()
            goal = self.goal_file(ws)
            output, status = self.run_pty(self.start_args(ws, goal), feed, ws,
                                          timeout=45)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
            self.assertIn(note, output)
            self.assertNotIn('1. Which AI subscriptions', output)
            self.assertIn('lead session started', output)
            self.assertFalse((ws / 'coord' / 'work-policy.json').exists())

    # ------------------------------------------------- never waits paths

    def test_redirected_stdin_never_offers(self):
        ws = self.workspace()
        goal = self.goal_file(ws)
        start = time.monotonic()
        p = self.unio(*self.start_args(ws, goal), cwd=ws)
        self.assertLess(time.monotonic() - start, 60)
        self.assertNotIn('guided setup', p.stdout)
        self.assertNotIn('first managed lead start', p.stdout)
        self.assertIn('lead session started', p.stdout)
        self.assertFalse((ws / 'coord' / 'work-policy.json').exists())

    def test_json_output_never_offers_on_a_tty(self):
        ws = self.workspace()
        goal = self.goal_file(ws)
        output, status = self.run_pty(
            self.start_args(ws, goal) + ['--json'], [], ws, timeout=45)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertNotIn('guided setup', output)
        payload = json.loads(output[output.index('{'):])
        self.assertIn('session_id', payload)

    def test_existing_owner_session_never_waits(self):
        ws = self.workspace()
        goal = self.goal_file(ws)
        self.unio(*self.start_args(ws, goal), cwd=ws)
        # An active owner session refuses replacement without any offer,
        # even on an interactive terminal.
        output, status = self.run_pty(self.start_args(ws, goal), [], ws,
                                      timeout=45)
        self.assertEqual(os.waitstatus_to_exitcode(status), 1, output)
        self.assertIn('workspace already has an active managed lead '
                      'session', output)
        self.assertNotIn('guided setup', output)

    def test_start_help_stays_automation_compatible(self):
        ws = self.workspace()
        p = self.unio('lead-session', '--help', cwd=ws)
        self.assertIn('guided setup', p.stdout)
        self.assertIn('--project', p.stdout)
        # The start subcommand's own help stays pure argparse output and
        # never waits for answers.
        p = self.unio('lead-session', 'start', '--help', cwd=ws)
        self.assertIn('--goal GOAL', p.stdout)
        self.assertNotIn('guided setup?', p.stdout)

    # ---------------------------------------------------- later starts

    def test_later_start_summary_reopen_and_decline(self):
        ws = self.workspace()
        goal = self.goal_file(ws, 'the retired first session goal\n')
        self.unio(*self.start_args(ws, goal), cwd=ws)
        self.retire(ws)
        # Later interactive start: short summary, reopen offered, declined.
        # The caller requests a different goal than the retired first
        # session, so reusing the stale session's goal would be caught.
        later_goal = ws / 'later-goal.txt'
        later_goal.write_text('a different later goal\n', encoding='utf-8')
        output, status = self.run_pty(self.start_args(ws, str(later_goal)),
                                      ['n\n'], ws, timeout=45)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('later managed lead start in this workspace', output)
        self.assertIn('current  : no coord/work-policy.json yet', output)
        self.assertIn('Reopen guided setup? [y/N]', output)
        # The decline prints one short plain confirmation line and never
        # leaks either goal's text into the summary.
        self.assertIn('guided setup skipped; the requested goal and '
                      'settings are unchanged', output)
        self.assertNotIn('1. Which AI subscriptions', output)
        self.assertNotIn('a different later goal', output)
        self.assertNotIn('the retired first session goal', output)
        self.assertIn('lead session started', output)
        # The started session hashes exactly the caller's requested goal
        # for this start, and the requested goal file is unchanged.
        sid = self.owner_session(ws)
        state = self.session_state(ws, sid)
        self.assertEqual(state['goal_sha256'],
                         hashlib.sha256(later_goal.read_bytes()).hexdigest())
        self.assertNotEqual(state['goal_sha256'],
                            hashlib.sha256(
                                Path(goal).read_bytes()).hexdigest())
        self.assertEqual(later_goal.read_text(), 'a different later goal\n')

    def test_later_start_reopen_runs_the_flow(self):
        ws = self.workspace()
        goal = self.goal_file(ws)
        self.unio(*self.start_args(ws, goal), cwd=ws)
        self.retire(ws)
        feed = ['y\n',             # reopen
                'codex\n', 'codex\n', '\n', '3\n', 'n\n', 'n\n']
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('1. Which AI subscriptions or tools will you use?',
                      output)
        self.assertIn('$ unio mode thorough', output)
        self.assertIn('declined; nothing was applied', output)
        self.assertIn('lead session started', output)

    # --------------------------------------- preserved mappings and holds

    def test_real_account_mapping_preserved(self):
        ws = self.workspace(policy={'schema_version': 1, 'mode': 'safe',
                                    'tier': 'low', 'lead_agent': 'codex',
                                    'accounts': {'codex': 'codex-shared'}})
        goal = self.goal_file(ws)
        feed = ['\n', 'codex claude\n', 'codex\n', '\n', '3\n',
                'unknown\n', 'n\n']
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('groups: claude=Unknown, codex=codex-shared', output)
        self.assertIn('existing choices already match the proposal; '
                      'nothing to apply', output)
        self.assertIn('lead session started', output)
        # The real account mapping and the registered lead are untouched.
        self.assertEqual(self.policy(ws)['accounts'],
                         {'codex': 'codex-shared'})

    def test_owner_hold_still_refuses_after_an_apply(self):
        ws = self.workspace(policy={'schema_version': 1, 'mode': 'yolo',
                                    'tier': 'low', 'lead_agent': 'codex',
                                    'accounts': {'codex': 'codex-shared'}},
                            off_hold='hold')
        goal = self.goal_file(ws)
        feed = ['\n', 'codex\n', 'codex\n', '\n', '2\n', 'n\n', 'y\n']
        # Owned transport (default): the native admission runs before any
        # owned process; the missing codex binary is never reached.
        output, status = self.run_pty(self.start_args(ws, goal, transport=None),
                                      feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 1, output)
        self.assertIn('applied: unio mode balanced', output)
        self.assertIn("registered lead 'codex' is off: hold is active",
                      output)
        # The setup never lifts the owner hold or changes the mapping.
        self.assertEqual((ws / 'coord' / 'off' / 'codex').read_text(),
                         'hold')
        self.assertEqual(self.policy(ws)['accounts'],
                         {'codex': 'codex-shared'})

    def test_confirmed_non_codex_lead_refused_policy_preserved(self):
        ws = self.workspace(policy={'schema_version': 1, 'mode': 'safe',
                                    'tier': 'low', 'lead_agent': 'codex',
                                    'accounts': {'codex': 'codex-shared'}})
        goal = self.goal_file(ws)
        feed = ['\n',            # offer: run guided setup
                'claude\n',      # 1. tools
                'claude\n',      # 2. lead (incompatible with this route)
                '\n',            # 3. goal: Enter = keep the file goal
                '2\n',           # 4. pace balanced
                'n\n',           # advanced settings
                'y\n']           # explicit apply confirmation
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        # The route's codex requirement is displayed before the apply.
        self.assertIn('route    : this managed lead start requires the '
                      'registered lead to be codex', output)
        self.assertIn('note     : registering claude is incompatible with '
                      'this route', output)
        # The incompatible proposal is refused without running; the
        # compatible one still applies through the native engine.
        self.assertIn('refused: unio lead claude — this managed lead '
                      'start requires the registered lead', output)
        self.assertIn('applied: unio mode balanced', output)
        self.assertIn('guided setup applied 1 of 2 proposed setting(s) '
                      '(1 refused)', output)
        self.assertIn('lead session started', output)
        # The original policy is preserved: the registered lead and the
        # real account mapping are untouched.
        policy = self.policy(ws)
        self.assertEqual(policy['mode'], 'medium')
        self.assertEqual(policy['lead_agent'], 'codex')
        self.assertEqual(policy['accounts'], {'codex': 'codex-shared'})

    def test_confirmed_typed_goal_used_for_this_start(self):
        ws = self.workspace()
        goal = self.goal_file(ws, 'the original requested goal\n')
        feed = ['\n',                       # offer: run guided setup
                'codex\n',                  # 1. tools
                'codex\n',                  # 2. lead
                'a real changed goal\n',    # 3. goal typed
                '1\n',                      # 4. pace fast
                'n\n',                      # advanced settings
                'y\n']                      # confirm settings and goal
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        # The confirmation covers the typed goal as well as the setters.
        self.assertIn('and use the typed goal for this start (the goal '
                      'file is never rewritten: a real changed goal)',
                      output)
        self.assertIn('applied: unio mode fast', output)
        self.assertIn('guided setup applied 3 of 3 proposed setting(s)',
                      output)
        # The confirmed typed goal is used for this start with the exact
        # native goal semantics; the goal file itself is never rewritten.
        sid = self.owner_session(ws)
        state = self.session_state(ws, sid)
        self.assertEqual(state['goal_sha256'],
                         hashlib.sha256(b'a real changed goal').hexdigest())
        self.assertEqual(Path(goal).read_text(),
                         'the original requested goal\n')

    def test_goal_only_change_confirms_without_policy_settings(self):
        ws = self.workspace(policy={'schema_version': 1, 'mode': 'medium',
                                    'tier': 'low', 'lead_agent': 'codex',
                                    'accounts': {}})
        goal = self.goal_file(ws, 'the file goal\n')
        feed = ['\n',                    # offer: run guided setup
                'codex\n',               # 1. tools
                'codex\n',               # 2. lead (matches the policy)
                'only the goal changed\n',   # 3. goal typed
                '2\n',                   # 4. pace balanced (matches)
                'n\n',                   # advanced settings (tier matches)
                'y\n']                   # confirm the goal-only change
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('and use the typed goal for this start', output)
        self.assertIn('no policy settings to apply; the confirmed typed '
                      'goal is used for this start only', output)
        self.assertNotIn('applied: ', output)
        self.assertIn('lead session started', output)
        sid = self.owner_session(ws)
        state = self.session_state(ws, sid)
        self.assertEqual(state['goal_sha256'],
                         hashlib.sha256(b'only the goal changed').hexdigest())
        self.assertEqual(Path(goal).read_text(), 'the file goal\n')
        # No policy setting changed.
        policy = self.policy(ws)
        self.assertEqual(policy['mode'], 'medium')
        self.assertEqual(policy['tier'], 'low')
        self.assertEqual(policy['lead_agent'], 'codex')

    def test_declined_typed_goal_keeps_the_requested_goal(self):
        ws = self.workspace()
        goal = self.goal_file(ws, 'the requested goal\n')
        feed = ['\n', 'codex\n', 'codex\n', 'typed but declined\n',
                '1\n', 'n\n', 'n\n']   # decline settings and typed goal
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('declined; nothing was applied', output)
        self.assertNotIn('applied: ', output)
        self.assertIn('lead session started', output)
        # The declined typed goal never reaches this start: the requested
        # goal file text is used exactly, and the file is untouched.
        sid = self.owner_session(ws)
        state = self.session_state(ws, sid)
        self.assertEqual(state['goal_sha256'],
                         hashlib.sha256(Path(goal).read_bytes()).hexdigest())
        self.assertEqual(Path(goal).read_text(), 'the requested goal\n')
        self.assertFalse((ws / 'coord' / 'work-policy.json').exists())

    def test_invalid_start_arguments_refuse_before_the_offer(self):
        ws = self.workspace()
        goal = self.goal_file(ws)
        output, status = self.run_pty(
            self.start_args(ws, goal) + ['--ceiling', 'bogus'], ['\n'], ws,
            timeout=45)
        self.assertEqual(os.waitstatus_to_exitcode(status), 1, output)
        # An invalid required start argument refuses before the guided
        # offer, so no policy can be mutated by a start that cannot run.
        self.assertIn('ceiling must be', output)
        self.assertNotIn('guided setup', output)
        self.assertNotIn('first managed lead start', output)
        self.assertFalse((ws / 'coord' / 'work-policy.json').exists())

    # ---------------------------------------- native setter shim (unit)

    def setter_root(self):
        root = self.case / 'setter-root'
        (root / 'coord').mkdir(parents=True)
        return root

    def mock_runner(self, body):
        path = self.case / 'mock-runner.sh'
        path.write_text(textwrap.dedent(body), encoding='utf-8')
        path.chmod(0o755)
        return str(path)

    def test_setter_shim_unit(self):
        lp = load_tool('guided_policy', 'tools/lead-session-policy.py')
        root = self.setter_root()
        ok = self.mock_runner('''\
            #!/bin/sh
            echo "mode: $2"
            ''')
        applied, message = lp.run_guided_setter(root, ok, ['unio', 'mode', 'fast'])
        self.assertTrue(applied)
        self.assertEqual(message, 'mode: fast')
        no = self.mock_runner('''\
            #!/bin/sh
            echo "unio: tier refuses: cap" >&2
            exit 2
            ''')
        applied, message = lp.run_guided_setter(root, no, ['unio', 'tier', 'medium'])
        self.assertFalse(applied)
        self.assertIn('tier refuses: cap', message)
        slow = self.mock_runner('#!/bin/sh\nsleep 5\n')
        applied, message = lp.run_guided_setter(root, slow, ['unio', 'mode', 'fast'],
                                                timeout=1)
        self.assertFalse(applied)
        self.assertIn('timed out', message)
        for bad in (['unio', 'init', 'codex'], ['unio', 'mode', 'yolo'],
                    ['unio', 'mode'], ['bash', '-c', 'true'],
                    ['unio', 'account', 'a'], ['unio', 'grant', 'x']):
            with self.assertRaises(lp.Refusal):
                lp.run_guided_setter(root, ok, bad)
        for bad_runner in (None, '', 'unio', str(self.case / 'missing.sh')):
            with self.assertRaises(lp.Refusal):
                lp.run_guided_setter(root, bad_runner, ['unio', 'mode', 'fast'])

    # --------------------------------- tracking at managed start (#30)

    def test_setter_shim_track_unit(self):
        lp = load_tool('guided_policy', 'tools/lead-session-policy.py')
        root = self.setter_root()
        ok = self.mock_runner('''\
            #!/bin/sh
            echo "track: $*"
            ''')
        applied, message = lp.run_guided_setter(
            root, ok,
            ['unio', 'track', 'mode', 'lightweight', '--repo', 'octo/app'])
        self.assertTrue(applied)
        self.assertIn('track: track mode lightweight --repo octo/app',
                      message)
        applied, message = lp.run_guided_setter(
            root, ok, ['unio', 'track', 'mode', 'off'])
        self.assertTrue(applied)
        self.assertIn('track: track mode off', message)
        # Exactly the two narrow shapes apply; every other track argv —
        # and every untrusted repo string — refuses before anything runs.
        for bad in (['unio', 'track', 'mode', 'lightweight'],
                    ['unio', 'track', 'mode', 'off', '--repo', 'o/r'],
                    ['unio', 'track', 'mode', 'off', 'extra'],
                    ['unio', 'track', 'mode', 'bogus', '--repo', 'o/r'],
                    ['unio', 'track', 'mode', 'FULL', '--repo', 'o/r'],
                    ['unio', 'track', 'mode', 'full'],
                    ['unio', 'track', 'mode', 'full', '--repo', '..'],
                    ['unio', 'track', 'mode', 'full', '--repo', '.'],
                    ['unio', 'track', 'mode', 'full', '--repo', ''],
                    ['unio', 'track', 'mode', 'full', '--repo',
                     'ow..ner/app'],
                    ['unio', 'track', 'mode', 'full', '--repo', '-o/app'],
                    ['unio', 'track', 'mode', 'full', '--repo', 'o/app;rm'],
                    ['unio', 'track', 'mode', 'full', '--repo', 'o/app `id`'],
                    ['unio', 'track', 'mode', 'full', '--repo',
                     'o/app $(id)'],
                    ['unio', 'track', 'mode', 'full', '--repo', 'a/b/c'],
                    ['unio', 'track', 'mode', 'full', '--repo', 'o/app x'],
                    ['unio', 'track', 'mode', 'full', '--repo', 'o/app\t'],
                    ['unio', 'track', 'mode', 'full', '--repo', 'ó/app'],
                    ['unio', 'track', 'mode', 'full', '--repo', None],
                    ['unio', 'track', 'mode', 'full', '--repo', 'o/app',
                     'extra'],
                    ['unio', 'track', 'mode', 'full', '-repo', 'o/r'],
                    ['unio', 'track', 'preview'],
                    ['unio', 'track', 'apply', '--comment'],
                    ['unio', 'track', 'mode'],
                    # The gate matches the native setter shape: these
                    # destinations are refused exactly like the setter
                    # refuses them, never passed through to a runner.
                    ['unio', 'track', 'mode', 'full', '--repo',
                     'team/name.git'],
                    ['unio', 'track', 'mode', 'full', '--repo',
                     'team.name.git/x'],
                    ['unio', 'track', 'mode', 'full', '--repo',
                     'team/build.'],
                    ['unio', 'track', 'mode', 'full', '--repo',
                     'team/.foo'],
                    ['unio', 'track', 'mode', 'full', '--repo',
                     '.team/foo'],
                    ['unio', 'track', 'mode', 'full', '--repo',
                     'team/-foo'],
                    ['unio', 'track', 'mode', 'full', '--repo',
                     'a' * 100 + '/b'],
                    ['unio', 'track', 'mode', 'full', '--repo',
                     'a/' + 'b' * 100]):
            with self.assertRaises(lp.Refusal):
                lp.run_guided_setter(root, ok, bad)
        # Every planner-proposed destination passes the narrow gate,
        # including the 99-characters-per-part boundary the native
        # setter itself accepts.
        for level in ('lightweight', 'standard', 'full'):
            lp.check_guided_setter_argv(
                ['unio', 'track', 'mode', level, '--repo', 'A-b_c.1/x'])
            lp.check_guided_setter_argv(
                ['unio', 'track', 'mode', level, '--repo',
                 'a' * 99 + '/' + 'b' * 99])

    def test_first_start_tracking_preview_confirm_and_apply(self):
        ws = self.workspace()
        goal = self.goal_file(ws)
        # A mock native runner records the exact argv it receives; no
        # real provider, network or installed track setter is touched.
        log = self.case / 'runner.log'
        runner = self.case / 'mock-native-runner.sh'
        runner.write_text(
            '#!/bin/sh\nprintf \'%%s\\n\' "$*" >> %s\necho "applied: $1"\n'
            % shlex.quote(str(log)), encoding='utf-8')
        runner.chmod(0o755)
        env = dict(self.env)
        env['UNIO_RUNNER'] = str(runner)
        # The installed launcher always re-exports its own UNIO_RUNNER,
        # so the embedded managed lead CLI runs directly here with the
        # mock native runner — the same argv the launcher would pass.
        cmd = [sys.executable, '-I', '-S', '-B',
               str(self.conf_dir / 'lib' / 'lead-session.py'),
               '--project', str(ws)] + self.start_args(ws, goal)[1:]
        feed = ['\n',                 # offer: run guided setup
                'codex\n',            # 1. tools
                'codex\n',            # 2. lead
                '\n',                 # 3. goal: keep the file goal
                '2\n',                # 4. pace balanced
                'tracking\n',         # advanced prompt: type tracking
                'lightweight\n',      # tracking mode
                'octo/app\n',         # tracking destination
                'y\n']                # explicit apply confirmation
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws,
                                      env=env, cmd=cmd)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        # Preview: current versus proposed tracking with the destination.
        self.assertIn('tracking : current unconfigured', output)
        self.assertIn('proposed lightweight — destination octo/app', output)
        self.assertIn('never grants permission, changes the pace or tier',
                      output)
        self.assertIn('$ unio track mode lightweight --repo octo/app',
                      output)
        # The confirmed tracking setter ran exactly once through the
        # existing confirm/apply mechanism with the narrow validated
        # argv (checked against the mock runner's record).
        self.assertIn('applied: unio track mode lightweight --repo octo/app',
                      output)
        self.assertIn('guided setup applied 4 of 4 proposed setting(s)',
                      output)
        lines = log.read_text(encoding='utf-8').splitlines()
        self.assertIn('track mode lightweight --repo octo/app', lines)
        self.assertTrue(all(line.split()[0] in
                            ('mode', 'tier', 'account', 'lead', 'track')
                            for line in lines), lines)
        # The requested goal file and model are unchanged, and the flow
        # itself never writes any tracking state.
        sid = self.owner_session(ws)
        state = self.session_state(ws, sid)
        self.assertEqual(state['model'], MODEL)
        self.assertEqual(state['goal_sha256'],
                         hashlib.sha256(Path(goal).read_bytes()).hexdigest())
        self.assertEqual(Path(goal).read_text(),
                         'deliver the guided setup slice\n')
        self.assertFalse((ws / 'coord' / 'tracking.json').exists())
        self.assertIn('lead session started', output)

    def test_first_start_tracking_destination_change_refused(self):
        # A known configured active different destination with a
        # requested non-off change is refused honestly before any
        # executable track setter is offered: the preview explains the
        # explicit `unio track mode off` then new repository path, no
        # track command is proposed or run, and the existing tracking
        # state stays untouched while the compatible policy setters
        # still apply after confirmation.
        ws = self.workspace()
        (ws / 'coord' / 'tracking.json').write_text(
            json.dumps({'schema_version': 1, 'mode': 'lightweight',
                       'repo': 'octo/app'}) + '\n', encoding='utf-8')
        goal = self.goal_file(ws)
        feed = ['\n', 'codex\n', 'codex\n', '\n', '2\n',
                'tracking\n', 'standard\n', 'octo/app2\n', 'y\n']
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('tracking : current mode lightweight, repo octo/app',
                      output)
        self.assertIn('proposed standard — destination octo/app2', output)
        self.assertIn('destination change refused', output)
        self.assertIn('already configured as octo/app', output)
        self.assertIn('unio track mode off', output)
        self.assertNotIn('$ unio track', output)
        self.assertIn('applied: unio mode balanced', output)
        self.assertIn('applied: unio tier low', output)
        self.assertIn('applied: unio lead codex', output)
        self.assertIn('guided setup applied 3 of 3 proposed setting(s)',
                      output)
        self.assertEqual(
            json.loads((ws / 'coord' / 'tracking.json').read_text()),
            {'schema_version': 1, 'mode': 'lightweight', 'repo': 'octo/app'})
        self.assertIn('lead session started', output)

    def test_first_start_tracking_declined_preserves_everything(self):
        ws = self.workspace()
        goal = self.goal_file(ws)
        feed = ['\n', 'codex\n', 'codex\n', '\n', '2\n',
                'tracking\n', 'lightweight\n', 'octo/app\n', 'n\n']
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('$ unio track mode lightweight --repo octo/app',
                      output)
        self.assertIn('declined; nothing was applied', output)
        self.assertNotIn('applied: ', output)
        self.assertFalse((ws / 'coord' / 'work-policy.json').exists())
        self.assertFalse((ws / 'coord' / 'tracking.json').exists())
        self.assertIn('lead session started', output)
        # The declined track choice never implicitly granted permission
        # or changed the requested pace/tier/model.
        sid = self.owner_session(ws)
        state = self.session_state(ws, sid)
        self.assertEqual(state['model'], MODEL)
        self.assertEqual(state['goal_sha256'],
                         hashlib.sha256(Path(goal).read_bytes()).hexdigest())

    def test_first_start_tracking_off_real_runner_applies(self):
        # Real PTY, real installed engine and real native runner: a
        # confirmed `unio track mode off` proposal from the guided
        # setup applies through the installed setter alongside the
        # compatible policy setters, with no refusal, and the session
        # still starts.
        ws = self.workspace()
        goal = self.goal_file(ws)
        feed = ['\n', 'codex\n', 'codex\n', '\n', '2\n',
                'tracking\n', 'off\n', 'y\n']
        output, status = self.run_pty(self.start_args(ws, goal), feed, ws)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('tracking : current unconfigured', output)
        self.assertIn('proposed off — destination none '
                      '(destination cleared on explicit off)', output)
        self.assertIn('$ unio track mode off', output)
        self.assertIn('applied: unio mode balanced', output)
        self.assertIn('applied: unio tier low', output)
        self.assertIn('applied: unio lead codex', output)
        self.assertIn('applied: unio track mode off', output)
        self.assertIn('guided setup applied 4 of 4 proposed setting(s)',
                      output)
        self.assertNotIn('refused', output)
        self.assertIn('lead session started', output)
        # The applied settings and the exact tracking state are the
        # real native state after the successful apply.
        policy = self.policy(ws)
        self.assertEqual(policy['mode'], 'medium')
        self.assertEqual(policy['tier'], 'low')
        self.assertEqual(policy['lead_agent'], 'codex')
        self.assertEqual(
            json.loads((ws / 'coord' / 'tracking.json').read_text()),
            {'schema_version': 1, 'mode': 'off', 'repo': None})

    # --------------------------- planner flow reuse (in-process unit)

    def test_planner_flow_reuse_banner_and_goal_default(self):
        ob = load_tool('guided_onboarding', 'tools/onboarding.py')
        context = {'root': None,
                   'agents': {'names': ['codex'], 'source': None,
                              'error': None},
                   'current': {'present': False, 'doc': None, 'error': None}}
        inputs = iter(['codex\n', 'codex\n', '\n', '2\n', 'n\n'])
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            with unittest.mock.patch(
                    'builtins.input',
                    lambda prompt='': next(inputs)):
                answers = ob.interactive_answers(
                    context, banner='BANNER-X', goal_default='keep this goal')
        self.assertEqual(answers['goal'], 'keep this goal')
        self.assertIn('BANNER-X', buffer.getvalue())
        self.assertNotIn('unio onboard: read-only plan', buffer.getvalue())
        # An unusable goal default (control characters) is dropped, never
        # trimmed into a different meaning.
        inputs = iter(['codex\n', 'codex\n', 'typed goal\n', '2\n', 'n\n'])
        with contextlib.redirect_stdout(io.StringIO()):
            with unittest.mock.patch(
                    'builtins.input',
                    lambda prompt='': next(inputs)):
                answers = ob.interactive_answers(
                    context, banner='BANNER-X',
                    goal_default='multi\nline goal')
        self.assertEqual(answers['goal'], 'typed goal')
        # The default banner keeps the plain `unio onboard` notice.
        inputs = iter(['codex\n', 'codex\n', 'a goal\n', '2\n', 'n\n'])
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            with unittest.mock.patch(
                    'builtins.input',
                    lambda prompt='': next(inputs)):
                ob.interactive_answers(context)
        self.assertIn('unio onboard: read-only plan; nothing will be '
                      'applied, written or launched.', buffer.getvalue())
        self.assertNotIn('BANNER-X', buffer.getvalue())


if __name__ == '__main__':
    os.environ.setdefault('PYTHONDONTWRITEBYTECODE', '1')
    unittest.main()

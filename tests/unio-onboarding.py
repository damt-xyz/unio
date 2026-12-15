#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Quick-onboarding planner tests (docs/QUICK-ONBOARDING.md).

Offline installed-engine fixtures only: isolated temp installs and fake
agents metadata, never real coord stores, global config or providers.
Proves the read-only `unio onboard` contract: help outside projects,
noninteractive refusal without answers (never hangs), strict bounded
answers JSON, the four owner-ordered questions with descriptions-first
pace choices (driven through a real pseudo-terminal), public
Fast/Balanced/Thorough paces with legacy input normalization, an
explicit lead being one of the selected tools (declared future tools
need no network), managed-Codex AUTO eligibility kept separate from
Unknown capability, canonical fast/balanced/thorough commands with
stored schema-1 values as compatibility data, a conditional proposed-
lead starter prompt with honest independent-lab disclosure, budget
grouping from real account mapping or declared shared groups only,
sequential handoff on one subscription, worker-only lead refusal, a
read-only diagnostic (no setter commands) for unreadable work-policy
or project agents.conf state, Unknowns without invention, opaque goal
text, zero writes/provider calls, deterministic output and installer
embedding parity. The `--superpowers off|plan|task` option is a prompt
preference only: omitted or off is byte-identical to the baseline,
plan/task add one short unverified request to the starter prompt
(brainstorming and writing-plans for planning, or one fitting skill
such as systematic-debugging for the single task) without touching
the goal, commands or any other field, adding no pause and asking
for no reapproval, with strict argument errors and Bash completion.
The optional tracking preference (issue #30 plan integration) is
proven too: strict tracking/tracking_repo answers (both required for
a non-off level, no repo for off, strict OWNER/REPO whitelist matching
the native `unio track mode` setter exactly — 1-99 characters per
part, leading letter or digit, never ending in '.' or '.git', still
rejecting injection, options, control characters, double dots, empty
and dot names), an honest read-only coord/tracking.json read (missing
means the unconfigured local default off; malformed proposes no track
command), one plan-only `unio track mode` proposal with a clear
destination, a known configured active different destination with a
requested non-off change refused honestly before any executable
setter is offered (explicit `unio track mode off` then the new
repository, neither run) while same-repo level changes and explicit
off still propose their one command, an unselected tracking leaving
the default output unchanged, pace names accepted case-insensitively
beside the menu numbers, and tracking chosen interactively only by
typing 'tracking' at the existing advanced prompt (Enter/y/n paths
unchanged, skip is the default, Fast only suggests Lightweight in
text).
"""
import json
import os
import pty
import select
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOTE = ('plan only; nothing was applied, written or launched; provider '
        'calls 0; this does not claim authorization, readiness or acceptance')

# Test fixtures must live outside any real Unio project: an ambient
# TMPDIR/TEMP/TMP inside a coord/+wt/ layout would make the planner's
# read-only project walk-up find the real project and read its coord
# state instead of the isolated fixtures.
for _temp_var in ('TMPDIR', 'TEMP', 'TMP'):
    os.environ.pop(_temp_var, None)


def tree_digest(path):
    """Deterministic digest of a directory tree (files, links, modes)."""
    path = Path(path)
    items = []
    for child in sorted(path.rglob('*')):
        rel = str(child.relative_to(path))
        if child.is_symlink():
            items.append((rel, 'link', os.readlink(child)))
        elif child.is_file():
            items.append((rel, 'file', child.read_bytes()))
        else:
            items.append((rel, 'dir', None))
    return items


class Onboarding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='onboarding install ')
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
            prefix='onboarding case ', dir=self.__class__.env['TMPDIR'])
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
        self.write_conf('mock=bash -c "exit 0"\n'
                        'codex=codex exec x\n'
                        'claude=claude -p\n')

    def write_conf(self, text):
        (self.conf_dir / 'agents.conf').write_text(text, encoding='utf-8')

    def call(self, args, code=0, env=None, cwd=None, stdin=subprocess.DEVNULL,
             timeout=60):
        p = subprocess.run(args, cwd=cwd or self.case, env=env or self.env,
                           capture_output=True, text=True, timeout=timeout,
                           stdin=stdin)
        if code is not None:
            self.assertEqual(p.returncode, code,
                             (args, p.stdout[-4000:], p.stderr[-2000:]))
        return p

    def unio(self, *args, code=0, env=None, cwd=None, **kwargs):
        return self.call([self.engine, *args], code=code, env=env,
                         cwd=cwd or self.case, **kwargs)

    def answers(self, doc, name='answers.json'):
        path = self.case / name
        if isinstance(doc, (dict, list)):
            path.write_text(json.dumps(doc), encoding='utf-8')
        else:
            path.write_text(doc, encoding='utf-8')
        return str(path)

    def plan(self, doc, code=0, as_json=True, name='answers.json',
             superpowers=None, **kwargs):
        args = ['onboard', '--answers', self.answers(doc, name)]
        if as_json:
            args.append('--json')
        if superpowers is not None:
            args += ['--superpowers', superpowers]
        p = self.unio(*args, code=code, **kwargs)
        return (json.loads(p.stdout) if as_json and code == 0 else p)

    def basic(self, **extra):
        doc = {'schema_version': 1, 'tools': ['codex', 'claude'],
               'lead': 'recommend', 'goal': 'build a demo site',
               'pace': 'balanced'}
        doc.update(extra)
        return doc

    # ------------------------------------------------------------ surfaces

    def test_help_outside_project(self):
        p = self.unio('onboard', '--help')
        self.assertIn('usage: unio onboard [--answers FILE] [--json]', p.stdout)
        self.assertIn('Plan only', p.stdout)
        self.assertIn('docs/QUICK-ONBOARDING.md', p.stdout)
        self.assertNotIn('Unknown', p.stdout.splitlines()[0])
        help_text = self.unio('help').stdout
        self.assertIn('unio onboard [--answers FILE] [--json]', help_text)
        self.assertIn('docs/QUICK-ONBOARDING.md', help_text)
        starters = (ROOT / 'docs' / 'ai' / 'NEW-USER-STARTERS.md').read_text(
            encoding='utf-8')
        self.assertIn('unio onboard', starters)

    def test_completion_registers_onboard(self):
        self.assertEqual(self.complete(['unio', 'onboard', '']),
                         ['--answers', '--json', '--superpowers', '--help'])
        self.assertEqual(self.complete(['unio', 'onboard', '--json', '']),
                         ['--answers', '--json', '--superpowers', '--help'])
        self.assertEqual(
            self.complete(['unio', 'onboard', '--superpowers', '']),
            ['off', 'plan', 'task'])

    def complete(self, words):
        script = (self.install / 'completion' / 'unio').read_text(encoding='utf-8')
        quoted = ' '.join("'%s'" % w.replace("'", "'\\''") for w in words)
        prog = ('%s\nCOMP_WORDS=(%s)\nCOMP_CWORD=%d\nCOMPREPLY=()\n_unio\n'
                "printf '%%s\\n' \"${COMPREPLY[@]}\"\n"
                % (script, quoted, len(words) - 1))
        p = subprocess.run(['bash'], input=prog, capture_output=True, text=True,
                          env=self.env, cwd=self.case, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return [line for line in p.stdout.splitlines() if line]

    def test_noninteractive_without_answers_never_hangs(self):
        start = time.monotonic()
        p = self.unio('onboard', code=2)
        self.assertLess(time.monotonic() - start, 30)
        self.assertIn('--answers', p.stderr)
        self.assertIn('not waiting for input', p.stderr)
        self.assertEqual(p.stdout, '')

    def test_unsupported_arguments(self):
        for bad in (['onboard', '--json', '--json'], ['onboard', 'extra'],
                    ['onboard', '--answers'], ['onboard', '--bogus']):
            p = self.unio(*bad, code=2)
            self.assertIn('unio onboard:', p.stderr)

    # ------------------------------------------------- superpowers option

    def test_superpowers_help_is_discoverable(self):
        # Earlier usage substrings are preserved and the new option is
        # explained in both the helper's --help and the native help.
        p = self.unio('onboard', '--help')
        self.assertIn('usage: unio onboard [--answers FILE] [--json] '
                      '[--superpowers off|plan|task]', p.stdout)
        self.assertIn('--superpowers off|plan|task is a prompt preference '
                      'only', p.stdout)
        self.assertIn('https://github.com/obra/superpowers', p.stdout)
        self.assertIn('systematic-debugging', p.stdout)
        self.assertIn('requests, not activation', p.stdout)
        help_text = self.unio('help').stdout
        self.assertIn('unio onboard [--answers FILE] [--json] '
                      '[--superpowers off|plan|task]', help_text)
        self.assertIn('--superpowers off|plan|task is a prompt', help_text)
        self.assertIn('preference only (no saved preference,', help_text)

    def test_main_help_has_one_onboard_synopsis(self):
        # Regression: a stale regeneration once left a second, outdated
        # `unio onboard` entry in the installed main help even though
        # embed-onboarding.py --check exited 0.
        help_text = self.unio('help').stdout
        synopsis = ('  unio onboard [--answers FILE] [--json] '
                    '[--superpowers off|plan|task]')
        self.assertEqual([line for line in help_text.splitlines()
                          if line.startswith('  unio onboard ')], [synopsis])
        # The main help stays scannable: the detailed explanation and the
        # source link live in the docs and in unio onboard --help.
        self.assertNotIn('https://github.com/obra/superpowers', help_text)
        installer = (ROOT / 'unio-install.sh').read_text(encoding='utf-8')
        self.assertEqual([line for line in installer.splitlines()
                          if line.startswith('  unio onboard ')], [synopsis])

    def test_superpowers_omitted_equals_off(self):
        # Omitted and explicit off are byte-identical to each other (and
        # to the pre-option baseline output shape): no new keys, no
        # Superpowers text anywhere.
        doc = self.basic()
        for extra in (None, ['--superpowers', 'off'],
                     ['--superpowers=off']):
            args = ['onboard', '--answers', self.answers(doc, 'a.json'),
                    '--json']
            if extra:
                args += extra
            p = self.unio(*args, code=0)
            self.assertNotIn('Superpowers', p.stdout)
            self.assertNotIn('superpowers', p.stdout)
            if extra is None:
                baseline_json = p.stdout
                baseline_text = self.unio(
                    'onboard', '--answers', self.answers(doc, 'b.json')
                ).stdout
            else:
                self.assertEqual(p.stdout, baseline_json)
        off_text = self.unio('onboard', '--answers',
                              self.answers(doc, 'c.json'), '--superpowers=off'
                              ).stdout
        self.assertEqual(off_text, baseline_text)
        plan = json.loads(baseline_json)
        self.assertEqual(sorted(plan), sorted(
            ['schema_version', 'kind', 'diagnostic', 'plan_only', 'applied',
             'writes', 'provider_calls', 'note', 'project', 'detected',
             'current', 'answers', 'proposed', 'commands', 'starter_prompt',
             'unknowns', 'notes']))

    def request_line(self, off_prompt, prompt):
        # The one line present only with the option is the request.
        extra = [line for line in prompt.splitlines()
                 if line not in off_prompt.splitlines()]
        self.assertEqual(len(extra), 1, extra)
        return extra[0]

    def test_superpowers_plan_request_in_starter_prompt(self):
        # Behavior: one optional, unverified, planning-only request that
        # keeps existing approvals in force and adds no pause.
        doc = self.basic()
        off = self.plan(doc)['starter_prompt']
        plan = self.plan(doc, superpowers='plan')['starter_prompt']
        self.assertLessEqual(len(plan) - len(off), 450)
        request = self.request_line(off, plan)
        for needle in ('Superpowers', 'brainstorming', 'writing-plans',
                       'unverified', 'normal Unio workflow'):
            self.assertIn(needle, request)
        self.assertIn('Unio approvals and instructions', request)
        self.assertIn('Do not pass this request to workers', request)
        self.assertNotIn('http', request)
        self.assertNotIn('wait', request.lower())
        self.assertNotIn('stop', request.lower())
        # The request is distinct from the task variant and absent there.
        self.assertNotIn('systematic-debugging', request)

    def test_superpowers_task_request_in_starter_prompt(self):
        # Behavior: one optional, unverified request for one fitting
        # skill for the single task, delegated at most once.
        doc = self.basic(goal='fix the flaky worker-attach test')
        off = self.plan(doc)['starter_prompt']
        task = self.plan(doc, superpowers='task')['starter_prompt']
        self.assertLessEqual(len(task) - len(off), 450)
        request = self.request_line(off, task)
        for needle in ('Superpowers', 'systematic-debugging', 'unverified',
                       'normal Unio workflow'):
            self.assertIn(needle, request)
        self.assertIn('single task in the goal', request)
        self.assertIn('once in its assignment', request)
        self.assertIn('Do not carry it to other tasks', request)
        self.assertNotIn('http', request)
        self.assertNotIn('wait', request.lower())
        self.assertNotIn('stop', request.lower())
        self.assertNotIn('brainstorming', request)
        self.assertNotIn('writing-plans', request)

    def test_superpowers_plan_and_task_prompts_are_distinct(self):
        doc = self.basic()
        off = self.plan(doc)['starter_prompt']
        planned = self.plan(doc, name='p.json', superpowers='plan')
        tasked = self.plan(doc, name='t.json', superpowers='task')
        self.assertNotEqual(off, planned['starter_prompt'])
        self.assertNotEqual(off, tasked['starter_prompt'])
        self.assertNotEqual(planned['starter_prompt'],
                            tasked['starter_prompt'])
        # The request is the only difference: goal stays verbatim and
        # separate, native commands and the rest of the plan are equal.
        self.assertIn('Goal (owner text, verbatim):\n' + doc['goal'],
                      planned['starter_prompt'])
        self.assertIn('Goal (owner text, verbatim):\n' + doc['goal'],
                      tasked['starter_prompt'])
        for variant in (planned, tasked):
            self.assertEqual(variant['commands'], self.plan(doc)['commands'])
            self.assertEqual(variant['answers'], self.plan(doc)['answers'])
            self.assertEqual(variant['unknowns'], self.plan(doc)['unknowns'])
            self.assertEqual(variant['notes'], self.plan(doc)['notes'])
            self.assertEqual(variant['proposed'], self.plan(doc)['proposed'])

    def test_superpowers_request_in_text_and_json_views(self):
        doc = self.basic()
        plan = self.plan(doc, superpowers='plan')
        text = self.unio('onboard', '--answers', self.answers(doc),
                         '--superpowers', 'plan').stdout
        self.assertIn('-----BEGIN STARTER PROMPT-----', text)
        for line in plan['starter_prompt'].splitlines():
            self.assertIn(line, text)

    def test_superpowers_argument_errors(self):
        doc = self.basic()
        for bad in (['onboard', '--answers', self.answers(doc),
                     '--superpowers'],
                    ['onboard', '--answers', self.answers(doc),
                     '--superpowers', 'bogus'],
                    ['onboard', '--answers', self.answers(doc),
                     '--superpowers', ''],
                    ['onboard', '--answers', self.answers(doc),
                     '--superpowers', 'PLAN'],
                    ['onboard', '--answers', self.answers(doc),
                     '--superpowers=maybe'],
                    ['onboard', '--answers', self.answers(doc),
                     '--superpowers', 'plan', '--superpowers', 'task'],
                    ['onboard', '--answers', self.answers(doc),
                     '--superpowers=plan', '--superpowers=off']):
            p = self.unio(*bad, code=2)
            self.assertIn('unio onboard:', p.stderr)
            self.assertIn('--superpowers', p.stderr)
            self.assertEqual(p.stdout, '')
        missing = self.unio('onboard', '--answers', self.answers(doc),
                            '--superpowers', code=2)
        self.assertIn('requires a value (off, plan or task)', missing.stderr)
        invalid = self.unio('onboard', '--answers', self.answers(doc),
                            '--superpowers', 'bogus', code=2)
        self.assertIn('invalid --superpowers value: bogus', invalid.stderr)
        self.assertIn('choose off, plan or task', invalid.stderr)
        self.assertIn('usage: unio onboard', invalid.stderr)
        # Both accepted spellings produce the same plan.
        first = self.unio('onboard', '--answers', self.answers(doc, 'a.json'),
                          '--superpowers', 'task', '--json', code=0)
        second = self.unio('onboard', '--answers', self.answers(doc, 'b.json'),
                           '--superpowers=task', '--json', code=0)
        self.assertEqual(first.stdout, second.stdout)

    def test_superpowers_interactive_uses_same_builder(self):
        feed = ['codex claude\n', 'recommend\n', 'build a demo site\n',
                '2\n', 'unknown\n', 'n\n']
        output, status = self.run_pty(['onboard', '--superpowers', 'plan'],
                                      feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('brainstorming and writing-plans', output)
        filed = self.plan(self.basic(), superpowers='plan')
        self.assertIn(filed['starter_prompt'].splitlines()[-1], output)

    # ------------------------------------------------------ answers bounds

    def test_malformed_answers_rejected(self):
        cases = [
            '{"schema_version": 1, "goal": "x", "goal": "y"}',      # duplicate key
            '{"schema_version": 1, "bogus": true}',                 # unknown key
            '{"schema_version": 2}',                               # bad schema
            '{}',                                                 # missing schema
            '{"schema_version": 1, "tools": "codex"}',             # wrong type
            '{"schema_version": 1, "tools": []}',                   # empty tools
            '{"schema_version": 1, "tools": ["codex", "codex"]}',   # duplicate
            '{"schema_version": 1, "tools": ["a/b"]}',              # path char
            '{"schema_version": 1, "tools": ["-x"]}',               # dash name
            '{"schema_version": 1, "goal": "x\\u0007y"}',           # control char
            '{"schema_version": 1, "goal": "' + 'g' * 4097 + '"}',  # oversize
            '{"schema_version": 1, "pace": "quick"}',              # bad pace
            '{"schema_version": 1, "tier": "huge"}',                # bad tier
            '{"schema_version": 1, "lead_plus_worker": "yes"}',     # not bool
            '{"schema_version": 1, "shared_groups": {"a b": "g"}}',  # bad label
            'not json at all',
            '[]',
        ]
        for text in cases:
            p = self.unio('onboard', '--answers', self.answers(text),
                           '--json', code=2)
            self.assertIn('unio onboard:', p.stderr)

    def test_answers_file_failures_honest(self):
        missing = self.unio('onboard', '--answers',
                            str(self.case / 'no such file.json'), code=2)
        self.assertIn('cannot read answers file', missing.stderr)
        oversize = self.case / 'big.json'
        oversize.write_text('{"schema_version": 1, "goal": "' + 'x' * 70000
                           + '"}', encoding='utf-8')
        p = self.unio('onboard', '--answers', str(oversize), code=2)
        self.assertIn('exceeds bound', p.stderr)

    def test_answers_path_with_spaces(self):
        doc = self.basic()
        path = self.answers(doc, name='my answers with spaces.json')
        p = self.unio('onboard', '--answers', path, '--json', code=0)
        self.assertEqual(json.loads(p.stdout)['kind'], 'onboarding-plan')

    # ------------------------------------------------------------- paces

    def test_public_and_legacy_pace_inputs_normalize(self):
        expected = {'fast': ('fast', 'yolo'), 'yolo': ('fast', 'yolo'),
                    'balanced': ('balanced', 'medium'),
                    'medium': ('balanced', 'medium'),
                    'thorough': ('thorough', 'safe'), 'safe': ('thorough', 'safe')}
        for raw, (pace, mode) in expected.items():
            doc = self.basic(pace=raw)
            plan = self.plan(doc)
            self.assertEqual(plan['proposed']['pace'], pace, raw)
            self.assertEqual(plan['proposed']['stored_mode'], mode, raw)
            self.assertIn(plan['proposed']['pace'].capitalize(),
                          plan['starter_prompt'])

    def test_descriptions_before_labels_in_help_and_prompt(self):
        # Each pace description leads with the human description and puts
        # the label after it, per the frozen contract wording.
        for pace, description in (
                ('fast', 'Build quickly — Fast'),
                ('balanced', 'Keep a balance — Balanced'),
                ('thorough', 'Check thoroughly — Thorough')):
            plan = self.plan(self.basic(pace=pace))
            self.assertIn(description, plan['starter_prompt'])
            self.assertLess(plan['starter_prompt'].index(description),
                            plan['starter_prompt'].index(
                                description.split(' — ')[1] + ':'))
        # The interactive question shows all three descriptions before the
        # choice prompt (exercised through a real pty below).

    def test_commands_use_canonical_public_paces(self):
        # The baseline now accepts fast/balanced/thorough argv; fresh
        # plans must not promote the legacy yolo command, while the
        # stored schema-1 value stays compatibility data.
        for pace, stored in (('fast', 'yolo'), ('balanced', 'medium'),
                             ('thorough', 'safe')):
            plan = self.plan(self.basic(pace=pace))
            shells = [c['shell'] for c in plan['commands']]
            self.assertIn('unio mode ' + pace, shells, pace)
            self.assertNotIn('unio mode ' + stored, shells, pace)
            self.assertEqual(plan['proposed']['stored_mode'], stored)
            self.assertNotIn('unio mode yolo', plan['starter_prompt'])
        joined = ' '.join(self.plan(self.basic(pace='fast'))['notes'])
        self.assertIn('canonical public pace', joined)
        self.assertIn('compatibility data', joined)
        self.assertNotIn('unio mode yolo',
                         self.unio('onboard', '--help').stdout)

    def test_starter_prompt_is_conditional_and_honest(self):
        plan = self.plan(self.basic())
        prompt = plan['starter_prompt']
        self.assertIn('proposed lead', prompt)
        self.assertNotIn('registered lead', prompt)
        self.assertIn('this plan is not applied yet', prompt)
        self.assertIn('Inspect the current instructions and settings',
                      prompt)
        self.assertIn('do only authorized setup', prompt)
        self.assertIn('do not start nested sessions', prompt)
        self.assertIn('do not assume this plan was accepted', prompt)
        # The first slice follows the project's lead/worker policy; an
        # inline local trial is conditional, not universal.
        self.assertIn("follow the project's lead/worker policy", prompt)
        self.assertIn('When inline work is allowed', prompt)
        self.assertIn('When delegation is required', prompt)
        self.assertIn('Independent-lab review', prompt)

    def test_independent_lab_gap_disclosed_on_one_and_multiple_budgets(self):
        # One shared budget does not establish a single AI lab; reviewer and
        # lab independence stay Unknown and the gap is disclosed honestly.
        plan = self.plan(self.basic(
            shared_groups={'codex': 'chatgpt', 'claude': 'chatgpt'}))
        self.assertIn('all mapped routes share one budget group',
                      plan['starter_prompt'])
        self.assertIn('does not establish a single AI lab',
                      plan['starter_prompt'])
        self.assertIn('stay Unknown', plan['starter_prompt'])
        self.assertIn('disclosed honestly', plan['starter_prompt'])
        self.assertIn('a shared budget does not establish a single AI lab',
                      ' '.join(plan['notes']))
        self.assertIn('reasoning effort, work pace, coordination slots and '
                      'independent AI labs are separate',
                      ' '.join(plan['notes']))
        # Multiple declared budget groups do not establish independent AI
        # labs by themselves either.
        multi = self.plan(self.basic(
            shared_groups={'codex': 'acct-a', 'claude': 'acct-b'}))
        self.assertFalse(multi['proposed']['single_budget'])
        self.assertFalse(multi['proposed']['sequential_handoff'])
        self.assertIn('multiple declared budget groups',
                      multi['starter_prompt'])
        self.assertIn('does not establish independent AI labs by itself',
                      multi['starter_prompt'])
        self.assertIn('stay Unknown', multi['starter_prompt'])
        # Unknown grouping never claims an independent lab either.
        plan = self.plan(self.basic())
        self.assertIn('Independent-lab review: Unknown',
                      plan['starter_prompt'])

    # ------------------------------------------------- budgets and groups

    def test_declared_shared_groups_one_budget_sequential(self):
        plan = self.plan(self.basic(
            shared_groups={'codex': 'chatgpt', 'claude': 'chatgpt'}))
        proposed = plan['proposed']
        self.assertTrue(proposed['single_budget'])
        self.assertTrue(proposed['sequential_handoff'])
        self.assertEqual(proposed['workflows_per_budget'], 1)
        self.assertEqual(proposed['budget_groups'],
                         {'codex': 'chatgpt', 'claude': 'chatgpt'})
        shells = [c['shell'] for c in plan['commands']]
        self.assertIn('unio account codex chatgpt', shells)
        self.assertIn('unio account claude chatgpt', shells)
        joined = ' '.join(plan['notes'])
        self.assertIn('close/retire the lead session', joined)
        self.assertIn('release its reservation', joined)
        self.assertIn('re-register', joined)
        self.assertIn('never kill its CLI', joined)
        self.assertFalse(any('kill' in s and s.startswith('unio kill')
                              for s in shells))

    def test_unknown_groups_are_not_invented(self):
        plan = self.plan(self.basic())  # no mapping, no declaration
        proposed = plan['proposed']
        self.assertFalse(proposed['single_budget'])
        self.assertFalse(proposed['sequential_handoff'])
        self.assertEqual(proposed['budget_groups'],
                         {'codex': None, 'claude': None})
        self.assertTrue(any('budget group for claude: Unknown' in u
                            for u in plan['unknowns']))
        self.assertTrue(any('declare shared_groups' in u
                            for u in plan['unknowns']))

    def test_real_account_mapping_derives_budget(self):
        self.init_project()
        # The real existing account mapping is the native work-policy
        # state. (`unio account` itself hits a pre-existing engine bug in
        # this environment, unrelated to this slice; the state file is
        # the authoritative mapping this planner must read.)
        (self.coord / 'work-policy.json').write_text(json.dumps({
            'schema_version': 1, 'mode': 'medium', 'tier': 'low',
            'lead_agent': 'mock', 'accounts': {'mock': 'shared'}}),
            encoding='utf-8')
        doc = {'schema_version': 1, 'tools': ['mock'], 'lead': 'mock',
               'goal': 'improve the docs', 'pace': 'thorough'}
        plan = self.plan(doc, cwd=self.repo)
        self.assertEqual(plan['proposed']['budget_groups'], {'mock': 'shared'})
        self.assertTrue(plan['proposed']['single_budget'])
        self.assertTrue(plan['proposed']['sequential_handoff'])
        self.assertEqual(plan['proposed']['lead'], 'mock')
        self.assertEqual(plan['proposed']['lead_source'], 'answers')

    def test_lead_counts_toward_the_one_workflow_budget(self):
        plan = self.plan(self.basic(
            shared_groups={'codex': 'chatgpt', 'claude': 'chatgpt'}))
        self.assertIn('including the lead', plan['starter_prompt'])
        self.assertEqual(plan['proposed']['workflows_per_budget'], 1)

    def test_lead_plus_worker_is_preference_only(self):
        plan = self.plan(self.basic(
            shared_groups={'codex': 'chatgpt', 'claude': 'chatgpt'},
            lead_plus_worker=True))
        self.assertTrue(plan['proposed']['lead_plus_worker_preference'])
        joined = ' '.join(plan['notes'])
        self.assertIn('one-use 15-minute consent', joined)
        self.assertIn('never precreated or persisted', joined)
        self.assertFalse(any(c['shell'].startswith('unio lead-budget')
                             for c in plan['commands']))

    # --------------------------------------------------------------- lead

    def test_worker_only_routes_cannot_lead(self):
        for name in ('copilot', 'perplexity', 'glm-free', 'zen-helper'):
            p = self.unio('onboard', '--answers',
                          self.answers(self.basic(lead=name)), '--json', code=2)
            self.assertIn('worker-only route cannot be lead', p.stderr)

    def test_recommendation_deferred_until_goal(self):
        plan = self.plan(self.basic())  # lead: recommend, goal known
        self.assertEqual(plan['proposed']['lead'], 'codex')
        self.assertEqual(plan['proposed']['lead_source'], 'recommended')
        # Deterministic preference: codex before claude even if reversed.
        plan2 = self.plan(self.basic(tools=['claude', 'codex']))
        self.assertEqual(plan2['proposed']['lead'], 'codex')

    def test_no_eligible_lead_stays_unknown(self):
        plan = self.plan({'schema_version': 1, 'tools': ['copilot'],
                          'lead': 'recommend', 'goal': 'chores',
                          'pace': 'fast'})
        self.assertIsNone(plan['proposed']['lead'])
        self.assertEqual(plan['proposed']['lead_source'], 'Unknown')
        self.assertTrue(any('lead: Unknown' in u for u in plan['unknowns']))

    def test_explicit_lead_must_be_a_selected_tool(self):
        # Selected tools [codex] plus explicit lead claude used to build
        # an impossible plan (init codex, lead claude, no group for the
        # lead); it must be a clear actionable error instead.
        p = self.unio('onboard', '--answers',
                      self.answers(self.basic(tools=['codex'],
                                              lead='claude')),
                      '--json', code=2)
        self.assertIn('explicit lead must be one of the selected tools',
                      p.stderr)
        self.assertIn('codex', p.stderr)
        self.assertIn('add it to the tools answer', p.stderr)
        self.assertEqual(p.stdout, '')

    def test_declared_future_tool_can_be_named_lead(self):
        # Naming an explicitly declared but unconfigured future tool
        # needs no network, auth or probe; it is only flagged as not
        # present in the agents metadata.
        plan = self.plan(self.basic(tools=['codex', 'futuretool'],
                                    lead='futuretool'))
        self.assertEqual(plan['proposed']['lead'], 'futuretool')
        self.assertEqual(plan['proposed']['lead_source'], 'answers')
        self.assertTrue(any('not present in agents metadata' in u
                            and 'futuretool' in u
                            for u in plan['unknowns']))

    def test_existing_lead_outside_selected_tools_surfaced(self):
        # An existing lead outside a newly explicit selected list is
        # surfaced as an unresolved conflict, never silently kept in an
        # impossible plan.
        self.init_project()
        self.unio('lead', 'mock', cwd=self.repo)
        doc = {'schema_version': 1, 'tools': ['codex'], 'goal': 'x',
               'pace': 'fast'}
        plan = self.plan(doc, cwd=self.repo)
        self.assertIsNone(plan['proposed']['lead'])
        self.assertEqual(plan['proposed']['lead_source'], 'Unknown')
        joined = ' '.join(plan['unknowns'])
        self.assertIn('existing lead mock', joined)
        self.assertIn('not among the selected tools', joined)
        self.assertIn('add it to the tools answer', joined)
        shells = [c['shell'] for c in plan['commands']]
        self.assertFalse(any(s.startswith('unio lead') for s in shells))

    def test_existing_lead_inside_selected_tools_preserved(self):
        self.init_project()
        self.unio('lead', 'mock', cwd=self.repo)
        doc = {'schema_version': 1, 'tools': ['mock', 'codex'],
               'goal': 'x', 'pace': 'fast'}
        plan = self.plan(doc, cwd=self.repo)
        self.assertEqual(plan['proposed']['lead'], 'mock')
        self.assertEqual(plan['proposed']['lead_source'], 'existing')

    # ------------------------------------------------------- auto effort

    def test_auto_effort_eligibility_separate_from_capability(self):
        # A configured codex route line proves neither an installed
        # managed command nor advertised model efforts; eligibility and
        # capability stay separate and no agent is run to discover it.
        plan = self.plan(self.basic(lead='codex'))
        auto = plan['proposed']['auto_effort']
        self.assertTrue(auto['eligible'])
        self.assertTrue(auto['route_command_in_metadata'])
        self.assertEqual(auto['capability'], 'Unknown')
        self.assertIn('proves neither an installed managed command nor '
                      'advertised model efforts', auto['note'])
        self.assertIn('protocol compatibility or ownership', auto['note'])
        self.assertIn('no configured agent is run to discover it',
                      auto['note'])
        self.assertIn('explicit work kinds', auto['note'])
        self.assertIn('manually recorded terminal wakeups', auto['note'])
        self.assertIn('no automatic planning detector', auto['note'])
        self.assertIn('hands-free scheduler', auto['note'])
        self.assertIn('unmanaged TUI adoption', auto['note'])
        self.assertIn('a pasted prompt never launches a nested managed '
                      'lead', auto['note'])
        text = json.dumps(plan)
        self.assertNotIn('verified by version', text)

    def test_auto_effort_other_backend_distinct_from_unverified_codex(self):
        plan = self.plan(self.basic(lead='claude'))
        auto = plan['proposed']['auto_effort']
        self.assertFalse(auto['eligible'])
        self.assertEqual(auto['capability'], 'Unknown')
        self.assertIn('unsupported fixed backend', auto['note'])
        self.assertIn('distinct from unverified Codex capability',
                      auto['note'])

        self.write_conf('claude=claude -p\n')  # codex route absent
        plan = self.plan(self.basic(lead='codex'))
        auto = plan['proposed']['auto_effort']
        # Eligibility is route-level, not metadata-presence-level.
        self.assertTrue(auto['eligible'])
        self.assertFalse(auto['route_command_in_metadata'])
        self.assertEqual(auto['capability'], 'Unknown')
        self.assertIn('no codex route command is present', auto['note'])

        plan = self.plan({'schema_version': 1, 'tools': ['copilot'],
                          'lead': 'recommend', 'goal': 'chores',
                          'pace': 'fast'})
        auto = plan['proposed']['auto_effort']
        self.assertFalse(auto['eligible'])
        self.assertIn('unresolved lead', auto['note'])

    # ---------------------------------------------------------- unknowns

    def test_unknowns_without_invention(self):
        plan = self.plan(self.basic())
        unknowns = ' '.join(plan['unknowns'])
        for fragment in ('capacity/allowance', 'authentication/login',
                        'effective model/effort', 'reviewer availability',
                        'project review policy'):
            self.assertIn(fragment, unknowns)
        self.assertIn('Unknown', unknowns)
        text = json.dumps(plan)
        self.assertNotIn('gpt-5', text.lower())
        self.assertNotIn('quota ok', text.lower())

    def test_unconfigured_tools_flagged(self):
        plan = self.plan(self.basic(tools=['codex', 'zzz']))
        self.assertTrue(any('not present in agents metadata' in u
                            and 'zzz' in u for u in plan['unknowns']))

    def test_missing_agents_conf_honest(self):
        (self.conf_dir / 'agents.conf').unlink()
        plan = self.plan(self.basic())
        self.assertEqual(plan['detected']['agents'], [])
        self.assertIn('no agents.conf', plan['detected']['error'])
        self.assertEqual(plan['detected']['source'], None)

    # ------------------------------------------------- opaque goal text

    def test_goal_text_is_opaque_data(self):
        poison = ('build "$(rm -rf /tmp/unio-ob-sentinel)" '
                  '`id` && echo pwned; cat /etc/passwd')
        plan = self.plan(self.basic(goal=poison))
        self.assertIn(poison, plan['starter_prompt'])
        self.assertEqual(plan['answers']['goal'], poison)
        for command in plan['commands']:
            self.assertNotIn('rm -rf', command['shell'])
            self.assertNotIn('sentinel', command['shell'])
        self.assertFalse(Path('/tmp/unio-ob-sentinel').exists())

    # -------------------------------------------------- existing project

    def init_project(self):
        self.project = self.case / 'project'
        self.repo = self.project / 'repo'
        self.repo.mkdir(parents=True)
        self.call(['git', 'init', '-q', '-b', 'dev'], cwd=self.repo)
        (self.repo / 'baseline.txt').write_text('baseline\n')
        self.call(['git', 'add', 'baseline.txt'], cwd=self.repo)
        self.call(['git', 'commit', '-qm', 'initial'], cwd=self.repo)
        self.unio('init', 'mock', cwd=self.repo)
        self.coord = self.project / 'coord'

    def test_existing_choices_preserved_when_unspecified(self):
        self.init_project()
        self.unio('mode', 'safe', cwd=self.repo)
        self.unio('tier', 'medium', cwd=self.repo)
        self.unio('lead', 'mock', cwd=self.repo)
        doc = {'schema_version': 1, 'goal': 'keep going'}
        plan = self.plan(doc, cwd=self.repo)
        self.assertEqual(plan['current']['mode'], 'safe')
        self.assertEqual(plan['current']['public_pace'], 'thorough')
        self.assertEqual(plan['current']['tier'], 'medium')
        self.assertEqual(plan['current']['lead'], 'mock')
        proposed = plan['proposed']
        self.assertEqual(proposed['pace'], 'thorough')
        self.assertEqual(proposed['pace_source'], 'existing')
        self.assertEqual(proposed['tier'], 'medium')
        self.assertEqual(proposed['tier_source'], 'existing')
        self.assertEqual(proposed['lead'], 'mock')
        self.assertEqual(proposed['lead_source'], 'existing')
        self.assertEqual(plan['commands'], [])

    def test_new_project_defaults_balanced_conservative(self):
        plan = self.plan({'schema_version': 1, 'goal': 'start something'})
        proposed = plan['proposed']
        self.assertEqual(proposed['pace'], 'balanced')
        self.assertEqual(proposed['pace_source'], 'default')
        self.assertEqual(proposed['tier'], 'low')
        self.assertEqual(proposed['tier_source'], 'default')
        self.assertEqual(proposed['workflows_per_budget'], 1)

    def test_unreadable_policy_is_diagnostic_not_default_setters(self):
        # A malformed current work-policy must not become an invented
        # default setter sequence: the plan is a read-only diagnostic
        # with unresolved state and no setting-changing commands.
        self.init_project()
        (self.coord / 'work-policy.json').write_text('{not json',
                                                     encoding='utf-8')
        doc = {'schema_version': 1, 'goal': 'keep going'}
        plan = self.plan(doc, cwd=self.repo)
        self.assertTrue(plan['project']['inside_project'])
        self.assertTrue(plan['diagnostic'])
        self.assertIn('unreadable work-policy.json',
                      plan['current']['error'])
        proposed = plan['proposed']
        self.assertIsNone(proposed['pace'])
        self.assertEqual(proposed['pace_source'], 'unresolved')
        self.assertIsNone(proposed['stored_mode'])
        self.assertIsNone(proposed['tier'])
        self.assertEqual(proposed['tier_source'], 'unresolved')
        self.assertIsNone(proposed['workflows_per_budget'])
        self.assertEqual(plan['commands'], [])
        joined = ' '.join(plan['unknowns'])
        self.assertIn('current work-policy: unresolved', joined)
        self.assertIn('no setting-changing commands', joined)
        self.assertIn('reconcile', joined)
        self.assertIn('reconcile coord/work-policy.json',
                      ' '.join(plan['notes']))
        text = self.unio('onboard', '--answers', self.answers(doc),
                         cwd=self.repo).stdout
        self.assertIn('read-only diagnostic plan', text)
        self.assertIn('plan only, NOT run', text)
        self.assertNotIn('$ unio mode', text)
        self.assertNotIn('$ unio tier', text)
        self.assertNotIn('$ unio lead', text)
        self.assertNotIn('$ unio account', text)

    def test_absent_policy_is_different_from_unreadable(self):
        # Outside any project there is no policy at all: honest
        # new-project defaults still apply (no diagnostic).
        plan = self.plan({'schema_version': 1, 'goal': 'start something'})
        self.assertFalse(plan['diagnostic'])
        self.assertEqual(plan['proposed']['pace'], 'balanced')
        self.assertEqual(plan['proposed']['pace_source'], 'default')

    def test_malformed_policy_variants_are_clean_diagnostics(self):
        # Strict schema handling must match the claimed strictness:
        # duplicates, nonfinite constants and wrong types are all
        # unresolved diagnostics, never tracebacks or guessed values.
        self.init_project()
        cases = [
            '{"schema_version": 1, "mode": "medium", "tier": "low", '
            '"mode": "safe"}',
            '{"schema_version": 1, "mode": "medium", "tier": "low", '
            '"accounts": {"mock": NaN}}',
            '{"schema_version": true, "mode": "medium", "tier": "low"}',
            '{"schema_version": 1, "mode": ["fast"], "tier": "low"}',
            '{"schema_version": 1, "mode": "medium", "tier": "low", '
            '"lead_agent": "a b"}',
            '{"schema_version": 1, "mode": "medium", "tier": "low", '
            '"accounts": {"mock": "a b"}}',
        ]
        for text in cases:
            (self.coord / 'work-policy.json').write_text(
                text, encoding='utf-8')
            plan = self.plan({'schema_version': 1, 'goal': 'x'},
                             cwd=self.repo)
            self.assertTrue(plan['diagnostic'], text)
            self.assertIsNone(plan['current']['mode'])
            self.assertIsNotNone(plan['current']['error'])
            self.assertEqual(plan['commands'], [], text)

    def test_unreadable_project_agents_conf_no_silent_global_fallback(self):
        # An existing unreadable project agents.conf must not silently
        # fall back to global metadata as if the override were absent.
        self.init_project()
        (self.coord / 'agents.conf').write_bytes(b'mock=bash\xff\n')
        plan = self.plan({'schema_version': 1, 'goal': 'x'}, cwd=self.repo)
        self.assertEqual(plan['detected']['agents'], [])
        self.assertIn('not valid UTF-8', plan['detected']['error'])
        self.assertEqual(plan['detected']['source'],
                        str(self.coord / 'agents.conf'))
        # The global names (mock, codex, claude) were not picked up.
        self.assertNotIn('codex', plan['detected']['agents'])

    def test_missing_project_agents_conf_still_uses_global(self):
        self.init_project()
        self.assertFalse((self.coord / 'agents.conf').exists())
        plan = self.plan({'schema_version': 1, 'goal': 'x'}, cwd=self.repo)
        self.assertEqual(plan['detected']['source'],
                         str(self.conf_dir / 'agents.conf'))
        self.assertIn('codex', plan['detected']['agents'])

    # ------------------------------------------------------ read-only

    def test_zero_writes_and_zero_provider_calls(self):
        self.init_project()
        before_project = tree_digest(self.project)
        before_conf = tree_digest(self.conf_dir)
        doc = self.basic(shared_groups={'codex': 'chatgpt'})
        plan = self.plan(doc, cwd=self.repo)
        self.assertTrue(plan['plan_only'])
        self.assertFalse(plan['applied'])
        self.assertEqual(plan['writes'], 0)
        self.assertEqual(plan['provider_calls'], 0)
        self.assertEqual(plan['note'], NOTE)
        self.assertEqual(tree_digest(self.project), before_project)
        self.assertEqual(tree_digest(self.conf_dir), before_conf)
        outside = self.plan(self.basic())
        self.assertFalse(outside['project']['inside_project'])
        self.assertEqual(outside['writes'], 0)

    def test_deterministic_output(self):
        doc = self.basic()
        first = self.unio('onboard', '--answers', self.answers(doc, 'a.json'),
                          '--json')
        second = self.unio('onboard', '--answers', self.answers(doc, 'b.json'),
                           '--json')
        self.assertEqual(first.stdout, second.stdout)
        first = self.unio('onboard', '--answers', self.answers(doc, 'a.json'))
        second = self.unio('onboard', '--answers', self.answers(doc, 'b.json'))
        self.assertEqual(first.stdout, second.stdout)

    def test_text_and_json_aligned(self):
        doc = self.basic()
        text = self.unio('onboard', '--answers', self.answers(doc)).stdout
        plan = self.plan(doc)
        self.assertIn('== unio onboard: read-only plan (not applied) ==', text)
        self.assertIn(NOTE, text)
        self.assertIn('plan only, NOT run', text)
        self.assertIn('-----BEGIN STARTER PROMPT-----', text)
        self.assertIn('-----END STARTER PROMPT-----', text)
        self.assertIn(plan['proposed']['lead'], text)
        self.assertIn('unknowns :', text)
        self.assertNotIn('PASS', text)

    # ------------------------------------------------- interactive (pty)

    def run_pty(self, args, feed, cwd, env=None, timeout=60):
        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.chdir(cwd)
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
            # A child still waiting for input gets EOF: input() must end
            # the plan honestly instead of hanging forever.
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

    def test_interactive_four_questions_owner_order(self):
        feed = ['codex claude\n', 'recommend\n', 'build a demo site\n',
                '2\n', 'unknown\n', 'n\n']
        output, status = self.run_pty(['onboard'], feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        q1 = output.index('1. Which AI subscriptions or tools will you use?')
        q2 = output.index('2. Which AI should lead?')
        q3 = output.index('3. What do you want to build or improve?')
        q4 = output.index('4. How would you prefer to work?')
        self.assertLess(q1, q2)
        self.assertLess(q2, q3)
        self.assertLess(q3, q4)
        # Descriptions come before the choice prompt.
        fast = output.index('Build quickly — Fast')
        balanced = output.index('Keep a balance — Balanced')
        thorough = output.index('Check thoroughly — Thorough')
        self.assertLess(fast, balanced)
        self.assertLess(balanced, thorough)
        self.assertLess(q4, fast)
        # Conditional shared-subscription follow-up and optional advanced
        # settings were asked only where needed.
        self.assertIn('share one subscription/login', output)
        self.assertIn('Adjust advanced settings now?', output)
        self.assertIn('== unio onboard: read-only plan (not applied) ==', output)
        self.assertIn('lead: codex (recommended)', output)

    def test_interactive_and_answers_use_one_plan_builder(self):
        feed = ['codex claude\n', 'recommend\n', 'build a demo site\n',
                '2\n', 'unknown\n', 'n\n']
        output, status = self.run_pty(['onboard', '--json'], feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        start = output.index('{\n')
        interactive = json.loads(output[start:])
        doc = self.basic()  # same answers, noninteractive
        filed = self.plan(doc)
        self.assertEqual(interactive['proposed'], filed['proposed'])
        self.assertEqual(interactive['starter_prompt'], filed['starter_prompt'])
        self.assertEqual(interactive['unknowns'], filed['unknowns'])
        self.assertEqual(interactive['commands'], filed['commands'])

    def test_interactive_worker_only_lead_rejected_then_reasked(self):
        feed = ['codex\n', 'copilot\n', 'codex\n', 'a goal\n', '1\n', 'n\n']
        output, status = self.run_pty(['onboard'], feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('worker-only routes', output)
        self.assertIn('lead: codex (answers)', output)

    def test_interactive_lead_outside_tools_reasked(self):
        # A lead outside the selected tools is refused with the list of
        # valid names and asked again, not turned into an error exit.
        feed = ['codex\n', 'claude\n', 'codex\n', 'a goal\n', '1\n', 'n\n']
        output, status = self.run_pty(['onboard'], feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('lead must be one of the selected tools', output)
        self.assertIn('codex', output)
        self.assertIn('lead: codex (answers)', output)

    def test_interactive_eof_ends_without_plan(self):
        # Ctrl-D on the pseudo-terminal ends input; the planner must
        # report honestly and exit 2 without writing anything.
        output, status = self.run_pty(['onboard'], ['\x04'], self.case,
                                      timeout=15)
        self.assertEqual(os.waitstatus_to_exitcode(status), 2)
        self.assertIn('input ended; no plan was produced', output)

    # --------------------------------------------------- tracking (pty)

    def test_interactive_tracking_selected_via_advanced_prompt(self):
        feed = ['codex claude\n', 'recommend\n', 'build a demo\n',
                '2\n', 'unknown\n', 'tracking\n', 'lightweight\n',
                'octo/app\n']
        output, status = self.run_pty(['onboard'], feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        # The advanced prompt still accepts Enter/y/n and now tracking.
        self.assertIn('type tracking to pick a tracking mode', output)
        self.assertIn('tracking mode [off/lightweight/standard/full]', output)
        for needle in ('Off: no automatic tracking',
                       'Lightweight: link an existing issue',
                       'Standard: adds planning issues',
                       'Full: adds project board',
                       'no level writes automatically',
                       'current: unconfigured (local default off, no '
                       'automatic tracking)'):
            self.assertIn(needle, output)
        self.assertIn('tracking repo OWNER/REPO', output)
        self.assertIn('$ unio track mode lightweight --repo octo/app',
                      output)
        self.assertIn('tracking : current unconfigured', output)
        # A balanced pace never suggests Lightweight.
        self.assertNotIn('usually enough', output)

    def test_interactive_tracking_skip_keeps_plan_unchanged(self):
        # Enter at the tracking question keeps the current state: the
        # plan stays exactly the unselected baseline with no tracking
        # key, no track command and no tracking text.
        feed = ['codex claude\n', 'recommend\n', 'build a demo\n',
                '2\n', 'unknown\n', 'tracking\n', '\n']
        output, status = self.run_pty(['onboard', '--json'], feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        plan = json.loads(output[output.index('{\n'):])
        self.assertNotIn('tracking', plan)
        self.assertNotIn('unio track', output)
        self.assertNotIn('tracking', plan['answers'])

    def test_interactive_tracking_off_and_reasks(self):
        # Invalid answers are reasked; explicit off proposes the clear
        # command without any destination.
        feed = ['codex\n', 'codex\n', 'a goal\n', '1\n', 'tracking\n',
                'bogus\n', 'off\n', 'repo-anyway/x\n']
        output, status = self.run_pty(['onboard'], feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('choose off, lightweight, standard or full', output)
        self.assertIn('$ unio track mode off', output)
        self.assertNotIn('--repo', output)

    def test_interactive_tracking_reasks_invalid_repo(self):
        feed = ['codex\n', 'codex\n', 'a goal\n', '1\n', 'tracking\n',
                'standard\n', 'bad repo\n', 'owner/app;rm\n',
                'owner/app\n']
        output, status = self.run_pty(['onboard'], feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('strict OWNER/REPO destination', output)
        self.assertIn('$ unio track mode standard --repo owner/app',
                      output)

    def test_interactive_tracking_fast_suggests_lightweight_text_only(self):
        # Fast may suggest Lightweight in text only; the owner can still
        # choose another level and nothing is activated or changed.
        feed = ['codex\n', 'codex\n', 'a goal\n', 'fast\n', 'tracking\n',
                'standard\n', 'octo/app\n']
        output, status = self.run_pty(['onboard'], feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('Fast pace: Lightweight is usually enough', output)
        self.assertIn('suggestion only', output)
        self.assertIn('$ unio track mode standard --repo octo/app',
                      output)

    def test_interactive_pace_names_alongside_menu_numbers(self):
        # The public pace names are accepted case-insensitively next to
        # the menu numbers, and the numeric path still works.
        for name, pace in (('fast', 'Fast'), ('BALANCED', 'Balanced'),
                           ('Thorough', 'Thorough'), ('2', 'Balanced')):
            feed = ['codex\n', 'codex\n', 'a goal\n', name + '\n', 'n\n']
            output, status = self.run_pty(['onboard'], feed, self.case)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
            self.assertIn('proposed : pace ' + pace, output)

    def test_interactive_advanced_yes_path_is_unchanged(self):
        # Answering y to the advanced prompt asks exactly the existing
        # tier and lead+worker questions; no tracking question appears
        # and no mandatory extra question was added.
        feed = ['codex\n', 'codex\n', 'a goal\n', '2\n', 'y\n',
                'medium\n', 'n\n']
        output, status = self.run_pty(['onboard'], feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        self.assertIn('tier [low/medium/high]', output)
        self.assertIn('lead plus one shared-budget worker', output)
        self.assertNotIn('tracking mode [off', output)
        self.assertNotIn('unio track', output)

    def test_interactive_tracking_same_builder_as_answers(self):
        feed = ['codex claude\n', 'recommend\n', 'build a demo site\n',
                '2\n', 'unknown\n', 'tracking\n', 'lightweight\n',
                'octo/app\n']
        output, status = self.run_pty(['onboard', '--json'], feed, self.case)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, output)
        interactive = json.loads(output[output.index('{\n'):])
        filed = self.plan(self.basic(tracking='lightweight',
                                     tracking_repo='octo/app'))
        self.assertEqual(interactive['tracking'], filed['tracking'])
        self.assertEqual(interactive['commands'], filed['commands'])
        self.assertEqual(interactive['unknowns'], filed['unknowns'])
        self.assertEqual(interactive['notes'], filed['notes'])

    # --------------------------------------------------- embedding parity

    def test_embedding_parity(self):
        p = subprocess.run(['python3', '-B',
                            str(ROOT / 'tools' / 'embed-onboarding.py'),
                            '--check'], cwd=ROOT, capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        installed = Path(self.install / 'conf' / 'lib' / 'onboarding.py')
        self.assertEqual(installed.read_bytes(),
                         (ROOT / 'tools' / 'onboarding.py').read_bytes())
        engine_text = Path(self.engine).read_text(encoding='utf-8')
        self.assertIn('onboard)', engine_text)
        completion = (self.install / 'completion' / 'unio').read_text(
            encoding='utf-8')
        self.assertIn('onboard', completion)

    def test_embedding_repairs_stale_onboard_help(self):
        # The onboard help region directly before the policy entry is
        # replaced as a whole: consecutive duplicates and an older
        # wording (also mixed) normalize to exactly one current entry,
        # --check detects the drift first, and rerunning the repair is
        # idempotent and byte-exact.
        clean = (ROOT / 'unio-install.sh').read_text(encoding='utf-8')
        start = clean.index('  unio onboard ')
        end = clean.index('  unio policy [--json]')
        current = clean[start:end]
        stale = ('  unio onboard [--answers FILE] [--json]\n'
                 '                                     read-only '
                 'quick-onboarding plan: older reviewed wording\n')
        for region in (current + current, stale, stale + current):
            with tempfile.TemporaryDirectory(prefix='embed repair ',
                                              dir=self.case) as tmp:
                root = Path(tmp)
                (root / 'tools').mkdir()
                shutil.copy2(ROOT / 'tools' / 'embed-onboarding.py',
                             root / 'tools' / 'embed-onboarding.py')
                shutil.copy2(ROOT / 'tools' / 'onboarding.py',
                             root / 'tools' / 'onboarding.py')
                (root / 'unio-install.sh').write_text(
                    clean[:start] + region + clean[end:], encoding='utf-8')
                script = str(root / 'tools' / 'embed-onboarding.py')
                check = subprocess.run(['python3', '-B', script, '--check'],
                                       cwd=root, capture_output=True,
                                       text=True, timeout=60)
                self.assertNotEqual(check.returncode, 0,
                                    'stale region passed --check')
                for _ in range(2):
                    p = subprocess.run(['python3', '-B', script],
                                       cwd=root, capture_output=True,
                                       text=True, timeout=60)
                    self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual((root / 'unio-install.sh').read_text(
                    encoding='utf-8'), clean)

    # --------------------------------------------------- tracking plan

    def test_tracking_answers_plan_and_command(self):
        for level, repo in (('lightweight', 'octo/app'),
                            ('standard', 'o-rg_/re-po.1'),
                            ('full', 'A/B')):
            plan = self.plan(self.basic(tracking=level, tracking_repo=repo))
            tracking = plan['tracking']
            self.assertEqual(tracking['proposed'],
                             {'mode': level, 'repo': repo})
            self.assertEqual(tracking['current'],
                             {'configured': False, 'mode': 'off',
                              'repo': None, 'error': None})
            self.assertEqual(tracking['command'],
                             {'argv': ['unio', 'track', 'mode', level,
                                       '--repo', repo],
                              'shell': 'unio track mode %s --repo %s'
                                       % (level, repo)})
            self.assertIn(tracking['command']['argv'],
                          [c['argv'] for c in plan['commands']])
        # The 99-characters-per-part bound matches the native setter
        # exactly: 99 passes on both parts, 100 is refused.
        repo99 = 'a' * 99 + '/' + 'b' * 99
        plan = self.plan(self.basic(tracking='lightweight',
                                    tracking_repo=repo99))
        self.assertEqual(plan['tracking']['command'],
                         {'argv': ['unio', 'track', 'mode', 'lightweight',
                                   '--repo', repo99],
                          'shell': 'unio track mode lightweight --repo '
                                   + repo99})
        self.assertEqual(plan['tracking']['conflict'], None)
        p = self.unio('onboard', '--answers',
                      self.answers(self.basic(
                          tracking='lightweight',
                          tracking_repo='a' * 100 + '/b')),
                      '--json', code=2)
        self.assertIn('unio onboard:', p.stderr)
        self.assertEqual(p.stdout, '')
        off = self.plan(self.basic(tracking='off'))
        tracking = off['tracking']
        self.assertEqual(tracking['proposed'], {'mode': 'off', 'repo': None})
        self.assertEqual(tracking['command'],
                         {'argv': ['unio', 'track', 'mode', 'off'],
                          'shell': 'unio track mode off'})
        # Honest plan-only framing: no automatic writes, no grant, and
        # the native setter decides.
        joined = ' '.join(off['notes'])
        self.assertIn('plan-only proposal of one native', joined)
        self.assertIn('no level writes automatically', joined)
        self.assertIn('never activates anything', joined)
        self.assertIn('changes the pace or tier', joined)
        self.assertTrue(any('no remote call' in u for u in off['unknowns']))
        text = self.unio('onboard', '--answers',
                        self.answers(self.basic(tracking='off'))).stdout
        self.assertIn('tracking : current unconfigured', text)
        self.assertIn('destination cleared on explicit off', text)

    def test_tracking_unselected_output_unchanged(self):
        # An unselected tracking adds no plan key, no command and no
        # tracking text: the default output stays the baseline shape,
        # byte-identical for JSON and text views.
        doc = self.basic()
        p = self.unio('onboard', '--answers', self.answers(doc), '--json')
        plan = json.loads(p.stdout)
        self.assertNotIn('tracking', plan)
        self.assertNotIn('tracking', plan['answers'])
        self.assertNotIn('track', p.stdout)
        self.assertFalse(any(c['argv'][1] == 'track'
                             for c in plan['commands']))
        text = self.unio('onboard', '--answers', self.answers(doc)).stdout
        self.assertNotIn('track', text)

    def test_tracking_answers_validation(self):
        # Both fields are required together for a non-off level; off
        # takes no repo; the repo string is never trusted.
        cases = [
            {'tracking': 'bogus'},
            {'tracking': 'LIGHTWEIGHT'},
            {'tracking': ['off']},
            {'tracking': 'lightweight'},
            {'tracking': 'lightweight', 'tracking_repo': None},
            {'tracking': 'off', 'tracking_repo': 'o/r'},
            {'tracking_repo': 'o/r'},
            {'tracking': 'lightweight', 'tracking_repo': 'owner'},
            {'tracking': 'lightweight', 'tracking_repo': '/repo'},
            {'tracking': 'lightweight', 'tracking_repo': 'owner/'},
            {'tracking': 'lightweight', 'tracking_repo': 'a/b/c'},
            {'tracking': 'lightweight', 'tracking_repo': './app'},
            {'tracking': 'lightweight', 'tracking_repo': '.'},
            {'tracking': 'lightweight', 'tracking_repo': '..'},
            {'tracking': 'lightweight', 'tracking_repo': 'ow..ner/app'},
            {'tracking': 'lightweight', 'tracking_repo': '-o/app'},
            {'tracking': 'lightweight', 'tracking_repo': 'o/-app'},
            {'tracking': 'lightweight', 'tracking_repo': 'o/app;rm -rf /'},
            {'tracking': 'lightweight', 'tracking_repo': 'o/app $(id)'},
            {'tracking': 'lightweight', 'tracking_repo': 'o/app`id`'},
            {'tracking': 'lightweight', 'tracking_repo': 'o/app|cat'},
            {'tracking': 'lightweight', 'tracking_repo': 'o app/x'},
            {'tracking': 'lightweight', 'tracking_repo': 'o/app\t'},
            {'tracking': 'lightweight', 'tracking_repo': 'ó/app'},
            {'tracking': 'lightweight', 'tracking_repo': ''},
            {'tracking': 'lightweight', 'tracking_repo': 'o/'
             + 'r' * 200},
            {'tracking': 'lightweight', 'tracking_repo': 7},
            # The real setter refuses these shapes, so the planner must
            # refuse them too instead of proposing impossible commands.
            {'tracking': 'lightweight', 'tracking_repo': 'team/name.git'},
            {'tracking': 'lightweight', 'tracking_repo': 'team/build.'},
            {'tracking': 'lightweight', 'tracking_repo': 'team/.foo'},
            {'tracking': 'lightweight', 'tracking_repo': '.team/foo'},
            {'tracking': 'lightweight', 'tracking_repo': '-team/foo'},
            {'tracking': 'lightweight', 'tracking_repo': 'team/-foo'},
            {'tracking': 'lightweight', 'tracking_repo': 'team/foo..bar'},
            {'tracking': 'lightweight', 'tracking_repo': 'team.name.git/x'},
            {'tracking': 'lightweight', 'tracking_repo': 'a' * 100 + '/b'},
            {'tracking': 'lightweight', 'tracking_repo': 'a/'
             + 'b' * 100},
        ]
        for extra in cases:
            p = self.unio('onboard', '--answers',
                          self.answers(self.basic(**extra)), '--json',
                          code=2)
            self.assertIn('unio onboard:', p.stderr)
            self.assertEqual(p.stdout, '')

    def test_tracking_reads_existing_state_and_malformed_honestly(self):
        self.init_project()
        tracking_path = self.coord / 'tracking.json'
        tracking_path.write_text(json.dumps({
            'schema_version': 1, 'mode': 'lightweight',
            'repo': 'octo/app'}), encoding='utf-8')
        # The real conflict: a known configured active different
        # destination with a requested non-off change is refused
        # honestly before any executable setter is offered — the plan
        # proposes no track command, explains the explicit two-step
        # path (`unio track mode off`, then the new repository) and
        # runs neither.
        doc = self.basic(tracking='standard', tracking_repo='octo/app2')
        plan = self.plan(doc, cwd=self.repo)
        self.assertEqual(plan['tracking']['current'],
                         {'configured': True, 'mode': 'lightweight',
                          'repo': 'octo/app', 'error': None})
        self.assertIsNone(plan['tracking']['command'])
        self.assertIn('already configured as octo/app',
                      plan['tracking']['conflict'])
        self.assertFalse(any(c['argv'][1] == 'track'
                             for c in plan['commands']))
        self.assertTrue(any('tracking destination change refused' in u
                            for u in plan['unknowns']))
        self.assertTrue(any('`unio track mode off`' in u
                            for u in plan['unknowns']))
        self.assertEqual(tracking_path.read_text(encoding='utf-8'),
                         json.dumps({'schema_version': 1,
                                     'mode': 'lightweight',
                                     'repo': 'octo/app'}))
        text = self.unio('onboard', '--answers', self.answers(doc),
                         cwd=self.repo).stdout
        self.assertNotIn('$ unio track', text)
        self.assertIn('destination change refused', text)
        self.assertIn('already configured as octo/app', text)
        self.assertIn('unio track mode off', text)
        # A valid same-repo level change is still proposed: the same
        # destination with a different level is a real setter command.
        same = self.basic(tracking='standard', tracking_repo='octo/app')
        plan = self.plan(same, cwd=self.repo)
        self.assertEqual(plan['tracking']['conflict'], None)
        self.assertEqual(plan['tracking']['command']['argv'],
                         ['unio', 'track', 'mode', 'standard',
                          '--repo', 'octo/app'])
        self.assertIn(plan['tracking']['command']['argv'],
                      [c['argv'] for c in plan['commands']])
        # Explicit off still proposes the one clear command.
        plan = self.plan(self.basic(tracking='off'), cwd=self.repo)
        self.assertEqual(plan['tracking']['command']['argv'],
                         ['unio', 'track', 'mode', 'off'])
        text = self.unio('onboard', '--answers',
                         self.answers(self.basic(tracking='off')),
                         cwd=self.repo).stdout
        self.assertIn('tracking : current mode lightweight, repo octo/app',
                      text)
        # Malformed existing state is caught honestly: the error is
        # reported and no track command is proposed until it is
        # reconciled (the native setter still decides on apply).
        malformed = [
            '{not json',
            '{"schema_version": 1, "mode": "off", "mode": "off"}',
            json.dumps({'schema_version': 2, 'mode': 'off', 'repo': None}),
            json.dumps({'schema_version': 1, 'mode': 'bogus', 'repo': None}),
            json.dumps({'schema_version': 1, 'mode': 'off', 'repo': 'o/r'}),
            json.dumps({'schema_version': 1, 'mode': 'lightweight',
                        'repo': 'bad repo'}),
            json.dumps({'schema_version': 1, 'mode': 'lightweight'}),
            json.dumps({'schema_version': 1, 'mode': 'off', 'repo': None,
                        'extra': 1}),
            json.dumps([1, 2]),
        ]
        for text_case in malformed:
            (self.coord / 'tracking.json').write_text(text_case,
                                                       encoding='utf-8')
            plan = self.plan(self.basic(tracking='off'), cwd=self.repo)
            tracking = plan['tracking']
            self.assertIsNotNone(tracking['current']['error'], text_case)
            self.assertIsNone(tracking['command'], text_case)
            self.assertFalse(any(c['argv'][1] == 'track'
                                 for c in plan['commands']), text_case)
            self.assertTrue(any('no track command is proposed' in u
                                for u in plan['unknowns']), text_case)
        # A symlinked tracking state is refused like the policy state.
        (self.coord / 'tracking.json').unlink()
        (self.coord / 'tracking.json').symlink_to(self.case / 'no.json')
        plan = self.plan(self.basic(tracking='off'), cwd=self.repo)
        self.assertIsNone(plan['tracking']['command'])
        self.assertIn('unsafe tracking.json',
                      plan['tracking']['current']['error'])

    def test_tracking_plan_is_read_only_and_offline(self):
        self.init_project()
        before = tree_digest(self.project)
        plan = self.plan(self.basic(tracking='full', tracking_repo='o/r'),
                         cwd=self.repo)
        self.assertTrue(plan['plan_only'])
        self.assertEqual(plan['writes'], 0)
        self.assertEqual(plan['provider_calls'], 0)
        # No coord/tracking.json is ever created or read-then-written by
        # this plan, and the tree is byte-identical.
        self.assertFalse((self.coord / 'tracking.json').exists())
        self.assertEqual(tree_digest(self.project), before)
        self.assertTrue(any('no remote call' in u for u in plan['unknowns']))
        self.assertTrue(any('existence, access and permissions Unknown'
                            in u for u in plan['unknowns']))

    def test_tracking_diagnostic_plan_blocks_track_command(self):
        # An unreadable work-policy keeps proposing no setting-changing
        # command at all, including the tracking setter.
        self.init_project()
        (self.coord / 'work-policy.json').write_text('{not json',
                                                     encoding='utf-8')
        doc = self.basic(tracking='lightweight', tracking_repo='o/r')
        plan = self.plan(doc, cwd=self.repo)
        self.assertTrue(plan['diagnostic'])
        self.assertIsNone(plan['tracking']['command'])
        self.assertEqual(plan['commands'], [])
        text = self.unio('onboard', '--answers', self.answers(doc),
                         cwd=self.repo).stdout
        self.assertNotIn('$ unio track', text)
        self.assertIn('no track command proposed', text)

    # --------------------------------------------------- post-0.5.34 fixes

    def test_v3_contract_exists(self):
        v3 = ROOT / 'docs' / 'development' / 'contracts' / 'QUICK-ONBOARDING-V3.md'
        self.assertTrue(v3.is_file(), v3)
        text = v3.read_text(encoding='utf-8')
        self.assertIn('QUICK-ONBOARDING-V2.md', text)
        self.assertIn('unio account', text)

    def test_fresh_shared_budget_command_order_and_native_apply(self):
        repo = self.case / 'fresh-project' / 'repo'
        repo.mkdir(parents=True)
        self.call(['git', 'init', '-q', '-b', 'dev'], cwd=repo)
        (repo / 'README.md').write_text('hi\n', encoding='utf-8')
        self.call(['git', 'add', 'README.md'], cwd=repo)
        self.call(['git', 'commit', '-qm', 'initial'], cwd=repo)

        doc = self.basic(
            lead='codex',
            shared_groups={'codex': 'shared', 'claude': 'shared'},
            tier='low',
        )
        plan = self.plan(doc, cwd=repo)
        argvs = [c['argv'] for c in plan['commands']]
        self.assertEqual(argvs[0], ['unio', 'init', 'codex', 'claude'])
        acct_indices = [i for i, a in enumerate(argvs) if a[:2] == ['unio', 'account']]
        lead_idx = argvs.index(['unio', 'lead', 'codex'])
        self.assertEqual(len(acct_indices), 2)
        self.assertTrue(all(i < lead_idx for i in acct_indices), argvs)
        self.assertIn('committed git repo clone', ' '.join(plan['notes']))

        # Apply the exact listed argv sequence against the disposable native
        # engine with zero provider calls.
        for argv in argvs:
            self.assertEqual(argv[0], 'unio')
            self.unio(*argv[1:], cwd=repo, code=0)
        policy = json.loads(self.unio('policy', '--json', cwd=repo).stdout)
        self.assertEqual(policy['lead_agent'], 'codex')
        self.assertEqual(policy['accounts'], {'claude': 'shared', 'codex': 'shared'})
        self.assertEqual(policy['mode'], 'medium')
        self.assertEqual(policy['tier'], 'low')

    def test_already_registered_lead_mapping_conflict_preserved(self):
        self.init_project()
        self.unio('lead', 'codex', cwd=self.repo)
        doc = self.basic(
            lead='codex',
            shared_groups={'codex': 'shared', 'claude': 'shared'},
        )
        plan = self.plan(doc, cwd=self.repo)
        argvs = [c['argv'] for c in plan['commands']]
        self.assertNotIn(['unio', 'lead', 'none'], argvs)
        self.assertNotIn(['unio', 'account', 'codex', 'shared'], argvs)
        self.assertIn(['unio', 'account', 'claude', 'shared'], argvs)
        self.assertIsNone(plan['proposed']['budget_groups']['codex'])
        self.assertFalse(plan['proposed']['single_budget'])
        self.assertTrue(any('account mapping conflict for registered lead codex' in u
                            for u in plan['unknowns']))
        self.assertTrue(any('registered lead reservation preserved' in n
                            for n in plan['notes']))
        for argv in argvs:
            self.unio(*argv[1:], cwd=self.repo, code=0)
        policy = json.loads(self.unio('policy', '--json', cwd=self.repo).stdout)
        self.assertEqual(policy['lead_agent'], 'codex')
        self.assertEqual(policy['accounts'], {'claude': 'shared'})

    def test_no_routes_budget_and_sequential_handoff_unknown(self):
        self.write_conf('')
        plan = self.plan({'schema_version': 1, 'goal': 'explore'})
        self.assertIsNone(plan['proposed']['single_budget'])
        self.assertIsNone(plan['proposed']['sequential_handoff'])
        self.assertTrue(any('budget and sequential handoff: Unknown' in u
                            for u in plan['unknowns']))
        self.assertNotIn('Sequential handoff on one shared subscription',
                         plan['starter_prompt'])
        text = self.unio('onboard', '--answers',
                         self.answers({'schema_version': 1, 'goal': 'explore'})).stdout
        self.assertIn('shared single budget: Unknown; sequential handoff: Unknown', text)

    def test_missing_policy_in_existing_project_uses_defaults_not_unreadable(self):
        self.init_project()
        self.assertFalse((self.coord / 'work-policy.json').exists())
        doc = {'schema_version': 1, 'goal': 'start'}
        plan = self.plan(doc, cwd=self.repo)
        self.assertFalse(plan['diagnostic'])
        self.assertFalse(plan['current']['present'])
        self.assertIsNone(plan['current']['error'])
        text = self.unio('onboard', '--answers', self.answers(doc),
                         cwd=self.repo).stdout
        self.assertNotIn('current  : unreadable', text)
        self.assertIn('missing policy uses defaults', text)

    def test_policy_native_read_boundary_parity(self):
        self.init_project()
        policy_path = self.coord / 'work-policy.json'
        malformed_cases = [
            json.dumps({'schema_version': 1, 'mode': 'medium', 'tier': 'low',
                        'accounts': {}}),  # missing lead_agent
            json.dumps({'schema_version': 1, 'mode': 'medium', 'tier': 'low',
                        'lead_agent': None, 'accounts': {}, 'extra': 1}),
            json.dumps({'schema_version': 1, 'mode': 'medium', 'tier': 'low',
                        'lead_agent': None, 'accounts': {},
                        'updated_at': '2026-11-23T10:00:00'}),  # no tz
        ]
        for text in malformed_cases:
            policy_path.write_text(text, encoding='utf-8')
            plan = self.plan({'schema_version': 1, 'goal': 'x'}, cwd=self.repo)
            self.assertTrue(plan['diagnostic'], text)
            self.assertEqual(plan['commands'], [], text)

        # Hardlinked policy file refused
        other = self.case / 'hardlink.json'
        other.write_text(json.dumps({
            'schema_version': 1, 'mode': 'medium', 'tier': 'low',
            'lead_agent': None, 'accounts': {}}), encoding='utf-8')
        policy_path.unlink()
        os.link(other, policy_path)
        plan = self.plan({'schema_version': 1, 'goal': 'x'}, cwd=self.repo)
        self.assertTrue(plan['diagnostic'])
        self.assertEqual(plan['commands'], [])

        # Symlinked policy file refused (including broken symlink)
        policy_path.unlink()
        policy_path.symlink_to(self.case / 'nonexistent.json')
        plan = self.plan({'schema_version': 1, 'goal': 'x'}, cwd=self.repo)
        self.assertTrue(plan['diagnostic'])
        self.assertEqual(plan['commands'], [])


if __name__ == '__main__':
    os.environ.setdefault('PYTHONDONTWRITEBYTECODE', '1')
    unittest.main()

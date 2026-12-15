#!/usr/bin/env python3
# Unio — Copyright (C) 2026 damt.xyz and contributors
# SPDX-License-Identifier: AGPL-3.0-only; see LICENSE and NOTICE.
"""Read-only quick-onboarding planner: the `unio onboard` helper.

Implements the observed plan/copy corrections of docs/development/
contracts/QUICK-ONBOARDING-V3.md over the QUICK-ONBOARDING-V2.md lead
disposition and QUICK-ONBOARDING-V1.md question flow, guided by
docs/QUICK-ONBOARDING.md. It asks four basic questions in owner
order (tools/subscriptions, lead choice, goal, preferred pace), or
accepts a bounded strict answers JSON file for noninteractive use, and
prints a current-versus-proposed workflow plan with exact native
commands and a copyable starter prompt.

This helper is strictly read-only and observational:

- it never writes, applies, grants, registers, launches or configures
  anything (no settings, grants, tier, registration, auth or provider
  calls; provider_calls is always 0);
- it detects configured tools only through the existing agents.conf
  metadata (agent names) and the existing project work-policy state; it
  never probes a configured agent, model, binary, auth or quota. An
  existing but unreadable project agents.conf is reported as an error
  and never silently ignored in favor of global metadata;
- an unreadable or malformed existing work-policy never becomes an
  invented default setter sequence: the plan turns into a read-only
  diagnostic with unresolved state and no setting-changing commands
  until the owner reconciles it. An absent policy is different: it
  means honest new-project defaults;
- budgets come only from the real existing account mapping or explicit
  declared shared groups, never from subscription/AI-lab counts;
- unresolved lead, model, reviewer, project-policy and capacity facts
  stay Unknown; no model, allowance or lab is invented;
- goal text is opaque data: it is never interpolated into, evaluated as
  or appended to a shell command;
- an optional tracking preference (the strict answers `tracking` and
  `tracking_repo`, or typing `tracking` at the interactive advanced
  prompt) only adds one `unio track mode` proposal with a strictly
  validated OWNER/REPO destination to the plan: nothing is written,
  activated, granted or remotely checked, no remote call is ever made,
  the existing coord/tracking.json is read honestly (missing means the
  unconfigured local default off with no automatic tracking) and a
  malformed state proposes no track command until it is reconciled;
- the plan does not claim authorization, readiness or acceptance, and
  applying it is a future explicit feature.

Standard library only; Python 3.11+.
"""
import datetime
import json
import os
import shlex
import stat
import sys

SCHEMA_VERSION = 1
ALLOWED_POLICY_KEYS = frozenset((
    'schema_version', 'mode', 'tier', 'lead_agent', 'accounts', 'updated_at'
))
KIND = 'onboarding-plan'
NOTE = ('plan only; nothing was applied, written or launched; provider '
        'calls 0; this does not claim authorization, readiness or acceptance')

MAX_ANSWERS_BYTES = 65536
MAX_CONF_BYTES = 1048576
MAX_POLICY_BYTES = 65536
MAX_TOOLS = 16
MAX_GROUPS = 16
MAX_NAME = 64
MAX_GOAL = 4096
MAX_ATTEMPTS = 5

# `--superpowers off|plan|task` is a prompt preference only: it adds one
# short request to the copyable starter prompt and changes nothing else.
# No preference is persisted, nothing is downloaded, probed, loaded or
# executed, and the values are the three known ones below — never an
# arbitrary skill name or path.
SUPERPOWERS_VALUES = ('off', 'plan', 'task')
SUPERPOWERS_SOURCE = 'https://github.com/obra/superpowers'

# Public paces are Fast/Balanced/Thorough (owner direction, FAST-MODE-NAME
# contract). Stored schema-1 machine modes stay yolo/medium/safe; this
# mapping is local to this new helper and changes no existing helper.
PACE_TO_MODE = {'fast': 'yolo', 'balanced': 'medium', 'thorough': 'safe'}
MODE_TO_PACE = {'yolo': 'fast', 'medium': 'balanced', 'safe': 'thorough'}
PACE_INPUTS = {'fast': 'fast', 'yolo': 'fast', 'balanced': 'balanced',
               'medium': 'balanced', 'thorough': 'thorough', 'safe': 'thorough'}
PACE_DESCRIPTIONS = {
    'fast': ('Build quickly — Fast: test the essentials and accept more '
             'follow-up fixes; good for prototypes/early experiments.'),
    'balanced': ('Keep a balance — Balanced: steady progress, check '
                 'important interactions and review meaningful changes.'),
    'thorough': ('Check thoroughly — Thorough: smaller steps, broader '
                 'tests and careful risk review; good for sensitive '
                 'changes.'),
}
TIERS = ('low', 'medium', 'high')
TIER_LIMITS = {'low': 1, 'medium': 2, 'high': 4}
TIER_BLURB = {
    'low': '1 independent workflow per shared provider/account budget, '
           'including the lead',
    'medium': '2 independent workflows per shared budget, including the lead',
    'high': '4 independent workflows per shared budget, including the lead',
}
# Known free worker-only routes can never be proposed or chosen as lead.
WORKER_ONLY_ROUTES = ('copilot', 'perplexity', 'pplx')
# AUTO LOW/XHIGH effort control exists only on the managed Codex backend
# and only when the actual codex route command is configured.
AUTO_BACKEND_LEAD = 'codex'
LEAD_PREFERENCE = ('codex', 'claude', 'antigravity', 'grok', 'opencode', 'vibe')

# Optional tracking preference (issue #30 plan integration): a chosen
# level only adds one `unio track mode` proposal to this read-only plan.
# Nothing is written, activated or granted here, no remote call is ever
# made, and the native track setter (a separate slice) decides. Missing
# coord/tracking.json means the unconfigured local default off with no
# automatic tracking.
TRACKING_LEVELS = ('off', 'lightweight', 'standard', 'full')
TRACKING_KEYS = frozenset(('schema_version', 'mode', 'repo'))
# Each OWNER/REPO part bound of the native `unio track mode` setter:
# 1-99 characters, first one alphanumeric. This is the setter's own
# limit and stays independent of MAX_NAME so a proposed command can
# never be impossible for the setter to apply.
MAX_TRACKING_PART = 99
TRACKING_DESCRIPTIONS = {
    'off': ('Off: no automatic tracking; once explicitly configured, off '
            'blocks all remote track operations.'),
    'lightweight': ('Lightweight: link an existing issue; preview and '
                    'confirm a single maintained summary.'),
    'standard': ('Standard: adds planning issues, draft PRs, labels and '
                 'milestones.'),
    'full': ('Full: adds project board, blockers, review outcomes, '
             'handoffs and decision summaries.'),
}
TRACKING_NOTE = ('no level writes automatically, no level closes an issue '
                 'or grants permission, and higher operations not '
                 'implemented yet stay manual')

ANSWER_KEYS = ('schema_version', 'tools', 'lead', 'goal', 'pace',
               'shared_groups', 'tier', 'lead_plus_worker', 'tracking',
               'tracking_repo')


def fail(message):
    print('unio onboard: ' + message, file=sys.stderr)
    sys.exit(2)


def out(message):
    print(message)


def is_label(value):
    """True when value is a safe bounded Unio label (agent/group name)."""
    if not isinstance(value, str) or not value or value in ('.', '..'):
        return False
    if '..' in value or value.startswith('-') or len(value) > MAX_NAME:
        return False
    return not any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in '/\\'
                   for c in value)


def is_plain_text(value):
    """True for bounded printable text (no control characters)."""
    return (isinstance(value, str) and value
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def is_repo_part(value):
    """True for one strict owner or repository part of a destination.

    Matches the native `unio track mode` setter exactly: 1-99 ASCII
    characters, the first one a letter or digit, then letters, digits,
    hyphen, underscore and dot, never ending in '.' or '.git'. The
    setter's own bound is used (independent of MAX_NAME) so a proposed
    command is never impossible to apply; the previously strict
    double-dot and option-like (leading dash) rejections are preserved,
    and injection metacharacters, control characters, whitespace and
    empty names are rejected by construction.
    """
    if (not isinstance(value, str) or not value
            or len(value) > MAX_TRACKING_PART
            or value in ('.', '..') or '..' in value
            or value.endswith('.') or value.endswith('.git')
            or not value[0].isascii() or not value[0].isalnum()):
        return False
    return all(c.isascii() and (c.isalnum() or c in '-_.') for c in value)


def is_repo_spec(value):
    """True for a strict OWNER/REPO tracking destination."""
    if (not isinstance(value, str)
            or len(value) > MAX_TRACKING_PART * 2 + 1):
        return False
    if any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in value):
        return False
    parts = value.split('/')
    return len(parts) == 2 and all(is_repo_part(part) for part in parts)


def is_worker_only(name):
    lowered = name.lower()
    return (name.lower().startswith(WORKER_ONLY_ROUTES)
            or lowered.endswith('-free') or '-free-' in lowered
            or lowered.startswith('free-') or lowered.startswith('zen-'))


def find_project_root():
    """Read-only walk-up for a coord/ + wt/ layout; no Git or write access."""
    try:
        node = os.path.realpath(os.getcwd())
    except OSError:
        return None
    while True:
        if os.path.isdir(os.path.join(node, 'coord')) and \
                os.path.isdir(os.path.join(node, 'wt')):
            return node
        parent = os.path.dirname(node)
        if parent == node:
            return None
        node = parent


def read_bounded(path, limit, nofollow=False, require_single_link=False):
    """Bounded read of a regular file; returns bytes or raises OSError."""
    flags = os.O_RDONLY | os.O_NONBLOCK
    if nofollow:
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError('not a regular file: ' + path)
        if require_single_link and st.st_nlink != 1:
            raise OSError('hardlinked file refused: ' + path)
        if st.st_size > limit:
            raise OSError('file exceeds bound: ' + path)
        chunks = []
        total = 0
        while True:
            piece = os.read(fd, 8192)
            if not piece:
                break
            total += len(piece)
            if total > limit:
                raise OSError('file exceeds bound: ' + path)
            chunks.append(piece)
        return b''.join(chunks)
    finally:
        os.close(fd)


def conf_dir():
    return os.environ.get('UNIO_CONF_DIR') or os.path.join(
        os.path.expanduser('~'), '.config', 'unio')


def read_agents_metadata(root):
    """Existing agents.conf metadata only: ordered unique agent names.

    Never reads a command's meaning, never executes anything and never
    probes binaries, auth or quota. Project coord/agents.conf takes
    precedence, matching the runtime's configuration selection. An
    existing but unreadable project agents.conf is reported as an error;
    it never silently falls back to global metadata as if the project
    override were absent. A missing project file is different: the
    global metadata is used.
    """
    candidates = []
    if root:
        candidates.append(os.path.join(root, 'coord', 'agents.conf'))
    candidates.append(os.path.join(conf_dir(), 'agents.conf'))
    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            raw = read_bounded(path, MAX_CONF_BYTES)
        except OSError as exc:
            return {'names': [], 'source': path,
                    'error': 'unreadable agents.conf: %s' % exc}
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            return {'names': [], 'source': path,
                    'error': 'agents.conf is not valid UTF-8'}
        names = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            name = line.split('=', 1)[0].strip()
            if is_label(name) and name not in names:
                names.append(name)
        return {'names': names, 'source': path, 'error': None}
    return {'names': [], 'source': None,
            'error': 'no agents.conf found (no configured tool metadata)'}


def _valid_updated_at(value):
    if type(value) is not str:
        return False
    try:
        val = value.replace('Z', '+00:00') if value.endswith('Z') else value
        parsed = datetime.datetime.fromisoformat(val)
    except ValueError:
        return False
    return parsed.tzinfo is not None


def read_current_policy(root):
    """Read the existing project work-policy state read-only, honestly.

    Missing state means project defaults; unreadable, malformed or unsafe
    state is reported as an error aligned with the native read boundary
    and never guessed or repaired here.
    """
    if not root:
        return {'present': False, 'doc': None, 'error': None}
    coord_dir = os.path.join(root, 'coord')
    path = os.path.join(coord_dir, 'work-policy.json')
    if os.path.islink(root) or os.path.islink(coord_dir) or os.path.islink(path):
        return {'present': True, 'doc': None,
                'error': 'unsafe work-policy.json path (symlink refused)'}
    if not os.path.lexists(path):
        return {'present': False, 'doc': None, 'error': None}
    try:
        raw = read_bounded(path, MAX_POLICY_BYTES, nofollow=True,
                           require_single_link=True)
        text = raw.decode('utf-8')
        doc = json.loads(text, object_pairs_hook=_unique_object,
                         parse_constant=_reject_constant)
    except (OSError, UnicodeError, ValueError) as exc:
        return {'present': True, 'doc': None,
                'error': 'unreadable work-policy.json: %s' % exc}
    if not isinstance(doc, dict):
        return {'present': True, 'doc': None,
                'error': 'work-policy.json does not match schema 1'}
    unknown = set(doc) - ALLOWED_POLICY_KEYS
    if unknown:
        return {'present': True, 'doc': None,
                'error': 'work-policy.json has unknown keys: '
                + ', '.join(sorted(unknown))}
    if type(doc.get('schema_version')) is not int or \
            doc.get('schema_version') != SCHEMA_VERSION:
        return {'present': True, 'doc': None,
                'error': 'work-policy.json does not match schema 1'}
    for req in ('mode', 'tier', 'lead_agent', 'accounts'):
        if req not in doc:
            return {'present': True, 'doc': None,
                    'error': 'work-policy.json is missing key: ' + req}
    if type(doc['mode']) is not str or doc['mode'] not in MODE_TO_PACE or \
            type(doc['tier']) is not str or doc['tier'] not in TIERS:
        return {'present': True, 'doc': None,
                'error': 'work-policy.json does not match schema 1'}
    lead = doc['lead_agent']
    accounts = doc['accounts']
    if lead is not None and (type(lead) is not str or not is_label(lead)):
        return {'present': True, 'doc': None,
                'error': 'work-policy.json has an invalid lead_agent'}
    if type(accounts) is not dict or not all(
            type(k) is str and type(v) is str and is_label(k) and is_label(v)
            for k, v in accounts.items()):
        return {'present': True, 'doc': None,
                'error': 'work-policy.json has invalid account mappings'}
    if 'updated_at' in doc and not _valid_updated_at(doc['updated_at']):
        return {'present': True, 'doc': None,
                'error': 'work-policy.json has an invalid updated_at'}
    return {'present': True, 'doc': {'mode': doc['mode'], 'tier': doc['tier'],
                                     'lead_agent': lead,
                                     'accounts': dict(accounts)},
            'error': None}


def read_tracking_state(root):
    """Read the existing project tracking state read-only, honestly.

    A missing coord/tracking.json means the unconfigured local default
    off with no automatic tracking. Unreadable, malformed or unsafe
    state is reported as an error aligned with the native tracking
    contract and never guessed, repaired or silently ignored.
    """
    if not root:
        return {'present': False, 'doc': None, 'error': None}
    coord_dir = os.path.join(root, 'coord')
    path = os.path.join(coord_dir, 'tracking.json')
    if os.path.islink(root) or os.path.islink(coord_dir) or \
            os.path.islink(path):
        return {'present': True, 'doc': None,
                'error': 'unsafe tracking.json path (symlink refused)'}
    if not os.path.lexists(path):
        return {'present': False, 'doc': None, 'error': None}
    try:
        raw = read_bounded(path, MAX_POLICY_BYTES, nofollow=True,
                           require_single_link=True)
        doc = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object,
                         parse_constant=_reject_constant)
    except (OSError, UnicodeError, ValueError) as exc:
        return {'present': True, 'doc': None,
                'error': 'unreadable tracking.json: %s' % exc}
    if not isinstance(doc, dict):
        return {'present': True, 'doc': None,
                'error': 'tracking.json does not match schema 1'}
    unknown = set(doc) - TRACKING_KEYS
    if unknown:
        return {'present': True, 'doc': None,
                'error': 'tracking.json has unknown keys: '
                + ', '.join(sorted(unknown))}
    if type(doc.get('schema_version')) is not int or \
            doc.get('schema_version') != SCHEMA_VERSION:
        return {'present': True, 'doc': None,
                'error': 'tracking.json does not match schema 1'}
    for req in ('mode', 'repo'):
        if req not in doc:
            return {'present': True, 'doc': None,
                    'error': 'tracking.json is missing key: ' + req}
    mode = doc['mode']
    repo = doc['repo']
    if type(mode) is not str or mode not in TRACKING_LEVELS:
        return {'present': True, 'doc': None,
                'error': 'tracking.json has an invalid mode'}
    if mode == 'off' and repo is not None:
        return {'present': True, 'doc': None,
                'error': 'tracking.json has a repo while mode is off'}
    if repo is not None and not is_repo_spec(repo):
        return {'present': True, 'doc': None,
                'error': 'tracking.json has an invalid repo'}
    return {'present': True, 'doc': {'mode': mode, 'repo': repo},
            'error': None}


def tracking_current(state):
    """Normalized honest current-tracking view of a read state."""
    if state['doc'] is not None:
        return {'configured': True, 'mode': state['doc']['mode'],
                'repo': state['doc']['repo'], 'error': None}
    if state['present']:
        return {'configured': None, 'mode': None, 'repo': None,
                'error': state['error']}
    return {'configured': False, 'mode': 'off', 'repo': None, 'error': None}


def tracking_current_text(current):
    """One short honest text line for the current tracking state."""
    if current['error']:
        return 'unreadable — ' + current['error']
    if current['configured']:
        return ('mode %s, repo %s' % (current['mode'],
                                      current['repo'] or 'none'))
    if current['configured'] is None:
        return 'unresolved'
    return 'unconfigured (local default off, no automatic tracking)'


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('duplicate key: ' + str(key))
        obj[key] = value
    return obj


def _reject_constant(name):
    raise ValueError('unsupported constant: ' + name)


def load_answers(path):
    """Strict bounded answers JSON: duplicates, types, bounds, control chars."""
    try:
        raw = read_bounded(path, MAX_ANSWERS_BYTES)
    except OSError as exc:
        fail('cannot read answers file: %s' % exc)
    try:
        text = raw.decode('utf-8')
        doc = json.loads(text, object_pairs_hook=_unique_object,
                        parse_constant=_reject_constant)
    except UnicodeError:
        fail('answers file is not valid UTF-8')
    except ValueError as exc:
        fail('invalid answers JSON: %s' % exc)
    return doc


def normalize_answers(doc):
    """Validate and normalize answers into one canonical shape."""
    if not isinstance(doc, dict):
        fail('answers must be a JSON object')
    unknown = sorted(set(doc) - set(ANSWER_KEYS))
    if unknown:
        fail('unknown answers keys: ' + ', '.join(unknown))
    if doc.get('schema_version') != SCHEMA_VERSION or \
            type(doc.get('schema_version')) is not int:
        fail('answers schema_version must be 1')
    norm = {'tools': None, 'lead': None, 'goal': None, 'pace': None,
            'shared_groups': None, 'tier': None, 'lead_plus_worker': None,
            'tracking': None, 'tracking_repo': None}

    tools = doc.get('tools')
    if tools is not None:
        if not isinstance(tools, list) or not tools or len(tools) > MAX_TOOLS:
            fail('tools must be a nonempty list of at most %d names'
                 % MAX_TOOLS)
        seen = []
        for name in tools:
            if not is_label(name):
                fail('invalid tool name: %r' % (name,))
            if name in seen:
                fail('duplicate tool name: ' + name)
            seen.append(name)
        norm['tools'] = seen

    lead = doc.get('lead')
    if lead is not None:
        if lead == 'recommend':
            norm['lead'] = 'recommend'
        elif is_label(lead):
            norm['lead'] = lead
        else:
            fail('invalid lead name: %r' % (lead,))

    goal = doc.get('goal')
    if goal is not None:
        if not is_plain_text(goal) or len(goal) > MAX_GOAL:
            fail('goal must be nonempty printable text of at most %d '
                 'characters' % MAX_GOAL)
        norm['goal'] = goal

    pace = doc.get('pace')
    if pace is not None:
        if not isinstance(pace, str) or pace not in PACE_INPUTS:
            fail('pace must be one of fast/balanced/thorough '
                 '(legacy yolo/medium/safe accepted)')
        norm['pace'] = PACE_INPUTS[pace]

    groups = doc.get('shared_groups')
    if groups is not None:
        if not isinstance(groups, dict) or not groups or \
                len(groups) > MAX_GROUPS:
            fail('shared_groups must be a nonempty object of at most %d '
                 'mappings' % MAX_GROUPS)
        clean = {}
        for agent, group in groups.items():
            if not is_label(agent) or not is_label(group):
                fail('invalid shared_groups mapping: %r -> %r'
                     % (agent, group))
            clean[agent] = group
        norm['shared_groups'] = clean

    tier = doc.get('tier')
    if tier is not None:
        if tier not in TIERS:
            fail('tier must be one of low/medium/high')
        norm['tier'] = tier

    preference = doc.get('lead_plus_worker')
    if preference is not None:
        if type(preference) is not bool:
            fail('lead_plus_worker must be true or false')
        norm['lead_plus_worker'] = preference

    # Optional tracking preference: both fields are required together
    # for a non-off level, and off takes no repo (the destination is
    # cleared on explicit off). A repo string is never trusted: only the
    # strict OWNER/REPO whitelist shape is accepted.
    tracking = doc.get('tracking')
    repo = doc.get('tracking_repo')
    if tracking is not None:
        if not isinstance(tracking, str) or tracking not in TRACKING_LEVELS:
            fail('tracking must be one of off/lightweight/standard/full')
        if tracking == 'off':
            if repo is not None:
                fail('tracking_repo must not be set when tracking is off')
        elif not is_repo_spec(repo):
            fail('tracking %s requires tracking_repo as a strict '
                 'OWNER/REPO destination (each part 1-99 characters, '
                 'starting with a letter or digit, then letters, digits, '
                 'hyphen, underscore or dot, not ending in . or .git; no '
                 'options, spaces or control characters)' % tracking)
        norm['tracking'] = tracking
        norm['tracking_repo'] = None if tracking == 'off' else repo
    elif repo is not None:
        fail('tracking_repo requires a tracking level')
    return norm


def recommend_lead(tools):
    """Deterministic lead recommendation after the goal is known."""
    eligible = [name for name in tools if not is_worker_only(name)]
    for candidate in LEAD_PREFERENCE:
        if candidate in eligible:
            return candidate
    return sorted(eligible)[0] if eligible else None


def build_plan(answers, context, superpowers='off'):
    """One validated plan builder shared by interactive and answers paths.

    superpowers is the prompt preference from the `--superpowers` option:
    'off' (or omitted) keeps the output identical to the baseline; 'plan'
    or 'task' only adds one short request to the starter prompt.
    """
    detected = context['agents']['names']
    current = context['current']
    inside = context['root'] is not None
    current_doc = current['doc'] if current['present'] and current['doc'] \
        else None
    # An unreadable/malformed existing policy never becomes an invented
    # default setter sequence: the plan stays a read-only diagnostic.
    policy_error = bool(current['present'] and current['error'])

    tools = answers['tools']
    if tools is None:
        tools = list(detected) if detected else []
    tools_configured = [name for name in tools if name in detected]
    tools_unconfigured = [name for name in tools if name not in detected]

    # Preserve existing choices when unspecified; new projects default to
    # Balanced/conservative one workflow per budget including the lead.
    # An unresolved current policy proposes nothing it cannot honestly
    # read; explicit owner answers still count as owner intent.
    if answers['pace'] is not None:
        pace = answers['pace']
        pace_source = 'answers'
    elif policy_error:
        pace = None
        pace_source = 'unresolved'
    elif current_doc is not None:
        pace = MODE_TO_PACE[current_doc['mode']]
        pace_source = 'existing'
    else:
        pace = 'balanced'
        pace_source = 'default'
    stored_mode = PACE_TO_MODE[pace] if pace is not None else None

    if answers['tier'] is not None:
        tier = answers['tier']
        tier_source = 'answers'
    elif policy_error:
        tier = None
        tier_source = 'unresolved'
    elif current_doc is not None:
        tier = current_doc['tier']
        tier_source = 'existing'
    else:
        tier = 'low'
        tier_source = 'default'

    # Lead: explicit choice, preserved existing choice, or a deterministic
    # recommendation deferred until the goal is known. Free worker-only
    # routes can never be lead. An explicit lead must be one of the
    # selected tools (configured or explicitly declared for the future —
    # naming a future tool needs no network or auth); an existing lead
    # outside a newly selected tool list is surfaced honestly as an
    # unresolved conflict, never silently kept in an impossible plan.
    lead = None
    lead_source = 'Unknown'
    lead_conflict = None
    if answers['lead'] is not None and answers['lead'] != 'recommend':
        if is_worker_only(answers['lead']):
            fail('free worker-only route cannot be lead: ' + answers['lead'])
        if answers['lead'] not in tools:
            fail('explicit lead must be one of the selected tools: '
                 + (', '.join(tools) if tools else '(none selected)')
                 + '; add it to the tools answer or choose another lead')
        lead = answers['lead']
        lead_source = 'answers'
    elif answers['lead'] == 'recommend':
        lead = recommend_lead(tools)
        lead_source = 'recommended' if lead is not None else 'Unknown'
    elif current_doc is not None and current_doc['lead_agent']:
        if is_worker_only(current_doc['lead_agent']):
            lead = None
            lead_source = 'Unknown'
        elif tools and current_doc['lead_agent'] not in tools:
            lead = None
            lead_source = 'Unknown'
            lead_conflict = (
                'existing lead ' + current_doc['lead_agent']
                + ' is not among the selected tools ('
                + ', '.join(tools) + '); add it to the tools answer or '
                'choose a lead from them')
        else:
            lead = current_doc['lead_agent']
            lead_source = 'existing'
    else:
        lead = recommend_lead(tools)
        lead_source = 'recommended' if lead is not None else 'Unknown'

    # Budgets: real existing account mapping plus explicit declared shared
    # groups only. Never derived from subscription or AI-lab counts.
    # An already registered lead cannot be remapped without first clearing
    # its reservation; preserve the reservation and surface the conflict.
    accounts = dict(current_doc['accounts']) if current_doc else {}
    registered_lead = current_doc['lead_agent'] if current_doc else None
    groups = {}
    account_conflicts = []
    for name in tools:
        if answers['shared_groups'] and name in answers['shared_groups']:
            proposed_group = answers['shared_groups'][name]
            if registered_lead == name and \
                    accounts.get(name, name) != proposed_group:
                groups[name] = accounts.get(name)
                account_conflicts.append(
                    (name, accounts.get(name), proposed_group))
            else:
                groups[name] = proposed_group
        elif name in accounts:
            groups[name] = accounts[name]
        else:
            groups[name] = None
    known = sorted({g for g in groups.values() if g is not None})
    unknown_group = [name for name, g in sorted(groups.items())
                     if g is None]
    if not tools:
        single_budget = None
    else:
        single_budget = (len(known) <= 1 and len(tools) == 1) or \
            (len(known) == 1 and not unknown_group)
    workflows = TIER_LIMITS[tier] if tier is not None else None
    if single_budget is None or workflows is None:
        sequential = None
    else:
        sequential = single_budget and workflows == 1

    # Managed-Codex eligibility is separate from capability: an
    # agents.conf line named codex proves neither an installed managed
    # command nor advertised model efforts, protocol compatibility or
    # ownership. No configured agent is ever run to discover this.
    auto_eligible = lead == AUTO_BACKEND_LEAD
    auto_configured = AUTO_BACKEND_LEAD in detected
    if auto_eligible:
        auto_note = ('AUTO LOW/XHIGH: eligible only on the managed Codex '
                     'backend; '
                     + ('a codex route command is present in agents '
                        'metadata, which proves neither an installed '
                        'managed command nor advertised model efforts, '
                        'protocol compatibility or ownership'
                        if auto_configured else
                        'no codex route command is present in agents '
                        'metadata')
                     + '; capability stays Unknown and no configured '
                     'agent is run to discover it. AUTO uses explicit '
                     'work kinds plus manually recorded terminal '
                     'wakeups; there is no automatic planning detector, '
                     'hands-free scheduler or unmanaged TUI adoption, '
                     'and a pasted prompt never launches a nested '
                     'managed lead')
    elif lead is None:
        auto_note = ('AUTO LOW/XHIGH: unresolved lead; managed-Codex '
                     'eligibility and capability stay Unknown')
    else:
        auto_note = ('AUTO LOW/XHIGH: unsupported fixed backend for this '
                     'lead — distinct from unverified Codex capability; '
                     'effective effort stays fixed/Unknown')

    # Optional tracking preference: only an explicitly chosen level
    # adds anything (an unselected tracking leaves the plan output
    # byte-identical to the baseline). The proposal is one `unio track
    # mode` command with a strictly validated destination; the existing
    # tracking state is read honestly and a malformed state proposes no
    # track command until it is reconciled. No remote call is ever made.
    tracking_section = None
    track_command = None
    track_conflict = None
    if answers['tracking'] is not None:
        state = read_tracking_state(context['root'])
        tracking_now = tracking_current(state)
        # The native setter refuses changing directly from one non-off
        # destination to a different one, and only an explicit off
        # clears the destination. The planner refuses the same conflict
        # honestly before offering any executable setter: no track
        # command is proposed, nothing is written, and the owner is told
        # the explicit two-step path (run `unio track mode off`, then
        # choose the new repository) without either being run.
        if (tracking_now['configured'] and not tracking_now['error']
                and tracking_now['mode'] != 'off'
                and tracking_now['repo'] is not None
                and answers['tracking'] != 'off'
                and answers['tracking_repo'] != tracking_now['repo']):
            track_conflict = (
                'the tracking destination is already configured as '
                + tracking_now['repo'] + '; changing it directly to '
                + answers['tracking_repo'] + ' is refused by the native '
                'setter, so no track command is proposed here — '
                'explicitly run `unio track mode off` first, then choose '
                'the new repository; neither is run by this plan')
            track_command = None
        elif tracking_now['error']:
            track_command = None
        elif not policy_error:
            if answers['tracking'] == 'off':
                track_argv = ['unio', 'track', 'mode', 'off']
            else:
                track_argv = ['unio', 'track', 'mode', answers['tracking'],
                             '--repo', answers['tracking_repo']]
            track_command = {'argv': track_argv,
                             'shell': shlex.join(track_argv)}
        tracking_section = {
            'current': tracking_now,
            'proposed': {'mode': answers['tracking'],
                         'repo': answers['tracking_repo']},
            'command': track_command,
            'conflict': track_conflict,
        }

    # Commands use the canonical public paces of this baseline; the
    # stored schema-1 values stay compatibility data, not the proposed
    # command. Account mappings must precede lead registration because
    # `unio account` refuses to remap an already registered lead. An
    # already registered lead with a conflicting proposed mapping keeps
    # its reservation and emits no failing or unregister command. A
    # diagnostic plan proposes no setting-changing commands at all until
    # the existing policy is reconciled.
    commands = []
    if not policy_error:
        if not inside and tools:
            commands.append(['unio', 'init'] + list(tools))
        if pace is not None and (current_doc is None
                                 or current_doc['mode'] != stored_mode):
            commands.append(['unio', 'mode', pace])
        if tier is not None and (current_doc is None
                                 or current_doc['tier'] != tier):
            commands.append(['unio', 'tier', tier])
        if answers['shared_groups']:
            for agent in sorted(answers['shared_groups']):
                proposed_group = answers['shared_groups'][agent]
                if registered_lead == agent and \
                        accounts.get(agent, agent) != proposed_group:
                    continue
                if current_doc is None or \
                        current_doc['accounts'].get(agent) != proposed_group:
                    commands.append(['unio', 'account', agent,
                                     proposed_group])
        if lead is not None and (current_doc is None
                                 or current_doc['lead_agent'] != lead):
            commands.append(['unio', 'lead', lead])
        if track_command is not None:
            commands.append(track_command['argv'])

    unknowns = [
        'capacity/allowance per route: Unknown (no quota probe)',
        'authentication/login state per route: Unknown (no auth probe)',
        'effective model/effort per route: Unknown (not verified by CLI '
        'version or helper presence)',
        'reviewer availability: Unknown',
        'project review policy: not machine-resolved; stricter '
        'requirements may apply',
    ]
    if not tools:
        unknowns.insert(0, 'budget and sequential handoff: Unknown '
                        '(no configured or declared routes)')
        unknowns.insert(0, 'tools/routes: Unknown (none declared or '
                        'configured)')
    if lead is None:
        unknowns.insert(0, 'lead: Unknown (no eligible non-worker-only '
                        'route)')
    if lead_conflict:
        unknowns.insert(0, 'lead: ' + lead_conflict)
    for agent, cur_group, prop_group in account_conflicts:
        cur_desc = cur_group if cur_group is not None else (
            'unmapped (implicit ' + agent + ')')
        unknowns.insert(0, 'account mapping conflict for registered lead '
                        + agent + ': proposed group ' + prop_group
                        + ' differs from current ' + cur_desc
                        + '; reservation preserved (no automatic unregister '
                        'or failing account command emitted)')
    if policy_error:
        unknowns.insert(0, 'current work-policy: unresolved (unreadable '
                            'or malformed) — no setting-changing commands '
                            'are proposed until it is reconciled')
    if lead is not None and not tools:
        unknowns.append('lead ' + lead + ' is not among declared or '
                        'configured routes (none selected)')
    for name in unknown_group:
        unknowns.append(
            'budget group for ' + name + ': Unknown — declare shared_groups '
            'or map it with unio account')
    if tools_unconfigured:
        unknowns.append('not present in agents metadata (no agents.conf '
                        'line): ' + ', '.join(tools_unconfigured))
    if tracking_section is not None:
        if tracking_section['current']['error']:
            unknowns.insert(
                0, 'current tracking state: unresolved ('
                + tracking_section['current']['error']
                + ') — no track command is proposed until '
                'coord/tracking.json is reconciled')
        elif tracking_section['conflict']:
            unknowns.insert(
                0, 'tracking destination change refused: '
                + tracking_section['conflict'])
        unknowns.append(
            'tracking destination '
            + (tracking_section['proposed']['repo']
               or '(cleared on explicit off)')
            + ': existence, access and permissions Unknown (no remote '
            'call, no network)')

    notes = [
        'review plan follows the applicable owner/project policy, not the '
        'pace; proposed coverage is one independent external reviewer plus '
        'the lead',
        'reasoning effort, work pace, coordination slots and independent AI '
        'labs are separate; a shared budget does not establish a single '
        'AI lab',
        'mode command uses the canonical public pace (fast/balanced/'
        'thorough) of this baseline; '
        + ('the stored schema-1 value ' + stored_mode
           + ' is retained as compatibility data for older engines'
           if stored_mode is not None else
           'stored schema-1 values (yolo/medium/safe) remain accepted '
           'input aliases and compatibility data for older engines'),
    ]
    if policy_error:
        notes.insert(0, 'diagnostic plan: the existing work-policy is '
                       'unreadable/malformed, so the current state stays '
                       'unresolved and no settings commands are proposed; '
                       'reconcile coord/work-policy.json first')
    if not inside and tools:
        notes.append(
            'unio init precondition: run inside a committed git repo clone '
            '(at least one commit / valid HEAD)')
    if account_conflicts:
        notes.append(
            'registered lead reservation preserved: remapping an already '
            'registered lead requires an explicit owner decision and clear '
            'first, so no failing account command or destructive unregister '
            'was proposed')
    if sequential:
        notes.append(
            'one shared subscription: default is sequential handoff — '
            'explicitly close/retire the lead session and release its '
            'reservation before a worker run, then re-register for later '
            'lead work; never keep an open but unregistered lead and '
            'never kill its CLI')
    if answers['lead_plus_worker'] and single_budget:
        notes.append(
            'lead-plus-one-worker is recorded only as an owner preference '
            'for a future per-task native one-use 15-minute consent and '
            'narrow temporary tier at dispatch; it is never precreated or '
            'persisted by this plan')
    if tracking_section is not None:
        notes.append(
            'tracking: plan-only proposal of one native `unio track '
            'mode` command; ' + TRACKING_NOTE + '; the native track '
            'setter decides and this plan never activates anything, '
            'grants permission or changes the pace or tier')

    # The plan's answers echo keeps the default output byte-identical
    # when tracking is unselected: the two optional keys appear only
    # when a tracking level was actually chosen.
    answers_view = dict(answers)
    if answers_view.get('tracking') is None:
        answers_view.pop('tracking', None)
        answers_view.pop('tracking_repo', None)

    plan = {
        'schema_version': SCHEMA_VERSION,
        'kind': KIND,
        'diagnostic': policy_error,
        'plan_only': True,
        'applied': False,
        'writes': 0,
        'provider_calls': 0,
        'note': NOTE,
        'project': {'root': context['root'], 'inside_project': inside},
        'detected': {'agents': detected,
                     'source': context['agents']['source'],
                     'error': context['agents']['error']},
        'current': {
            'present': current['present'],
            'mode': current_doc['mode'] if current_doc else None,
            'public_pace': MODE_TO_PACE[current_doc['mode']]
            if current_doc else None,
            'tier': current_doc['tier'] if current_doc else None,
            'lead': current_doc['lead_agent'] if current_doc else None,
            'accounts': current_doc['accounts'] if current_doc else None,
            'error': current['error'],
        },
        'answers': answers_view,
        'proposed': {
            'pace': pace,
            'pace_source': pace_source,
            'stored_mode': stored_mode,
            'tier': tier,
            'tier_source': tier_source,
            'workflows_per_budget': workflows,
            'lead': lead,
            'lead_source': lead_source,
            'budget_groups': groups,
            'single_budget': single_budget,
            'sequential_handoff': sequential,
            'auto_effort': {'route': AUTO_BACKEND_LEAD,
                            'eligible': auto_eligible,
                            'route_command_in_metadata': auto_configured,
                            'capability': 'Unknown',
                            'note': auto_note},
            'review': {'external_reviewers_proposed': 1, 'plus_lead': True,
                       'policy': 'applicable owner/project policy '
                                 '(not machine-resolved)',
                       'stricter_may_apply': True},
            'lead_plus_worker_preference':
                bool(answers['lead_plus_worker'] and single_budget),
        },
        'commands': [{'argv': argv, 'shell': shlex.join(argv)}
                     for argv in commands],
        'starter_prompt': starter_prompt(plan_tools=tools, groups=groups,
                                         pace=pace, tier=tier, lead=lead,
                                         auto_note=auto_note,
                                         sequential=sequential,
                                         preference=bool(
                                             answers['lead_plus_worker']
                                             and single_budget),
                                         goal=answers['goal'],
                                         unknowns=unknowns,
                                         known_count=len(known),
                                         diagnostic=policy_error,
                                         superpowers=superpowers),
        'unknowns': unknowns,
        'notes': notes,
    }
    if tracking_section is not None:
        plan['tracking'] = tracking_section
    return plan


def superpowers_request(kind):
    """One short plain-language request; a preference, never activation.

    Availability and use stay unverified: no skill is downloaded,
    loaded, executed or searched for here, and the values reaching
    this function are only the known 'plan'/'task' choices. The
    request ends with planning or that one task, so it adds no pause,
    grants no authority and never reasks for approved work.
    """
    tail = (' Skill availability and use are unverified. If missing, '
            'say so and follow normal Unio workflow. No installation, '
            'nested agents or permission changes.')
    if kind == 'plan':
        return ('Use Superpowers for planning only if available. Use '
                'brainstorming and writing-plans to compare options and '
                'propose scoped tasks with checks. Then follow existing '
                'Unio approvals and instructions. Do not pass this '
                'request to workers.' + tail)
    return ('Use one relevant Superpowers skill for the single task in '
            'the goal, such as systematic-debugging for a bug. If '
            'unclear, identify the task first. For delegated work '
            'include that request once in its assignment. Do not carry '
            'it to other tasks.' + tail)


def starter_prompt(plan_tools, groups, pace, tier, lead, auto_note,
                   sequential, preference, goal, unknowns, known_count,
                   diagnostic, superpowers='off'):
    lines = [
        'You are the proposed lead for this Unio project; this plan is '
        'not applied yet. Inspect the current instructions and settings '
        'first and do only authorized setup; do not start nested '
        'sessions and do not assume this plan was accepted. Plan and '
        'delegate; do not run paid fallback and do not bypass STOP.',
        '',
        'Goal (owner text, verbatim):',
        goal if goal is not None else 'Unknown — ask the owner.',
        '',
    ]
    if superpowers in ('plan', 'task'):
        lines.append(superpowers_request(superpowers))
        lines.append('')
    if pace is not None:
        lines.append('Pace: ' + PACE_DESCRIPTIONS[pace])
        lines.append('Mode: ' + pace + ' (stored schema-1 value '
                     + PACE_TO_MODE[pace] + ').')
    else:
        lines.append('Pace: Unknown — the existing work-policy is '
                     'unreadable; reconcile coord/work-policy.json '
                     'before any settings change.')
    if tier is not None:
        lines.append('Coordination tier: ' + tier + ' — '
                     + TIER_BLURB[tier] + '.')
    else:
        lines.append('Coordination tier: Unknown — reconcile the '
                     'existing work-policy first.')
    lines.append('Routes: ' + (', '.join(
        name + ' (budget group ' + (groups[name] or 'Unknown') + ')'
        for name in plan_tools) if plan_tools
        else 'Unknown — none declared or configured'))
    lines.append('Lead: ' + (lead or 'Unknown') + '. Workers: ' + (
        ', '.join(name for name in plan_tools if name != lead)
        if plan_tools else 'Unknown'))
    lines.append(auto_note + '.')
    lines.append(
        'Review: one independent external reviewer plus the lead, '
        'following the applicable owner/project policy; stricter '
        'requirements may apply.')
    if known_count >= 2:
        lines.append(
            'Independent-lab review: the routes span multiple declared '
            'budget groups, which does not establish independent AI labs '
            'by itself; independent AI lab and reviewer availability stay '
            'Unknown, and a missing independent lab is disclosed, not '
            'assumed.')
    elif known_count == 1:
        lines.append(
            'Independent-lab review: all mapped routes share one budget '
            'group, which does not establish a single AI lab; independent '
            'AI lab and reviewer availability stay Unknown, and a missing '
            'independent lab is disclosed honestly.')
    else:
        lines.append(
            'Independent-lab review: Unknown — budget groups and '
            'independent AI lab availability are not established; a '
            'missing independent lab is disclosed, not assumed.')
    if sequential:
        lines.append(
            'Sequential handoff on one shared subscription: explicitly '
            'close/retire the lead session and release its reservation '
            'before any worker run, then re-register for later lead work. '
            'Never keep an open but unregistered lead and never kill its '
            'CLI.')
    if preference:
        lines.append(
            'Owner preference only: lead plus one shared-budget worker '
            'would need a future per-task native one-use 15-minute consent '
            'and a narrow temporary tier at dispatch; it is not precreated '
            'here.')
    lines.append('Unknowns: ' + '; '.join(unknowns))
    lines.append('')
    lines.append(
        'First slice: follow the project\'s lead/worker policy. When '
        'inline work is allowed, start with a local first trial — one '
        'small end-to-end change plus the meaningful checks you know. '
        'When delegation is required, hand off a bounded slice with '
        'explicit checks, an explicit handoff (what changed, which '
        'checks ran, what remains) and a progress estimate. Keep every '
        'handoff explicit.')
    return '\n'.join(lines)


def render_json(plan):
    return json.dumps(plan, ensure_ascii=True, sort_keys=True, indent=2)


def render_text(plan):
    proposed = plan['proposed']
    current = plan['current']
    lines = ['== unio onboard: read-only plan (not applied) ==',
             'kind     : ' + plan['kind'],
             'note     : ' + plan['note'],
             'project  : ' + (plan['project']['root']
                             if plan['project']['inside_project']
                             else 'not inside a Unio project')]
    if plan['detected']['source']:
        lines.append('agents   : ' + (
            ', '.join(plan['detected']['agents']) or '(none)')
            + ' (source: ' + plan['detected']['source'] + ')')
    else:
        lines.append('agents   : (none — ' + plan['detected']['error'] + ')')
    if plan['project']['inside_project'] and current['present'] \
            and current['mode']:
        lines.append(
            'current  : mode %s (%s), tier %s, lead %s, accounts %s'
            % (current['mode'], current['public_pace'], current['tier'],
               current['lead'] or 'none',
               json.dumps(current['accounts'], sort_keys=True)))
    elif plan['project']['inside_project'] and not current['present']:
        lines.append('current  : no coord/work-policy.json yet (missing '
                     'policy uses defaults: mode medium/balanced, tier low, '
                     'lead none, accounts {})')
    elif plan['project']['inside_project']:
        lines.append('current  : unreadable — ' + (current['error']
                                                  or 'unknown state'))
        if plan['diagnostic']:
            lines.append('state    : unresolved — read-only diagnostic '
                         'plan; no setting-changing commands until the '
                         'existing work-policy is reconciled')
    else:
        lines.append('current  : not a Unio project (new-project defaults '
                     'proposed)')
    answers = plan['answers']
    goal = answers['goal']
    lines.append('answers  : tools=[%s] lead=%s goal=%s pace=%s tier=%s '
                 'shared_groups=%s lead_plus_worker=%s'
                 % (', '.join(answers['tools'] or []),
                    answers['lead'] or 'unspecified',
                    (goal[:60] + '...') if goal and len(goal) > 60
                    else (goal or 'unspecified'),
                    answers['pace'] or 'unspecified',
                    answers['tier'] or 'unspecified',
                    json.dumps(answers['shared_groups'] or {},
                               sort_keys=True),
                    'unspecified' if answers['lead_plus_worker'] is None
                    else str(answers['lead_plus_worker']).lower()))
    lines.append('proposed : pace %s (stored mode %s), tier %s — %s'
                 % (proposed['pace'].capitalize() if proposed['pace']
                    else 'Unknown',
                    proposed['stored_mode'] or 'Unknown',
                    proposed['tier'] or 'Unknown',
                    TIER_BLURB[proposed['tier']] if proposed['tier']
                    else 'one workflow per shared budget not proposed '
                    'until the existing work-policy is reconciled'))
    lines.append('           lead: %s (%s)'
                 % (proposed['lead'] or 'Unknown', proposed['lead_source']))
    lines.append('           groups: ' + (', '.join(
        '%s=%s' % (name, group or 'Unknown')
        for name, group in sorted(proposed['budget_groups'].items()))
        or 'Unknown'))
    lines.append('           shared single budget: %s; sequential handoff: %s'
                 % ('Unknown' if proposed['single_budget'] is None
                    else ('yes' if proposed['single_budget'] else 'no/Unknown'),
                    'Unknown' if proposed['sequential_handoff'] is None
                    else ('yes' if proposed['sequential_handoff'] else 'no')))
    lines.append('review   : one independent external reviewer plus the '
                 'lead, per applicable owner/project policy (not '
                 'machine-resolved; stricter may apply)')
    lines.append('auto     : ' + proposed['auto_effort']['note'])
    if 'tracking' in plan:
        tracking = plan['tracking']
        destination = (tracking['proposed']['repo']
                       if tracking['proposed']['mode'] != 'off'
                       else 'none (destination cleared on explicit off)')
        lines.append('tracking : current %s; proposed %s — destination %s'
                     % (tracking_current_text(tracking['current']),
                        tracking['proposed']['mode'], destination))
        if tracking['command'] is None:
            if tracking['conflict']:
                lines.append('           destination change refused: '
                             + tracking['conflict'])
            else:
                lines.append('           no track command proposed (the '
                             'existing tracking state is unreadable or '
                             'the work-policy is unresolved); reconcile '
                             'first')
    lines.append('commands : plan only, NOT run:')
    if plan['commands']:
        for item in plan['commands']:
            lines.append('  $ ' + item['shell'])
    elif plan['diagnostic']:
        lines.append('  (none — diagnostic plan; no settings commands '
                     'until the existing work-policy is reconciled)')
    else:
        lines.append('  (none — existing choices already match the '
                     'proposal)')
    lines.append('starter prompt (copyable):')
    lines.append('-----BEGIN STARTER PROMPT-----')
    lines.extend('  ' + line if line else '' for line
                 in plan['starter_prompt'].splitlines())
    lines.append('-----END STARTER PROMPT-----')
    lines.append('unknowns :')
    lines.extend('  - ' + item for item in plan['unknowns'])
    lines.extend('note     : ' + item for item in plan['notes'])
    return '\n'.join(lines)


def ask(prompt):
    try:
        return input(prompt)
    except EOFError:
        fail('input ended; no plan was produced (nothing was written)')


def ask_valid(prompt, validate, error):
    for _ in range(MAX_ATTEMPTS):
        value = ask(prompt).strip()
        if validate(value):
            return value
        out('unio onboard: ' + error)
    fail('too many invalid answers; no plan was produced')


PACE_MENU = {'1': 'fast', '2': 'balanced', '3': 'thorough'}


def pace_menu_choice(value):
    """Menu number or public pace name (case-insensitive) -> pace.

    Preserves the numeric menu path exactly; adds the public pace
    names accepted case-insensitively alongside the numbers.
    """
    v = value.strip().lower()
    if v in ('', '1', '2', '3'):
        return PACE_MENU[v or '2']
    if v in PACE_MENU.values():
        return v
    return None


def ask_tracking(context, pace):
    """Optional tracking mode selection; plan-only, never activation.

    Returns (mode, repo), or (None, None) when skipped or kept: Enter
    keeps the current tracking state and proposes nothing (an
    unselected tracking leaves the plan output unchanged). A chosen
    level only adds one `unio track mode` proposal; no remote call is
    made and nothing is activated, written or granted.
    """
    out('Tracking (optional): link Unio status updates to one GitHub '
        'repository; every level only proposes the native command.')
    for level in TRACKING_LEVELS:
        out('   ' + level + ' — ' + TRACKING_DESCRIPTIONS[level])
    out('   ' + TRACKING_NOTE + '.')
    current = tracking_current(read_tracking_state(context['root']))
    out('   current: ' + tracking_current_text(current))
    if pace == 'fast':
        out('   Fast pace: Lightweight is usually enough (suggestion '
            'only; nothing is activated or changed).')
    raw = ask_valid(
        '   tracking mode [off/lightweight/standard/full] '
        '(Enter = keep current/skip): ',
        lambda v: v == '' or v.lower() in TRACKING_LEVELS,
        'choose off, lightweight, standard or full (Enter keeps the '
        'current state)')
    if not raw:
        return None, None
    mode = raw.lower()
    if mode == 'off':
        return 'off', None
    repo = ask_valid(
        '   tracking repo OWNER/REPO (destination for tracking): ',
        is_repo_spec,
        'tracking repo must be a strict OWNER/REPO destination (each '
        'part 1-99 characters, starting with a letter or digit, then '
        'letters, digits, hyphen, underscore or dot, not ending in . '
        'or .git; no options, spaces or control characters)')
    return mode, repo


def interactive_answers(context, banner=None, goal_default=None):
    """Four basic questions in owner order; conditional follow-ups only
    where needed; advanced settings optional.

    The optional banner replaces the opening read-only notice (the
    interactive managed lead start reuses this flow with its own honest
    notice), and an optional bounded goal_default lets an empty answer
    keep an existing goal (for example the requested goal file text);
    an unusable default is dropped, never trimmed into a different
    meaning."""
    detected = context['agents']['names']
    out(banner or ('unio onboard: read-only plan; nothing will be '
                   'applied, written or launched.'))
    shown = ', '.join(detected) if detected else '(no configured agents found)'
    default = ' (Enter = all detected)' if detected else ''
    raw = ask_valid(
        '1. Which AI subscriptions or tools will you use? detected: %s%s\n'
        '   names, separated by spaces or commas: ' % (shown, default),
        lambda v: True, 'unexpected input')
    if not raw and detected:
        tools = list(detected)
    else:
        tools = []
        for name in raw.replace(',', ' ').split():
            if name not in tools:
                tools.append(name)
        for name in tools:
            if not is_label(name):
                fail('invalid tool name: %r' % (name,))

    lead = None
    for _ in range(MAX_ATTEMPTS):
        value = ask(
            '2. Which AI should lead? (a name, or "recommend" to decide '
            'after the goal)\n   lead: ').strip()
        if value == 'recommend':
            lead = value
            break
        if is_worker_only(value):
            out('unio onboard: free worker-only routes cannot lead')
        elif not is_label(value):
            out('unio onboard: lead must be a name or "recommend"')
        elif value not in tools:
            out('unio onboard: lead must be one of the selected tools: '
                + (', '.join(tools) if tools else '(none selected)'))
        else:
            lead = value
            break
    if lead is None:
        fail('too many invalid answers; no plan was produced')

    if goal_default is not None and (not is_plain_text(goal_default)
                                     or len(goal_default) > MAX_GOAL):
        goal_default = None
    if goal_default:
        shown = goal_default if len(goal_default) <= 60 \
            else goal_default[:57] + '...'
        goal_prompt = ('3. What do you want to build or improve?\n'
                       '   goal (Enter = keep the existing goal: %s): '
                       % shown)

        def goal_valid(value, default=goal_default):
            text = value or default
            return bool(text) and len(text) <= MAX_GOAL \
                and is_plain_text(text)
    else:
        goal_prompt = '3. What do you want to build or improve?\n   goal: '

        def goal_valid(value):
            return bool(value) and len(value) <= MAX_GOAL \
                and is_plain_text(value)
    goal = ask_valid(goal_prompt, goal_valid,
                     'goal must be nonempty printable text of at most %d '
                     'characters' % MAX_GOAL)
    if not goal:
        goal = goal_default

    out('4. How would you prefer to work?')
    out('   1. ' + PACE_DESCRIPTIONS['fast'])
    out('   2. ' + PACE_DESCRIPTIONS['balanced'])
    out('   3. ' + PACE_DESCRIPTIONS['thorough'])
    raw = ask_valid('   choice [1-3 or fast/balanced/thorough] (Enter = 2): ',
                    lambda v: pace_menu_choice(v) is not None,
                    'choose 1, 2 or 3, or fast, balanced or thorough')
    pace = pace_menu_choice(raw)

    shared_groups = {}
    if len(tools) > 1:
        mapped = context['current']['doc']['accounts'] \
            if context['current']['present'] and context['current']['doc'] \
            else {}
        unmapped = [name for name in tools if name not in mapped]
        if unmapped:
            raw = ask_valid(
                'Do these routes share one subscription/login? '
                '(yes/no/unknown)\n   shared: ',
                lambda v: v in ('yes', 'no', 'unknown'),
                'answer yes, no or unknown')
            if raw == 'yes':
                label = ask_valid(
                    'Shared budget group label for them (shown with unio '
                    'account):\n   label: ',
                    is_label, 'invalid group label')
                for name in unmapped:
                    shared_groups[name] = label
            elif raw == 'no':
                for name in unmapped:
                    shared_groups[name] = name + '-own'

    tier = None
    preference = None
    tracking = None
    tracking_repo = None
    raw = ask_valid(
        'Adjust advanced settings now? (tier, lead+worker preference; '
        'type tracking to pick a tracking mode) [y/N]: ',
        lambda v: v in ('', 'y', 'n', 'yes', 'no')
        or v.lower() == 'tracking',
        'answer y or n, or type tracking')
    if raw in ('y', 'yes'):
        raw = ask_valid('   tier [low/medium/high] (Enter = low): ',
                        lambda v: v in ('', 'low', 'medium', 'high'),
                        'tier must be low, medium or high')
        tier = raw or 'low'
        raw = ask_valid('   prefer lead plus one shared-budget worker? '
                        '(future per-task native consent only) [y/N]: ',
                        lambda v: v in ('', 'y', 'n', 'yes', 'no'),
                        'answer y or n')
        preference = raw in ('y', 'yes')
    elif raw.lower() == 'tracking':
        tracking, tracking_repo = ask_tracking(context, pace)

    return {'tools': tools, 'lead': lead, 'goal': goal, 'pace': pace,
            'shared_groups': shared_groups or None, 'tier': tier,
            'lead_plus_worker': preference, 'tracking': tracking,
            'tracking_repo': tracking_repo}


def usage():
    return ('usage: unio onboard [--answers FILE] [--json] '
            '[--superpowers off|plan|task]\n'
            'Read-only quick-onboarding plan: four basic questions '
            '(tools/subscriptions, lead choice, goal, preferred pace),\n'
            'a current-versus-proposed workflow, exact native commands '
            'and a copyable starter prompt.\n'
            'Plan only: nothing is applied, written or launched; no '
            'agent/model/auth/quota probes. Works outside projects.\n'
            'Noninteractive use requires --answers FILE (bounded strict '
            'JSON, schema 1); it never waits for input.\n'
            '--superpowers off|plan|task is a prompt preference only '
            '(no saved preference, no download or probe)\n'
            '  off    default, the plan is identical to today\'s '
            'output\n'
            '  plan   adds one request to the starter prompt, use the '
            'Superpowers brainstorming and\n'
            '        writing-plans skills (' + SUPERPOWERS_SOURCE
            + ') for planning if available, then follow existing '
            'Unio approvals and instructions\n'
            '  task   adds one request to the starter prompt, use one '
            'fitting Superpowers skill (for example\n'
            '        systematic-debugging) for the single task named '
            'in the goal\n'
            'Both are requests, not activation. Availability and use '
            'are unverified, skills are used only if already\n'
            'present, and the normal Unio workflow applies '
            'otherwise.\n'
            'See docs/QUICK-ONBOARDING.md.')


def main():
    args = sys.argv[1:]
    as_json = False
    answers_path = None
    pending_answers = False
    superpowers = 'off'
    superpowers_given = False
    pending_superpowers = False
    for arg in args:
        if pending_answers:
            if answers_path is not None:
                fail('duplicate --answers')
            answers_path = arg
            pending_answers = False
        elif pending_superpowers:
            if arg not in SUPERPOWERS_VALUES:
                fail('invalid --superpowers value: %s (choose off, plan '
                     'or task)\n%s' % (arg, usage()))
            superpowers = arg
            pending_superpowers = False
        elif arg == '--answers':
            if answers_path is not None:
                fail('duplicate --answers')
            pending_answers = True
        elif arg == '--superpowers':
            if superpowers_given:
                fail('duplicate --superpowers')
            superpowers_given = True
            pending_superpowers = True
        elif arg.startswith('--superpowers='):
            if superpowers_given:
                fail('duplicate --superpowers')
            value = arg.split('=', 1)[1]
            if value not in SUPERPOWERS_VALUES:
                fail('invalid --superpowers value: %s (choose off, plan '
                     'or task)\n%s' % (value, usage()))
            superpowers = value
            superpowers_given = True
        elif arg == '--json':
            if as_json:
                fail('duplicate --json')
            as_json = True
        elif arg in ('--help', '-h'):
            out(usage())
            return
        else:
            fail('unsupported argument: %s\n%s' % (arg, usage()))
    if pending_answers:
        fail('--answers requires a file path')
    if pending_superpowers:
        fail('--superpowers requires a value (off, plan or task)')

    root = find_project_root()
    context = {'root': root,
               'agents': read_agents_metadata(root),
               'current': read_current_policy(root)}

    if answers_path is not None:
        answers = normalize_answers(load_answers(answers_path))
    elif sys.stdin.isatty():
        answers = normalize_answers(
            dict(interactive_answers(context), schema_version=SCHEMA_VERSION))
    else:
        fail('noninteractive use requires --answers FILE (or --help); '
             'not waiting for input')

    plan = build_plan(answers, context, superpowers)
    if as_json:
        out(render_json(plan))
    else:
        out(render_text(plan))


if __name__ == '__main__':
    main()

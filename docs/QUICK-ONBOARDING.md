# Quick onboarding plan

First slice of the quick-onboarding contract. See
docs/development/contracts/QUICK-ONBOARDING-V3.md (observed plan/copy
corrections) over the V2 lead disposition and QUICK-ONBOARDING-V1.md
for the authoritative behavioral contract; this guide explains how to
use the command.

`unio onboard [--answers FILE] [--json] [--superpowers off|plan|task]`
asks four basic questions in owner order and prints a read-only
current-versus-proposed workflow plan: exact native commands and a
copyable starter prompt. It is a plan only. Nothing is applied,
written or launched: no settings, grants, tier, registration, auth,
tracking or provider calls. The one place a confirmed plan can be
applied is the interactive managed lead start described below. This
command never fakes an apply.

It works outside projects (new-project defaults) and inside an existing
project (current choices are read and preserved when unspecified).

## Command

```text
unio onboard [--answers FILE] [--json] [--superpowers off|plan|task]
```

- On a TTY without `--answers`, the four basic questions are asked
  interactively, in owner order:
  1. Which AI subscriptions or tools will you use?
  2. Which AI should lead? (a name, or `recommend` to decide after the
     goal is known)
  3. What do you want to build or improve?
  4. How would you prefer to work?
- Question 4 shows the descriptions before the labels:
  - Build quickly — Fast: test the essentials and accept more
    follow-up fixes; good for prototypes/early experiments.
  - Keep a balance — Balanced: steady progress, check important
    interactions and review meaningful changes.
  - Check thoroughly — Thorough: smaller steps, broader tests and
    careful risk review; good for sensitive changes.
- Question 4 accepts the menu numbers `1`, `2` or `3`, or the pace
  names `fast`, `balanced` or `thorough` in any capitalization. Enter
  alone keeps the default Balanced.
- A shared-subscription/group follow-up is asked only where needed
  (two or more routes whose budget group is not already mapped), and
  the advanced-settings prompt is optional: answer `y` to adjust the
  tier or the lead-plus-worker preference, type `tracking` to pick an
  optional tracking mode, or press Enter to keep the current settings.
- Typing `tracking` at the advanced prompt lists the four tracking
  levels (`off`, `lightweight`, `standard`, `full`) with the current
  state and asks for one. Enter keeps the current tracking settings and
  proposes nothing. Every level except `off` then asks for the tracking
  repository as a strict `OWNER/REPO` destination. Under the Fast pace
  the prompt mentions Lightweight as a usual fit, as a suggestion
  only. The choice
  adds one `unio track mode` proposal to the plan. Tracking is never
  set automatically.
- Without a TTY and without `--answers`, the command refuses
  immediately; it never hangs waiting for input.

## Answers file (noninteractive)

`--answers FILE` takes a bounded strict JSON object, schema 1. Both the
interactive answers and the file go through the same validated plan
builder. Unknown keys, duplicate keys, wrong types, control
characters, path-like or oversize values are rejected with exit 2 and
no plan. Paths with spaces are supported.

```json
{
  "schema_version": 1,
  "tools": ["codex", "claude"],
  "lead": "recommend",
  "goal": "build a demo site with login",
  "pace": "balanced",
  "shared_groups": {"codex": "chatgpt", "claude": "chatgpt"},
  "tier": "low",
  "lead_plus_worker": false,
  "tracking": "lightweight",
  "tracking_repo": "OWNER/REPO"
}
```

All fields except `schema_version` are optional. `tracking` and
`tracking_repo` are optional and only add one `unio track mode`
proposal, never an applied setting. `tracking` is one of `off`,
`lightweight`, `standard` or `full`, and every level except `off`
requires `tracking_repo` as a strict `OWNER/REPO` destination (ASCII
letters, digits, hyphen, underscore and dot). `off` takes no repo,
because an explicit off clears the destination. Tracking is never set
automatically and an unselected tracking leaves the plan unchanged.
`pace` accepts the
public names `fast`/`balanced`/`thorough` and the legacy machine values
`yolo`/`medium`/`safe`; the plan always reports the public pace and the
stored schema-1 mode. `lead` accepts a name or `recommend`, and an
explicit lead must be one of the selected tools — choosing a lead
outside them is refused with an actionable error instead of building
an impossible plan. Naming an explicitly declared but unconfigured
future tool is fine and needs no network, auth or probe; it is only
flagged as not present in the agents metadata. An existing project
lead that falls outside a newly explicit selected tool list is
surfaced as an unresolved conflict, never silently kept. Free
worker-only routes (for example `copilot`, `perplexity`, `*-free` or
`zen-*` names) can never be lead: choosing one is refused honestly.

## What the plan shows

- Current versus proposed workflow: stored mode with its public pace,
  tier, lead and account mapping, or an honest absent-policy defaults
  summary / unreadable diagnostic state. A truly missing
  `coord/work-policy.json` inside an existing project uses the native
  defaults (`mode medium/balanced`, `tier low`, `lead none`,
  `accounts {}`) and is not unreadable. An unreadable, unsafe (symlinked
  or hardlinked) or malformed existing work-policy is different: the plan
  becomes a read-only diagnostic with unresolved current state and no
  setting-changing commands until the owner reconciles
  `coord/work-policy.json`. Strict schema checks (duplicate keys,
  nonfinite constants, unknown or missing keys, wrong types, invalid
  `updated_at`) match the native read boundary.
- Detected tools, from the existing agents.conf metadata only (agent
  names; project `coord/agents.conf` takes precedence). An existing but
  unreadable project agents.conf is reported as an error and never
  silently ignored in favor of global metadata; a missing project file
  does use the global metadata. No configured agent, model, binary,
  auth or quota is ever probed or executed.
- Budget groups derived only from the real existing account mapping
  (`coord/work-policy.json`) or explicitly declared `shared_groups` —
  never from subscription or AI-lab counts. Unmapped routes stay
  Unknown with a pointer to `unio account`.
- An optional tracking selection (typed `tracking` at the advanced
  prompt, or the `tracking`/`tracking_repo` answers) adds exactly one
  `unio track mode` command with a strictly validated `OWNER/REPO`
  destination, listed after the lead command and never run. The
  existing `coord/tracking.json` is read honestly: missing means the
  unconfigured local default off with no automatic tracking, and an
  unreadable or malformed state proposes no track command until it is
  reconciled. No remote call is ever made, so the destination's
  existence, access and permissions stay Unknown.
- Proposed defaults: existing choices are preserved when unspecified;
  a new project proposes Balanced and the conservative low tier — one
  independent workflow per shared provider/account budget, including
  the lead.
- Exact native commands as argv and safely quoted shell text
  (`unio init`, `unio mode`, `unio tier`, `unio account`,
  `unio lead`). `unio account` mappings are listed before `unio lead`
  registration because the native engine refuses to remap an already
  registered lead; if a project already has a registered lead whose
  proposed group differs, the planner preserves its reservation and
  surfaces the mapping conflict instead of emitting a failing command or
  a destructive `unio lead none`. When `unio init` is proposed, it
  requires running inside a committed git repository clone (at least one
  commit / valid `HEAD`). Commands use the canonical public paces
  (`fast`/`balanced`/`thorough`) of this baseline; the stored schema-1
  values (`yolo`/`medium`/`safe`) remain accepted input aliases and
  compatibility data for older engines, and fresh plans or help never
  promote the legacy `yolo` command. Commands are listed, never run.
- A copyable starter prompt built from the actual selected routes and
  Unknowns. It addresses a conditional proposed lead (never a
  "registered" one): it tells the lead to inspect the current
  instructions and settings, do only authorized setup, start no nested
  sessions and not assume acceptance; the first slice follows the
  project's lead/worker policy (a local first trial only when inline
  work is allowed); and it discloses the independent-lab review gap
  honestly — a shared budget group does not establish a single AI lab
  (nor do multiple budget groups establish independent labs), so
  independent AI lab and reviewer availability stay Unknown. Reasoning
  effort, work pace, coordination slots and independent AI labs are
  kept separate.
- Explicit Unknowns: capacity/allowance, authentication, effective
  model/effort (never claimed from CLI version or helper presence),
  reviewer availability and unresolved project review policy.

## Optional Superpowers request

`--superpowers off|plan|task` is a prompt preference only. `off` (the
default when omitted) keeps the plan byte-identical to the plain
command and nothing is saved between runs. `plan` or `task` adds one
short request to the copyable starter prompt — in both the text and
the `--json` view — and changes nothing else. The value is one of the
three known choices, not an arbitrary skill name or path.

- With `--superpowers plan` the request asks the lead to use the
  [Superpowers](https://github.com/obra/superpowers) brainstorming and
  writing-plans skills for planning if available, then follow existing
  Unio approvals and instructions. The request is not passed to
  workers.
- With `--superpowers task` the request asks for one fitting skill,
  for example systematic-debugging for a bug, for the single task named
  in the goal. For delegated work the request is included once in that
  assignment and is not carried to other tasks.

Both wordings are honest. This is a request, not an activation.
Availability and use are unverified, skills are used only if already
present, missing ones are reported, and the normal Unio workflow
applies otherwise. Nothing is installed, no nested agents are started
and no permissions change. The skill request ends with planning or
that one task and adds no pause, no new approval step and no second
team, so authorized work continues under the ordinary Unio gates and
STOP. The original owner goal stays separate and verbatim.

```text
# planning phase: ask for brainstorming + writing-plans in the prompt
unio onboard --answers plan.json --json --superpowers plan

# one named task: ask for one fitting skill (for example
# systematic-debugging) in the prompt
unio onboard --answers task.json --superpowers task

# identical to no flag at all
unio onboard --answers plan.json --superpowers off
```

In an existing session you can make the same request yourself in plain
language, without rerunning the command. For example:

> Use Superpowers for planning only if available. Use brainstorming
> and writing-plans to compare options and propose scoped tasks with
> checks. Then follow existing Unio approvals and instructions. Do not
> pass this request to workers. Skill availability and use are
> unverified. If missing, say so and follow normal Unio workflow. No
> installation, nested agents or permission changes.

## One shared subscription

When the selected routes resolve to one shared budget, the default is
sequential handoff: explicitly close/retire the lead session and
release its reservation before a worker run, then re-register the lead
for later lead work. The plan never recommends an open but unregistered
lead and never recommends killing a lead CLI. `lead_plus_worker: true`
records only an owner preference for a future per-task native one-use
15-minute consent and a narrow temporary tier at dispatch; nothing is
precreated or persisted by this command.

## Review and effort honesty

- The proposed review coverage is one independent external reviewer
  plus the lead, following the applicable owner/project policy — not
  hardcoded counts from the pace. Stricter or unresolved requirements
  are flagged, and a prose policy is never claimed to be
  machine-resolved or enforced.
- AUTO LOW/XHIGH effort control is eligible only for the managed Codex
  backend route. Eligibility is separate from capability: an
  agents.conf line named codex proves neither an installed managed
  command nor advertised model efforts, protocol compatibility or
  ownership, so capability always stays Unknown and no configured
  agent is ever run to discover it. AUTO uses explicit work kinds plus
  manually recorded terminal wakeups; there is no automatic planning
  detector, hands-free scheduler or unmanaged TUI adoption, and a
  pasted prompt never launches a nested managed lead. Other leads keep
  a fixed unsupported backend — a distinct fact from unverified Codex
  capability. No model capability or effective effort is claimed from
  a version number or helper presence.
- Goal text is opaque data: it is copied verbatim into the starter
  prompt and never interpolated into or evaluated as a shell command.

## Guided setup at a managed lead start

`unio onboard` itself stays read-only and only previews. The one place
confirmed setup is applied is an interactive managed lead start: the first
`unio lead-session start` run on a terminal (TTY stdin and stdout,
human text output, no existing workspace owner session) offers the
same guided flow before admission. Only an explicit confirmation inside
that managed start can apply the plan. The standalone `unio onboard`
command never applies anything.

- The offer is explicit: run guided setup or skip. Skipping applies
  nothing, calls no provider, starts no worker and changes neither the
  requested `--model` nor the lead registration; the start proceeds
  exactly as before. Every required start argument is validated before
  the offer, so an invalid start can never mutate policy.
- Accepting reuses this planner's four basic questions verbatim, with
  the requested goal file offered as the editable goal default (press
  Enter to keep it). A confirmed typed goal is used for that start only,
  with the exact native goal semantics; the requested goal file itself
  is never rewritten. Declining, skipping, an invalid answer, ended
  input and every noninteractive path keep the requested goal exactly.
- A current-versus-proposed preview is shown before anything can
  change: pace (with its stored schema-1 mode), tier, lead and budget
  groups, plus the optional tracking proposal with its current mode and
  repository, the exact native commands and this route's requirement
  that the registered lead stays `codex`. Coordination pace and tier
  are presented as separate from the managed lead's requested reasoning
  effort (`--ceiling`/`--effort` are untouched).
- Nothing is applied until you explicitly confirm. The confirmation
  covers a goal-only change as well as the policy setters. Declining
  applies nothing and the start proceeds.
- On confirmation, only the proposed native `unio mode`, `unio tier`,
  `unio account`, `unio lead` and `unio track mode` commands run —
  through the real
  native policy engine, so its transaction lock, busy-state guards,
  real account mappings, owner holds and capacity limits always
  decide. Only `unio track mode off` and
  `unio track mode LEVEL --repo OWNER/REPO` apply here, and the track
  work actions never do. Proposals that would strand this start (a non-`codex` lead,
  or a `codex` account remap away from an explicit requested
  `--budget-label`) are refused without running, so the original lead
  registration and account mappings are preserved. Every applied and
  every refused command is reported honestly, including partial
  applies; the native admission still decides the start afterwards.
- Later interactive managed starts show a short current-choices summary
  and may reopen the same setup.
- Noninteractive invocations never wait: redirected input, `--json`,
  an existing started session, attach flows, `--help` and automation
  behave exactly as before.

## Exits

| Exit | Meaning |
| --- | --- |
| 0 | A plan was produced (it is still not applied; an unreadable existing work-policy yields a read-only diagnostic plan) |
| 2 | Invalid usage (including an invalid, missing or repeated `--superpowers` value), unreadable/malformed answers, a worker-only lead choice, an explicit lead outside the selected tools, or ended interactive input; no plan and no writes |

## What it does not do

- Apply, write or launch anything; change mode, tier, lead, accounts,
  grants, registration, auth or provider configuration
- Set, activate or write tracking. An explicit selection only adds one
  listed `unio track mode` command to the plan, and tracking is never
  proposed or set without an explicit choice
- Activate, install, load, copy, execute or search for any skill or
  plugin. `--superpowers` only adds one clearly-unverified request to
  the starter prompt
- Turn an unreadable or malformed existing work-policy (or project
  agents.conf) into invented defaults, setter commands or a silent
  fallback to global metadata
- Probe configured agents, models, binaries, authentication or quota
- Invent budgets, models, allowances or labs from subscription counts
- Claim authorization, readiness, acceptance, or that a later run will
  pass; claim atomic apply through separate existing setters
- Adopt or reconfigure an existing unmanaged TUI

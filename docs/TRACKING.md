# GitHub tracking

Unio can maintain short status updates on GitHub issues for one
repository you configure, and it can preview a release marker for one
existing issue. Both workflows use the GitHub CLI (`gh`) and GitHub is
the only provider. Nothing runs automatically and there is no ongoing
sync. Every remote change needs an explicit preview plus a separate
confirmed apply.

## Project tracking

Project tracking is a separate workflow from the release marker preview
documented below. The release flow previews one release tag and leaves
the issue edit to you or posts one opt-in comment. Project tracking
handles day-to-day GitHub issues instead and every change needs an
explicit confirmed action.

All work actions operate on the one explicitly configured repository.
The repository is never an action argument. It comes from the project's
`coord/tracking.json`, a different repository is refused, and every
action names its target by issue number inside that repository.

### Levels

| Level | What it allows |
| --- | --- |
| off | No remote tracking, which blocks every project action |
| lightweight | One replaceable status comment on an existing issue |
| standard | Planning issues, draft pull requests, labels and milestones |
| full | Project board, blockers, review outcomes, handoffs and decisions |

### Setting a level

`unio track mode` with no positional shows the current level, the
configured repository and whether it is configured. The first non-off
level requires an explicit repository and later changes reuse it. An
explicit off clears it.

```text
unio track mode lightweight --repo OWNER/REPO
```

A missing setting means an unconfigured local default of off with no
automatic tracking, and the one-shot release preview and apply below
still work in that state. Once configured, off blocks all remote track
operations, including the release preview and apply. Each non-off level
only permits its exact repository.

### Work actions

Each action pairs one preview with one apply. The usage is
`unio track work preview ACTION [OPTIONS] [--json]` and
`unio track work apply ACTION [OPTIONS] --confirm SHA256 --receipt PATH`.
None of them accepts a `--repo` argument, because the configured
repository is the only destination.

| Action | Level | Required options |
| --- | --- | --- |
| `status` | lightweight | `--issue N --text TEXT` |
| `issue` | standard | `--key SLUG --title TITLE` |
| `draft` | standard | `--issue N --head BRANCH --base BRANCH --title TITLE` |
| `label` | standard | `--issue N --label NAME` |
| `milestone` | standard | `--issue N --milestone N` |
| `blocker` | full | `--issue N --text TEXT` |
| `review` | full | `--issue N --text TEXT` |
| `handoff` | full | `--issue N --text TEXT` |
| `decision` | full | `--issue N --text TEXT` |
| `board` | full | `--issue N --project N` |

`board` adds the issue to one GitHub Projects v2 project. The preview
must be able to read the repository, the issue and the project, so the
account needs Projects read access, and the apply needs write access to
add items: for an organization project that is member write access as
configured by the project admins, and for a user project the owner
account. The account must hold the `project` scope, refreshed manually
with `gh auth refresh -h github.com -s project`. A missing scope or an
unreadable project is refused before any remote attempt with a pointer
to that manual refresh.

Text and title values are short single-line operator summaries. `--key`
is a lowercase slug. `--head`, `--base`, `--label` and `--milestone`
name their targets exactly.

### Preview then confirmation

Preview one short public status update on existing issue 42 first.

```text
unio track work preview status --issue 42 --text "Release notes drafted" --json
```

The preview prints the repository, the type, the destination and the
public proposed fields together with a confirmation digest of 64 lowercase
hex characters such as
`0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef`.
It writes nothing. Confirmation is a separate command that repeats the
same options and adds that digest plus a new private receipt file under
HOME.

```text
unio track work apply status --issue 42 --text "Release notes drafted" \
  --confirm 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef \
  --receipt "$HOME/unio-status-42-receipt.jsonl"
```

A stale digest is refused before any remote attempt, so preview again
after any change.

### Privacy, recheck and limits

Text and titles become public on GitHub once an apply succeeds. Unio
refuses @ mentions, links, Unio marker text, GitHub close, fix and
resolve directives, and control characters in these values, but it
cannot judge what you type: never put sensitive data into a public
summary, and no check here is a guarantee about your own input. Account
ids, private paths and authentication output are never printed.

The receipt records applied, unchanged or unknown. A lone pending line
or an unknown result means the remote outcome is not known. Check the
issue on GitHub by hand, then preview again before any new apply.
Writes are never replayed automatically. Unio never closes issues and
never grants permission. GitLab is not supported yet.

## Release marker preview

`unio track preview` shows what a lightweight Unio status update for an
existing GitHub issue would say. There are two options. The default preview
is read-only and prints a suggested issue-body edit that you apply by hand.
The optional `--comment` flow is opt-in and manages one generated status
comment on the issue instead. The sections below describe the default manual
preview first and the `--comment` flow last. Neither option ever edits the
issue description automatically. An unconfigured project can still run this
one-shot preview and apply. Once a tracking level is configured, off blocks
them and a non-off level restricts them to the configured repository.

### Command

```text
unio track preview --repo OWNER/REPO --release TAG --issue NUMBER
                    [--gate-revision FULL_SHA --passed N --total N] [--json]
```

### What it does

The command resolves three read-only facts with the GitHub CLI (`gh`):

- the published release for the exact tag (drafts and unpublished releases
  are refused);
- the exact tag commit via the fully qualified `refs/tags/<tag>` endpoint,
  requesting the raw-sha media type (`Accept: application/vnd.github.sha`),
  so the response is just the full commit id and a same-named branch cannot
  shadow the tag;
- the current issue (closed issues and pull requests are refused).

Every call is `gh api --hostname github.com --method GET <endpoint>` through
an argument array, with stdin closed and interactive prompts disabled
(`GH_PROMPT_DISABLED`), stderr discarded, and a time limit
(`UNIO_TRACK_TIMEOUT`, whole seconds 1-600, default 30) that holds even
when no bytes arrive. stdout is read streaming under a hard byte bound
(1 MiB), so an oversized response is refused without ever being buffered
whole; the one gh child process is terminated and reaped on any refusal.
Unavailable, timed out, unbounded or malformed responses are refused —
including deeply nested JSON, which is refused without a traceback; gh
error output is never printed. No writes happen anywhere: no posts, no
edits, no merge, no publish, no config change, no local state change.

### Gate check counts

`--gate-revision`, `--passed` and `--total` must be supplied together or not
at all. They are independent operator-supplied numbers and are never
treated as native proof: no gate is re-run or verified. Without them the
gate status is reported as `unknown`, never guessed; with them the status is
exactly `partial` or `all-passed` as reported, and `--gate-revision` must
equal the exact tag commit resolved from the published release or the
preview refuses (mismatched revision). A passing gate alone never implies
completion: the preview never closes an issue and never suggests closing or
completion.

### The Unio status marker

Unio owns exactly one marker line in the issue body:

```text
<!-- unio:tracking v1 release=TAG revision=FULL_SHA checks=N/M|unknown -->
```

- no marker present: the operator is told to append the proposed marker
  line on its own line in the issue description, preserving all existing
  text;
- a current marker (same release, revision and counts): no-op; no edit and
  no call to action;
- a stale marker: the operator is told to replace only the single owned
  marker line in the issue description.

Contributors' text is respected: only the owned marker is parsed and
compared, it is never altered or removed by this command, and no remote body
text is echoed. A line carrying the marker signature that does not parse
exactly, or more than one marker, is refused as ambiguous.

Two distinct things are suggested, and they are kept apart. The required
action is the one-line marker edit in the issue description: the exact
copyable marker line is printed separately, and only the owned marker line
is ever touched. The suggested human-readable comment is optional and
informational. The marker comparison reads the issue description only,
and posting a comment alone never updates the description: a comment can
never make the next preview current. Neither the previous marker line nor
any other body content is copied into the human output.

### Output

Plain text (default): a bounded summary, the action named as an edit to the
issue description, the exact copyable marker line printed separately,
the optional suggested comment (at most a few lines, built only from
validated inputs), the checked facts, and what stays pending. Stable JSON
(`--json`) keeps the established schema, fields and action values and adds
an additive `marker.destination` field naming the issue description as the
edit destination; no remote body text is output. Raw remote bodies,
account ids, paths, URLs, authentication data and gh error output are never
printed. Applying any suggested edit or comment is a human action in the
default preview. The preview never prompts and never posts.

### Limits

These limits apply to the default manual preview only. The opt-in
`--comment` flow has separate rules in its own section.

- read-only observation only: no update is ever applied by the command;
- one release tag and one issue per preview; no batch mode;
- counts are operator-supplied; nothing verifies them;
- freshness of the release, commit and issue is not re-verified beyond the
  single read-only pass.

### Opt-in comment mode

The optional `--comment` flag is opt-in and is
off by default. It manages one status comment on the issue itself. It stays
separate from the manual issue-body marker above and never edits the issue
description. It uses the signed-in GitHub CLI user as its identity.

Start with a preview. It reads the same release, tag and issue facts plus
your GitHub identity and the existing comments, then prints the destination,
the action, the exact generated comment and the confirmation digest
`plan_sha256`, 64 lowercase hex characters. One page of fewer than 100
comments is supported. A preview makes no remote write.

```text
unio track preview --comment --repo OWNER/REPO --release v1.2.0 --issue 42 \
  --gate-revision FULL_SHA --passed 7 --total 7 --json
```

Omit all three gate flags if the counts are unknown.

To apply, repeat the same options and add `--confirm` with the full 64
lowercase hex digest the preview printed plus `--receipt` naming a new
private local JSONL file outside the repository, for example
"$HOME/unio-comment-42-receipt.jsonl".

```text
unio track apply --comment --repo OWNER/REPO --release v1.2.0 --issue 42 \
  --gate-revision FULL_SHA --passed 7 --total 7 \
  --confirm PLAN_SHA256_FROM_PREVIEW_64_LOWERCASE_HEX \
  --receipt "$HOME/unio-comment-42-receipt.jsonl"
```

Apply re-fetches only the exact facts the plan used and refuses if any of
them changed since the preview. Preview again after such a refusal. The
inputs changed, so the old digest no longer applies.

With a matching digest, fresh facts and a new receipt file, apply can add
one comment, replace an older generated status comment the same signed-in
user left on the same issue, or report unchanged when the comment
is already current, in which case the remote comment stays as it is. It
never edits the issue description and never touches
unrelated comments. Apply refuses ambiguous or noncanonical marked text, a
marked comment written by a different user, more than one marked comment at
once and an incomplete first page of comments.

An explicit apply still writes the new private receipt, even when the
comment is already current.

The receipt records what actually happened. A pending line is written before
the remote attempt. If recording succeeds, apply adds a terminal line
reporting applied, unchanged or unknown. A lone pending line or an unknown
result means the remote outcome is not known. Check the issue on GitHub by
hand and preview again before deciding what to do next. A write is never
replayed automatically. There is no atomic write guarantee across machines.

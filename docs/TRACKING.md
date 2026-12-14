# Tracking preview (issue #30, first slice)

`unio track preview` is the first useful, read-only slice of issue #30. One
command shows what a lightweight Unio status update for an existing GitHub
issue would say. It observes and never acts. This opening and the Limits
section describe the default manual preview only. The optional `--comment`
flow is opt-in and has its own section below. This is not a full delivery of
issue #30 — applying updates, gate integration and automation are out of
scope for this slice.

## Command

```text
unio track preview --repo OWNER/REPO --release TAG --issue NUMBER
                    [--gate-revision FULL_SHA --passed N --total N] [--json]
```

## What it does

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

## Gate check counts

`--gate-revision`, `--passed` and `--total` must be supplied together or not
at all. They are independent operator-supplied numbers and are never
treated as native proof: no gate is re-run or verified. Without them the
gate status is reported as `unknown`, never guessed; with them the status is
exactly `partial` or `all-passed` as reported, and `--gate-revision` must
equal the exact tag commit resolved from the published release or the
preview refuses (mismatched revision). A passing gate alone never implies
completion: the preview never closes an issue and never suggests closing or
completion.

## The Unio status marker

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

## Output

Plain text (default): a bounded summary, the action named as an edit to
the issue description, the exact copyable marker line printed separately,
the optional suggested comment (at most a few lines, built only from
validated inputs), the checked facts, and what stays pending. Stable JSON
(`--json`) keeps the established schema, fields and action values and adds
an additive `marker.destination` field naming the issue description as the
edit destination; no remote body text is output. Raw remote bodies,
account ids, paths, URLs, authentication data and gh error output are never
printed. Applying any suggested edit or comment is always a human action;
the preview never prompts and never posts.

## Limits

These limits apply to the default manual preview only. The opt-in
`--comment` flow has separate rules in its own section.

- read-only observation only: no update is ever applied by the command;
- one release tag and one issue per preview; no batch mode;
- counts are operator-supplied; nothing verifies them;
- freshness of the release, commit and issue is not re-verified beyond the
  single read-only pass;
- issue #30 is not fully delivered by this slice.

## Comment mode (candidate)

The candidate adds an optional `--comment` flag. The flag is opt-in and is
off by default. It manages one status comment on the issue itself. It stays
separate from the manual issue-body marker above and never edits the issue
description. It uses the signed-in GitHub CLI user as its identity.

Start with a preview. It reads the same release, tag and issue facts plus
your GitHub identity and the existing comments, then prints the destination,
the action, the exact generated comment and a confirmation digest. One page
of fewer than 100 comments is supported. A preview makes no remote write.

```text
unio track preview --comment --repo OWNER/REPO --release v1.2.0 --issue 42 \
  --gate-revision FULL_SHA --passed 7 --total 7 --json
```

Omit all three gate flags if the counts are unknown.

To apply, repeat the same options and add `--confirm` with the full 64
lowercase hex digest the preview printed plus `--receipt` naming a new
private local JSONL file of your choosing.

```text
unio track apply --comment --repo OWNER/REPO --release v1.2.0 --issue 42 \
  --gate-revision FULL_SHA --passed 7 --total 7 \
  --confirm PLAN_SHA256_FROM_PREVIEW_64_LOWERCASE_HEX \
  --receipt unio-comment-42-receipt.jsonl
```

Apply re-fetches the facts first and refuses if anything changed since the
preview. Preview again after such a refusal. The inputs changed, so the old
digest no longer applies.

It refuses to modify a marked comment. It refuses if a different user wrote
it. It refuses if the generated text was edited. It refuses if multiple
marked comments exist.

When the comment is already current no remote write is needed. An explicit
apply still writes the new private receipt. Evidence in that receipt is
pending or terminal. Pending evidence means the remote outcome is not yet
known. Terminal evidence means the outcome is final. An uncertain remote
outcome is reported as Unknown. Its evidence stays pending. It is never
replayed. Check GitHub before any fresh attempt. There is no atomic write
across machines.

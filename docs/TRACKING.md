# Tracking preview (issue #30, first slice)

`unio track preview` is the first useful, read-only slice of issue #30: one
command shows what a lightweight Unio status update for an existing GitHub
issue would say. It observes; it never acts. This is not a full delivery of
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

- no marker present: the preview proposes adding one;
- a current marker (same release, revision and counts): no-op, no update
  needed;
- a stale marker: the preview proposes replacing only that owned line.

Contributors' text is respected: only the owned marker is parsed and
compared, it is never altered or removed by this command, and no remote body
text is echoed. A line carrying the marker signature that does not parse
exactly, or more than one marker, is refused as ambiguous.

The marker comparison reads the issue body only. The suggested update is a
comment, and posting a comment does not update the issue body: the owned
marker line lives in the body, so comparing against comments would never
see it, and a posted comment never refreshes it.

## Output

Plain text (default) or stable JSON (`--json`): a bounded summary, the
short suggested comment (at most a few lines, built only from validated
inputs), the checked facts, and what stays pending. Raw remote bodies,
account ids, paths, URLs, authentication data and gh error output are never
printed. Applying the suggested comment is always a human action; the
preview never prompts and never posts.

## Limits

- read-only observation only: no update is ever applied by the command;
- one release tag and one issue per preview; no batch mode;
- counts are operator-supplied; nothing verifies them;
- freshness of the release, commit and issue is not re-verified beyond the
  single read-only pass;
- issue #30 is not fully delivered by this slice.

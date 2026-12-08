# External evidence import

Operator path for work that was finished by a separate AI session outside
Unio and is now sitting, committed, in a registered worker branch. The
operator attaches a bounded report to the exact current task and commit,
runs the normal native verification, and then inspects whether the imported
evidence is still current and whether the native validation passed. No
provider is started and no synthetic Source run is created: the Source
process stays `not_run`, and the report is archived context, never
executable instructions.

## Commands

```text
unio evidence import <worker> <task> --revision FULL_SHA --report FILE
unio evidence status <worker> <task> [--json]
```

## Operator flow

1. The external session commits all of its work in `wt/<worker>` on the
   worker's own `agent/<worker>` branch. Nothing may be staged, unstaged or
   untracked.
2. Import the session's report, bound to the exact current full HEAD:

   ```text
   unio evidence import WORKER TASK --revision $(git -C wt/WORKER rev-parse HEAD) --report report.md
   ```

3. Run the normal machine gate — scope, introduced history, Validate
   commands and commit sanity are unchanged:

   ```text
   unio verify WORKER TASK
   ```

4. Inspect the import and the independently observed validation:

   ```text
   unio evidence status WORKER TASK [--json]
   ```

5. Optionally have a different vendor review the work. A review on an
   imported path includes the archived report as bounded context, bound to
   the exact snapshot and report hash.

## Import requirements

All of these are checked and every failure refuses the import (exit 2):

- One explicit registered idle worker: the worktree exists, the worker
  lock is free for the whole import, and HEAD sits on `agent/<worker>`.
- The exact current full HEAD commit sha, passed as `--revision`. Short
  shas, other commits and moved heads are refused. The canonical candidate
  commit recorded is bound to this exact sha before anything is published:
  a head that moves between the requested revision and the canonical
  snapshot refuses the import without publishing anything.
- A clean committed checkout: no staged, unstaged or untracked paths.
  Committed changes against the base branch are the imported work itself.
- The frozen task bytes: the exact `coord/tasks/<task>.md` hash at import
  time is recorded with the canonical revision (candidate, base, task
  and worktree hashes).
- A bounded regular UTF-8 report: a nonempty regular file of at most
  65536 bytes. Symlinked paths, FIFOs and devices, non-UTF-8 bytes and
  files that change while being read are refused.

The record and the original report bytes are published together as one
private bundle at `coord/external-evidence/<worker>/<task>.evidence/` — an
owner-only 0700 directory holding `record.json` and `report`, each
owner-only 0600. Publication is one atomic unit: the complete bundle is
staged in a private staging directory and renamed into place, so an
interrupted import can never strand a published report without its record
or vice versa. A retry after an interrupted publication removes stale
private staging directories and completes a partial bundle only when the
retry exactly matches whatever was left behind; a partial bundle that does
not match the retry is refused, and a prior distinct current artifact is
never overwritten. The archive is immutable: an exactly matching repeat
import is accepted (repeat-safe), any different import for the same worker
and task is refused. To replace evidence, remove the bundle deliberately
and import again. The report body is never printed and never executed,
and native receipts, reports and Source attempt records are left
untouched.

## Status states

`unio evidence status` reports provenance (`operator_supplied`), the
import state and the independently observed native validation, with
report data, hashes and current observations kept separate. It runs no
Validate commands and makes no provider calls.

| State | Meaning | Exit |
|---|---|---|
| `current` | The import still binds to the exact current task, HEAD, base, worktree and archived bytes | 0 |
| `stale` | The task, HEAD, base, worktree or checkout changed after the import | 1 |
| `missing` | No evidence was ever imported for this worker and task | 1 |
| `invalid` | The record or archived report is malformed, incomplete or does not match the recorded digest | 2 |
| `unsupported` | The checkout state cannot be classified (fail closed) | 2 |

Stale reasons are reported explicitly: `task_modified`, `head_changed`,
`base_changed`, `worktree_changed`, `checkout_dirty`.

The validation section is read from the native result document and
rechecked against the current revision — it is an independent
observation, not a copy of the import record. It shows `not_run` until
`unio verify` runs, then the native verdict.

## What a current import never means

A current import is operator-supplied context. It never means passed
tests, review approval, Source supervision or human acceptance. Only
`unio verify` establishes the machine validation, only a native review
records a review decision, and human acceptance stays its own explicit
step.

## Review binding

When an import exists, the native review gate and review material include
the archived report as a labeled context section. The binding fails
closed: a stale, changed, tampered or incomplete import refuses the
review instead of silently reviewing without it. Resolve the state
(re-import at the current revision, or remove the evidence deliberately)
before reviewing.

## Deferred follow-up

This slice keeps the import and its status standalone and bounded. A
deeper integration of imported evidence into result projections
(`unio result`) and broader review-context handling is preserved as a
follow-up; the status output already identifies the standalone import
and its independently observed validation.

# Source ledger recovery plan

Run this from the Unio workspace or one of its worktrees.

```sh
unio ledger recovery-plan --json
unio ledger recovery-plan --backup "/path/to/trusted ledger.jsonl" --json
```

The plan checks the workspace's `coord/reports/ledger.jsonl`. It reports
physical row numbers, error classes and the original SHA-256 without exposing
row contents. Exit 2 with `damaged` means the operator should keep the ledger
intact and investigate. A damaged history can prevent verification and review
when Unio needs to determine whether a task previously ran.

A supplied backup is compared byte for byte with every intact original row
at its original position. It needs the same number of rows and a complete
JSON object on each line. A complete final object missing its newline can
gain that newline. A matching backup's SHA-256 is included in the plan.

`clean`, `absent` and `backup_matches_intact_history` exit 0.
`damaged`, `unavailable` and `backup_rejected` exit 2.
The command makes no writes and works under STOP. A matching plan records
which two inputs were compared. The operator still needs independent evidence
that the backup is authentic. Keep both originals and their hashes.

## Staging a verified recovery package

When the plan reports `backup_matches_intact_history` and the operator has
independently confirmed both digests from that plan:

```sh
unio ledger recovery-stage --backup "/path/to/trusted ledger.jsonl" \
  --expect-ledger-sha256 <original sha256> \
  --expect-backup-sha256 <backup sha256> --json
```

The command re-runs the same comparison, then preserves the exact observed
Source ledger and the trusted backup byte for byte in one new private
package under `coord/ledger-recoveries/` (directory mode 0700, files 0600)
together with a `receipt.json` audit manifest binding both SHA-256 digests,
byte counts, row counts and the staging time. The JSON result returns the
package identity (`package_id`, `package_path`); stdout and stderr never
contain ledger rows.

Refusals print a JSON reason and exit 2: a plan that is not currently
`backup_matches_intact_history` (clean, absent, damaged without a matching
backup, or a rejected comparison), expected digests that are not exact
lowercase hex or do not match the current plan, unsafe file types or
symlinks, inputs that change or get replaced during staging, or an
incomplete package write. A refusal never touches existing packages,
the live ledger or the provided backup. Copies are streamed in bounded
memory and a package is published only after both archived copies are
re-read and match the confirmed digests, so no partial package appears.

Works under STOP. The live ledger stays read-only: a staged package is
evidence, not a repair. Applying a recovery to the live ledger remains a
separate coordinated writer and audit task, including the Git hook that
can append records.

The current Source guard continues to refuse untrusted history. Applying a
recovery to the live ledger requires a separate coordinated writer and audit
protocol, including the Git hook that can append records.

## Applying a staged recovery package

`ledger recovery-apply` is that coordinated writer. It replaces this
project's own `coord/reports/ledger.jsonl` — never any other data —
with the byte-exact archived backup from one package that
`recovery-stage` produced and confirmed:

```sh
unio ledger recovery-apply --package ID \
  --expect-ledger-sha256 <original sha256> \
  --expect-backup-sha256 <backup sha256> --json
```

Both digests are mandatory. `ID` is the exact staged `package_id` (32
lowercase hex characters). The command requires the project STOP file
(`coord/STOP`) to be set: applying is maintenance on a quiesced
project, so no worker can append while the journal is being replaced.
The STOP must be one regular file — a directory, symlink or any other
non-regular STOP refuses with `unsafe_stop`, matching the launchers.
Its identity is captured before the lease wait and rechecked after the
lease is acquired, directly before the replacement and directly before
any reconciliation: a STOP that changes or disappears during that
window refuses with `stop_changed`, cleans the temporary replacement
and preserves the ledger, and the result reports whether a durable
intent record exists (`intent_recorded`). It then
takes the same managed writer lease as every managed append
(`coord/.locks/ledger-writer.lock`, `UNIO_LEDGER_LOCK_WAIT`, all
ownership, file-type and identity checks; the apply path embeds the
exact `tools/ledger-writer.py` source the engine and the stock hook
embed, via `tools/embed-ledger-recovery.py`) and holds it across
revalidation, the atomic replacement and the durable audit.

Under the lease it revalidates everything: the package's paths, file
types, private modes and single links, the original stage receipt
(schema, action, package identity, both digests, counts), the archived
copies' digests and byte counts, and a freshly recomputed
`recovery-plan` against the live ledger and the archived backup. The
bounded receipt and audit reads use the same nonblocking open and
stable-identity checks as the archived-copy reads and also refuse a
non-regular, symlinked, hardlinked or non-private (not 0600 with
exactly one link) input. A
missing, stale, swapped, malformed, symlinked or hardlinked input
refuses with a JSON reason and exit 2 without a write — malformed
deeply nested receipt or audit JSON refuses
(`receipt_unreadable`, `audit_unreadable`) instead of crashing the
parser — and a journal that
changed since staging — including rows appended afterwards — can no
longer confirm the plan and is never overwritten.

The replacement itself is one fsynced temporary file in
`coord/reports/` renamed atomically over the journal, after an identity
and freshness recheck. A private durable intent record
(`apply.json` in the package, mode 0600) is written and fsynced first;
the success record replaces it only after the replacement is durable —
the `coord/reports/` directory sync must succeed first. The staged
`receipt.json` and the archived copies are never modified.

Interruptions are reported truthfully, never guessed. Repeating a
fully audited apply reports `already_applied` and writes nothing. An
outstanding intent with the journal still hashing to the original
digest re-applies freshly; an intent with the journal already hashing
to the backup digest reconciles the audit (`reconciled: true`)
instead of rewriting, and only after re-checking the STOP identity and
re-syncing the `coord/reports/` directory; any other combination refuses
with `unknown_after_interruption` for investigation. `applied` and
`already_applied` exit 0; every refusal and every
`applied_unverified` result exits 2.

Unverified handling: a reports-directory sync that keeps failing, or a
success record that cannot be written, returns `applied_unverified`
(reason `replacement_fsync_failed` or `audit_write_failed`). The
replacement content is in the journal, but the apply is not verified
and the intent record is kept — the command refuses to claim verified
success on a persistent fsync error. A repeat with the same package
and digests reconciles only after the directory sync succeeds and the
success record is written, so an unverified apply is never re-reported
as `already_applied`; on the reconcile path a persistent audit error is
also unverified, never a refusal that would claim nothing changed.
`already_applied` itself is only reported after the package directory
sync confirms the recorded success is durable: a package-directory
sync that keeps failing keeps the repeat `applied_unverified` (reason
`audit_dir_sync_failed`) without writing any bytes, and once the error
clears a repeat reports `already_applied` with nothing overwritten. The
STOP identity checks are not atomic with a manual resume: an operator
who removes STOP between the last recheck and the replacement voids
the quiesce. The apply therefore requires an operator maintenance
window — STOP stays in place and the project stays quiesced for the
whole command, including any repeat that reconciles an interrupted
apply.

Limitations: the operator trust model is unchanged — the digests come
from a plan the operator independently confirmed, and backups cannot
invent Unio verification; the post-apply history is only as good as
the backup the operator confirmed. Unmanaged writers that append
without the lease are still outside the guarantee, and the recovery
plan compares at most 64 MiB per input.

## Writer lease for managed appends

Every managed append to `coord/reports/ledger.jsonl` — the engine's
`ledger_add` (run, run_start, verify, review and race events) and the
stock post-merge hook installed by `unio init` — serializes through one
private lease: `coord/.locks/ledger-writer.lock`, held with `flock`
for the duration of a single append. The lease is a separate regular
file, owned by the current user, created and opened with `O_NOFOLLOW`
at mode 0600 and validated like the runtime lead-session lease: regular
file, exactly one link, owned by the running user, mode 0600 — a legacy
group/world-readable lock left by an earlier build is tightened only
after the exclusive lease is acquired, never trusted as-is, and a
repair that cannot establish privacy refuses the append — and the open
descriptor's identity is re-checked against the path while the lease is
held, so an accidental rebinding to a different file is refused. A held
legacy-mode lease is refused like any held lease: the repair happens
under the lease or not at all. The lease directory `coord/.locks` is
created 0700.
The lock's identity does not depend on the journal's inode: a later
recovery that replaces `ledger.jsonl` keeps the same lock, so writer
exclusion survives journal replacement.

Both writers embed the exact same shared module
(`tools/ledger-writer.py`; `tools/embed-ledger-writer.py` injects its
bytes byte-identically into `unio-install.sh`), so the engine and the
stock hook cannot diverge on the lock path or the lease rules. The
module encodes stock merge events with a real JSON serializer
(`json.dumps`), keeping the event schema (`event`, `ts`, `worker`,
`subject`): valid subjects — Windows paths, quotes, tabs, backslashes —
round-trip exactly as one complete JSON object per event, and event
material is never evaluated by a shell; it travels as argv into the
module.

The wait for the lease is bounded and configurable
(`UNIO_LEDGER_LOCK_WAIT` seconds, default 10): whole seconds from 0
(non-blocking) through 600; empty, fractional, negative or excessively
long values are refused immediately, before any file is touched. A
managed writer refuses an append without holding the lease — it never
writes partial or interleaved rows. Unsafe lock paths are refused
outright: a lock file that is a symlink or not a regular file, a
hard-linked lock, a lock owned by another user, a symlinked
`coord/.locks`, an invalid wait value, or an unusable/relative ledger
root. When an append does not happen, the refusal says so explicitly
(`NOT logged`, the lock path and the journal) and is actionable. For
the engine this surfaces as a nonzero exit that never replaces the
Source's real result: a refused pre-launch `run_start` append aborts
the run before any provider call, and a refused post-run append keeps
the genuine run exit — a failed Source still returns its real exit
(not the ledger's refusal status, and never errexit's 1), the actual
ledger refusal is preserved on stderr and in the task report, and a
successful Source with a refused append returns the distinct
failed-bookkeeping status while the report keeps the real exit 0. The
stock post-merge hook instead prints `merge completed but NOT logged`
on stderr and still exits 0 — a journal refusal must never undo a
completed Git merge or pretend the merge was logged.

Outside the locking guarantee, by design: binaries installed before this
lease existed (old `unio` engines and old stock hooks still appending
directly), unmanaged processes that append to the journal themselves, and
custom or third-party post-merge hooks (which `unio init` leaves
untouched, with a note that their merges are not ledger-logged). Unio
never modifies hooks it does not own.

`ledger recovery-apply` is that audited writer: it takes this same
writer lease (with refusals under damaged history, STOP or unsafe
paths, mirroring `recovery-stage`), replaces the journal byte-exactly
from a staged, digest-confirmed package while
holding the lease, and an audited record of the replacement (`apply.json`
in the package) that the recovery plan can re-verify afterwards.

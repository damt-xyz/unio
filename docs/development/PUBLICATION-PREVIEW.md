# Publication preview (offline, read-only)

`unio publish preview` answers one operator question without publishing
anything: **which exact files would make it out of this workspace**, from an
exact base commit to an exact candidate commit, against the pinned
owner-approved destination from the project's existing remote policy.

It is a compact, stable CLI slice for reviewing a publication *before* the
real publish/review checks run. It is an observation only.

```
unio publish preview --remote REMOTE --base OID --candidate OID \
    --path PATH [--path PATH ...] [--json]
```

- `--remote REMOTE` — a configured git remote alias. It must resolve to
  **exactly one** push destination, and that destination must match exactly
  one pinned owner-approved policy entry of role `release` or `same-remote`
  (see `docs/REMOTE-POLICY.md`). A `development` role, an unpinned
  destination, an unknown remote, or any second configured push URL — even
  one carrying the same policy pin — are refused; this is a
  single-destination preview.
- `--base OID` — one exact full lowercase hex commit id (40 or 64 chars).
  For a release destination it must equal the locally cached remote-tracking
  branch `refs/remotes/<REMOTE>/<release-branch>`. The report states that this
  is a **cached fact**: the preview never fetches and cannot tell how fresh
  the cache is. A missing, changed or ambiguous base is refused.
- `--candidate OID` — one exact full hex commit id. It must resolve to a
  commit and the base must be an ancestor of it.
- `--path PATH` — literal safe relative file paths, repeated. No glob
  expansion, no absolute paths, no `..`, no `.git`, no duplicates, and no
  secret-looking paths (the native `unio init` secret pattern). Selected
  changes are reported with path, status (M/A/D/T), file modes and object
  ids; **omitted** (unselected) changed paths are never named, only counted.
- `--json` — schema-1 JSON report; the default is a human-readable summary.

## What it reports

- the full requested base and candidate revisions, the pinned destination
  role (redacted as `[destination]` with a policy-hash prefix — never a URL
  or credential field), and the configured release branch;
- every changed selected path with change/mode/object metadata, computed from
  the two commit trees via `git diff-tree --raw`;
- an explicit empty-delta statement when no selected path changed;
- a deterministic digest: sha256 over canonical JSON (sorted keys, compact
  separators, escaped non-ASCII, UTF-8) of `{schema_version, base, changes}`.
  It is independent of argument order and changes when the selected delta or
  the base changes;
- a `checked` list (what was actually verified) and a `pending` list (the
  real publish/review checks that remain).

## Refusals (fail closed)

Missing, changed or ambiguous base; missing cached remote-tracking fact;
wrong, unpinned or development destination; any remote resolving to other
than exactly one push destination (equally pinned extra URLs included);
non-commit, blob or tree revisions; abbreviated or non-hex revisions;
non-ancestor candidates; unsafe, secret-looking, duplicated or glob selected
paths; selected additions whose overlay would implicitly delete an omitted
(unselected) changed path at a parent or child location — every prerequisite
change must be explicitly selected (the refusal never names the omitted
paths); unsupported file modes (only regular files `100644`/`100755` are
publishable) and unsupported delta states; any implicit git object fetch
(partial-clone promisor lazy fetches are refused, not performed); git read
timeouts; disabled or missing policy; source changes or destination drift
detected during the preview; oversized inputs (path count, path size, delta
size). Every refusal prints a reason; git error text that could name a
repository location is replaced by a generic refusal.

## Guarantees

The preview reuses the canonical remote guard (`tools/remote-guard.py`,
embedded byte-identical in the installer) for policy loading, destination
pinning and URL redaction — it embeds no second policy engine. Every git read
runs in a local-only environment (`GIT_NO_LAZY_FETCH=1`,
`GIT_OPTIONAL_LOCKS=0` and an empty `GIT_ALLOW_PROTOCOL` so older Git also
fails closed) with a bounded subprocess timeout: git never implicitly fetches
missing objects, so a partial clone cannot gain new packs from a preview, and
a refused or failed read produces a refusal that never exposes a repository
location. It performs no push, fetch, `ls-remote`, ref or index write,
checkout, working-tree read, temporary Git object creation, blob read,
textconv or filter, provider call or network access. Object ids are taken
from the tree records; blob contents are never read. The test suite proves
offline behavior with a fetch/push/ls-remote-refusing git wrapper and an
in-process command recorder, proves ref, HEAD, working-tree and object-count
stability, and asserts with a synthetic local `file://` tree:0 partial-clone
fixture that a missing tree is refused while the repository's object files
stay byte-identical.

A preview is **not permission and not a successful validation**; it does not
change push or release behavior. The real pre-push guard, destination
reachability, release review and validation gates still run at publish time.

## Tests

`python3 -B tests/unio-publication-preview.py` — private synthetic bare
remotes, injected local remote-tracking facts and ordinary offline mock
files only. Covers exact destination, wrong destination or base, the
exactly-one-push-destination rule (including two equally pinned URLs),
changed delta, empty delta, omitted private paths, overlay dependency
refusals in both parent/child directions with explicit-selection success,
secret and unsupported-mode selection, deterministic digest, drift refusal,
working tree/ref stability, and the local partial-clone lazy-fetch refusal
with unchanged object files. `python3 -B tools/embed-publication-preview.py
--check` keeps the installer's embedded copy byte-identical.

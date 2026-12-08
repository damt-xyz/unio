# Bounded review context

Development contract for the surrounding committed source bound into
explicitly requested review context packets
(changelog.d/m3-bounded-review-context.md, issue #18). Frozen base:
`13f991ead40c64c04473112157eecad42e80a2a9` (dev). The section generator is
`tools/review-context.py`, embedded byte-identically into the installer by
`tools/embed-review-context.py` (`QUALITY BOUNDED REVIEW CONTEXT` block); the
packet machinery that requests it lives in `tools/report-reviews.py`
(`REPORT REVIEWS` block).

## Goal

A reviewer must understand a changed hunk by seeing a bounded, reproducible
amount of the surrounding committed source — the code the hunks sit in, not
just the changed lines. That context is delivered only as opt-in manual
evidence: a review packet whose material is material protocol 3. The section
never enters the ordinary review material of any other path, so every
existing receipt, review set and approval contract keeps its exact frozen
bytes.

## The supported command and input rules

`unio review-packet <worker> <task> [--include-context] [--path PATH]...`

- `--include-context` may be requested once. It cannot be combined with
  `--path`: a context packet binds exactly the whole task material, never a
  subset, so its coverage is always `task_material` with no declared paths.
- It refuses report-only tasks: their material has no committed diff for
  the surrounding source to bound.
- Like every packet, it requires a current verify PASS at the live revision
  and clean committed text material, and it makes no provider call.
- The context request travels to the engine as its own op code
  (`review-packet-context`), so a flag-looking `--path` value is never
  reinterpreted as the control flag or silently dropped: it reaches the
  explicit-path validation and refuses.

## What the section contains

Material protocol 3 is exactly the unchanged legacy protocol-2 payload plus
one deterministic, compact section, placed after the committed diff and
delivery material and before the structured-findings instructions, inside
the same whole-payload bound:

```text
BOUNDED REVIEW CONTEXT schema 1 radius 15
CONTEXT path <path> blob <git object id> lines <start>-<end> of <total>
<verbatim committed source lines>
END CONTEXT
DELETED path <path>
END BOUNDED REVIEW CONTEXT
```

- Inputs are exactly the frozen candidate's committed changed paths
  (`changed()['committed']`, the same set the diff covers) — never unrelated
  local files, ignored files, history sweeps or private configuration.
- Every file input comes from the frozen candidate commit's git blob objects,
  addressed through the snapshot's already observed candidate Git SHA rather
  than repeated HEAD reads, with exact path, blob and line-range identity;
  worktree files are never read.
- Each hunk's surrounding lines are the `CONTEXT_RADIUS` (15) lines before and
  after it, clamped to the file, with the hunk lines themselves excluded: the
  diff already carries them. Disjoint spans become separate blocks.
- Whole-file additions have nothing surrounding their hunk, so they add no
  block. Deleted paths get an explicit `DELETED` note, never silence.
- The section can be empty even in a protocol-3 packet when nothing
  surrounds the hunks (a whole-file addition): the packet material is then
  byte-identical to the default protocol-2 packet and the version
  distinction lives in the manifest alone.

## How the manifest binds and hashes the context

The packet manifest records `material_protocol` 3 with the SHA-256 and byte
length of exactly the captured material, plus the frozen worker, task and
revision. The manifest digest is what the printed `## Review packet`
declaration freezes into the separately assigned reviewer's task, and the
command's JSON result surfaces `material_protocol`, `material_sha256`,
`material_bytes` and `native_acceptance: refused: manual evidence only`
explicitly.

Publication is exact, not best-effort. Before the packet is published the
engine re-reads the live revision and regenerates the material — drift
refuses (`target revision changed before packet publication`,
`target material changed before packet publication`) — and the staged
material and manifest bytes are re-read and compared against what was
captured, so the published bytes are exactly the bytes the manifest
hashes. Published packets are immutable: a later candidate change never
rewrites an old packet, and a new packet binds the new candidate's blobs,
so each context packet stays exact manual evidence of exactly one frozen
candidate.

## Attach refusal: manual evidence only

A context packet is observational evidence for a human reader, never a
native review. `unio reviews-bind` refuses a protocol-3 packet explicitly:

```text
context packets (material protocol 3) are manual evidence only: they
cannot confer native acceptance, so report-review attach refuses; read the
packet material directly instead
```

The refusal is specific to protocol 3: an unchanged default (protocol-2)
packet still attaches through the existing external report binding, and
attaching or viewing report reviews keeps having zero effect on native
receipts, findings, result readiness, owner acceptance or approval state.

## Bounds and explicit refusal

Nothing is ever silently clipped. Unsupported, oversized or unstable input
refuses the whole context packet with an exact message, no provider call and
nothing published:

| Refusal | Message |
| --- | --- |
| More than `CONTEXT_PATHS_MAX` (64) committed changed paths | `at most 64 committed changed paths are supported; this candidate changes N` |
| Changed blob above `CONTEXT_BLOB_LIMIT` (8 MiB) | `committed changed file exceeds the 8388608-byte blob bound: <path>; nothing was clipped` |
| Changed blobs together above `CONTEXT_INPUT_TOTAL` (16 MiB) | `committed changed files exceed the 16777216-byte total input bound: <path>; nothing was clipped` |
| Secret-looking path (native `unio init` pattern) | `secret-looking changed path refused: <path>` |
| Symlink, submodule or other non-regular committed entry | `only regular committed files are supported, <path> is committed as mode <mode>` |
| Non-UTF-8 or NUL-containing committed text | `committed changed file is not reviewable text: <path>` / `committed changed file is not UTF-8 text: <path>` |
| Anything the section plus diff pushes over the payload bound | existing `exceeds 300000 bytes; nothing was clipped or reviewed` |

Input work stays bounded per file and in aggregate: each changed blob is
read only after its committed size passes `CONTEXT_BLOB_LIMIT` (8 MiB), and
the candidate's changed blobs together must stay within `CONTEXT_INPUT_TOTAL`
(16 MiB). The per-file bound covers real large committed source files — the
3.2 MB standalone installer is the ordinary case, since regenerating its
embedded blocks changes it — while genuinely oversized input still refuses
explicitly. Both bounds are checked from the frozen candidate's observed blob
sizes before any large read, so refusal itself stays cheap.

The existing clean-scope enforcement (all work committed), text-only and
bounded-diff rules of `material_body` run first and unchanged.

## Unchanged: ordinary material, receipts and verdicts

Default review material is untouched. `unio review` (single), `unio
review-set` children (shared common material) and default `unio
review-packet` packets all keep the exact legacy protocol-1/2 bytes, so no
receipt hash, consumer shape or freshness rule changes:

- Receipts stay schema 2 / protocol 2 with their exact frozen hashes;
  creating context packets never stales an existing receipt.
- A later committed change still invalidates older receipts exactly like
  any other material change, through the unchanged native rule — never
  through any new context-driven field or format change.
- The per-review, review-set, findings and acceptance/currentness
  contracts are untouched, and native verdict semantics are unchanged.

## Tests

`tests/unio-review-context.py` (offline, installed engine, mock providers)
proves legacy protocol-2 byte parity through an independent recomputation
oracle with surviving receipt freshness across context packets, the exact
accepted protocol-3 section bytes, manifest hash and determinism (including
section placement between the diff and the structured-findings
instructions), the bounded window for a small edit in a real large
committed text file (the installer itself, with exact boundaries and
emitted lines asserted), radius clamping, `DELETED` notes and empty-section
cases, rebinding to the new candidate on revision drift with old packets
immutable, the end-to-end flag and mode refusals (a flag-looking `--path`
value included), the attach refusal as manual evidence with the unchanged
default packet still attaching, the explicit refusal set — per-file,
aggregate and payload bounds included — without clipping, and preserved
native verdict behavior.

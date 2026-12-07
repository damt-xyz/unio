# Bounded review context

Development contract for the surrounding committed source bound into review
material (changelog.d/m3-bounded-review-context.md, issue #18). Frozen base:
`13f991ead40c64c04473112157eecad42e80a2a9` (dev). The implementing module is
`tools/review-context.py`, embedded byte-identically into the installer by
`tools/embed-review-context.py` (`QUALITY BOUNDED REVIEW CONTEXT` block).

## Goal

A reviewer must understand a changed hunk by seeing a bounded, reproducible
amount of the surrounding committed source — the code the hunks sit in, not
just the changed lines. The section is part of the offline review material and
its hash path, so it is exactly the bytes every reviewer receives and every
receipt binds.

## What the section contains

For a non-report-only task with committed changes, material protocol 2 gains
one deterministic, compact section after the committed diff:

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
- The section is omitted entirely (material bytes unchanged) when it would
  contain no block and no note, and for report-only tasks.

## Bounds and explicit refusal

Nothing is ever silently clipped. Unsupported, oversized or unstable material
refuses the whole review material with an exact message and no receipt:

| Refusal | Message |
| --- | --- |
| More than `CONTEXT_PATHS_MAX` (64) committed changed paths | `at most 64 committed changed paths are supported` |
| Changed blob above `CONTEXT_BLOB_LIMIT` (8 MiB) | `committed changed file exceeds the 8388608-byte blob bound` |
| Changed blobs together above `CONTEXT_INPUT_TOTAL` (16 MiB) | `committed changed files exceed the 16777216-byte total input bound` |
| Secret-looking path (native `unio init` pattern) | `secret-looking changed path refused` |
| Symlink, submodule or other non-regular committed entry | `only regular committed files are supported` |
| Non-UTF-8 or NUL-containing committed text | `not reviewable text` / `not UTF-8 text` |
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

## Identity, freshness and receipts

The section bytes are inside the protocol-2 payload, so `material_sha256`
covers them: material identity, receipt currentness and staleness need no new
receipt fields and no format change. Receipts stay schema 2 / protocol 2; the
per-review, review-set, findings and acceptance/currentness contracts are
untouched. A later change to surrounding committed source changes the
material hash and makes older receipts stale, exactly like any other material
change. All context blocks of one section are generated from that one
observed candidate SHA, so named review, review-set children and the
currentness check hash exactly the same material for the same candidate.
In the local summary, each protocol's material is still computed
independently: a protocol-2 context refusal never invalidates a current
legacy (protocol-1) receipt.

## Which review paths receive the material

- Receive the context section (all through protocol-2 material):
  `unio review` (single), `unio review-set` children (shared common
  material) and offline review packets (`unio review-packet` task-material
  coverage).
- Stay outside the new scope: legacy protocol-1 material, report-only review
  material (no diff, no hunks), the `--findings` view (reads recorded
  evidence only), report-review attachments and their explicit path
  coverage files.

## Tests

`tests/unio-review-context.py` (offline, installed engine, mock providers)
proves the exact accepted section bytes and determinism, freshness/staleness
on surrounding-source change, radius clamping and empty-context cases, the
bounded window for a small edit in a real large committed text file (the
installer itself, with exact boundaries and emitted lines asserted), the
explicit refusal set — per-file, aggregate and payload bounds included —
without clipping, and preserved verdict behavior.

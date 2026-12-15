- New board slice of the bounded project-work workflow for `unio track work`
  (issue #30): `tools/track-board.py` provides the delegated
  `board_plan(repo, issue, project, timeout)` used by the work engine's
  `board` operation (`unio track work preview|apply board --issue N
  --project N`). One read-only GraphQL query through the pinned
  `gh api graphql` POST resolves the repository owner (Organization or
  User, with `projectV2(number:)` in the same request; the project's own
  owner login is read through the same Organization/User inline
  fragments, because GitHub's ProjectV2Owner type offers only `id`,
  `projectV2` and `projectsV2` and a direct `owner{login}` selection is
  rejected by the real schema), the open
  issue and its ProjectV2 membership page
  (`projectItems(includeArchived:true, first:100)`); GraphQL errors (a
  scope refusal is reported as a clear owner-facing instruction to
  refresh the token manually; no raw error text is ever echoed), a
  missing or unreadable project, an owner or number mismatch, an
  incomplete page (`hasNextPage`), malformed nodes, archived matches
  (never re-added) and ambiguous multiple live matches are all refused.
  The plan returns exactly `action` (add/none), the public `proposed`
  fields and a private JSON `binding` (repository, issue, project and
  membership identity plus the exact mutation bytes) for the engine's
  confirmation digest; the digest is computed locally and never sent.
- The single mutation (`addProjectV2ItemById`) runs only inside the
  returned `apply`, only after the engine's confirmed pending receipt
  line, once; because GitHub's mutation payload exposes only
  `clientMutationId` and `item`, the returned item's project and content
  ids are verified (the project and the content sit under the returned
  item, and a reply in any other shape is treated as unverifiable); any
  transport anomaly, error reply or mismatched identifier is an uncertain
  outcome that prints Unknown, demands a manual recheck and is never
  replayed. No board, item or comment is ever created, edited or deleted
  here and the issue's status is never touched.
- Installer wiring: `tools/embed-track-work.py` embeds the board module
  and the work engine as one separate TRACK WORK block (outside the
  tracking-preview block and onboarding), reusing the embedded
  `tracking_preview_source` and passing each helper as its own quoted
  argv entry under the Linux 128 KiB per-argument cap into one isolated
  python that executes tracking-preview, then the board module, then the
  engine in one namespace. The installed `unio track work ...` entry
  intercepts the exact `track work` words before the top-level dispatch
  without touching `cmd_track` or its main-case arm; the project root
  comes from `find_root`. Interactive help and bash completion are added;
  `--check` verifies byte identity and the generator is repeatable.
- Manual account permissions (never automated here): the operator's gh
  account must hold the `project` scope for GitHub Projects v2 - refresh
  it manually with `gh auth refresh -h github.com -s project` - and must
  be able to read the target project and add items to it (for an
  organization project: member write access as configured by the project
  admins; for a user project: the owner account). A missing scope or an
  unreadable project is refused before any write with a pointer to the
  manual refresh; no credentials, account login, private path or raw
  upstream error text is ever printed or stored.
- Read transport honesty (real gh behavior): gh exits nonzero whenever a
  GraphQL reply carries errors - an INSUFFICIENT_SCOPES reply included -
  so the pinned gh_api_input raises its uncertain outcome and the reply
  itself never reaches the board module. The static read refusal for
  that path now advises checking that the account can read the
  repository, the issue and the project as one possible reason: it
  assumes no particular cause, never echoes upstream text, requests no
  permission just to preview and never retries. The explicit
  INSUFFICIENT_SCOPES reply branch stays as defense in depth for any
  path that does surface the error document.
- Mode-work coexistence for the installer wiring: the generator owns the
  single track slice of the interactive help and of the bash
  completion. Every refresh first removes the earlier work help entry
  and any track completion arm (its own or a stale competing arm left
  by a bad merge) and then re-adds them, so repeated regeneration and
  `--check` are byte-identical whether or not the complementary
  `unio track mode` work is merged, and
  `tools/embed-tracking-preview.py --check` is never disturbed. The work
  help is placed after the `track mode` entry and its continuation
  lines - preserved byte for byte - whenever that entry sits right
  after the complete `track apply --comment` entry, and directly after
  the apply entry otherwise. The one completion arm offers
  `mode preview apply work` (`track mode` completes
  off/lightweight/standard/full; `track work` completes preview/apply
  and then the action types; the legacy release option suggestions for
  `track preview`/`track apply` are preserved), and the `track` main
  command occurs exactly once. The public help shows the action list,
  a usable example (`unio track work preview status --issue N --text
  ...`) and that apply needs `--confirm HEX --receipt FILE`; no
  engineering internals are printed there. Offline regressions inject
  synthetic mode lines immediately after the apply lines and competing
  completion arms into a temporary installer copy only.
- Test-fixture correction for the installer wiring (issue #30): the
  offline installer tests no longer assume a bare installer. Each
  generator regression now runs against two fixtures: the
  repository's unio-install.sh exactly as shipped - bare before the
  release, already populated with the embedded work block and the
  real `track mode` entry after it - and a stripped temporary
  baseline normalized back inside the temporary copy only (the
  embedded work block, the work help entry, any track mode entry,
  every track completion arm and the track completion command word
  removed). Synthetic mode help lines and stale duplicated entries
  are injected only into that baseline, which holds no mode entry of
  its own, never in front of the real one; on the real fixture the
  actual shipped mode entry is asserted directly and preserved byte
  for byte through a refresh of both generators. The block test no
  longer mistakes the original's own populated work block for
  untouched original text, and a new reproduction populates the
  fixture with a first generation and asserts that a second
  generation against the populated installer is byte-identical,
  keeps the block separate, leaves `--check` green and still
  dispatches through to the engine. No failure is masked: every
  real-fixture assertion holds in either shipped state.

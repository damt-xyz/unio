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

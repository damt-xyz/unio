- New optional GitHub status-comment workflow for `unio track` (TRACK-COMMENT,
  issue #30): `unio track preview --comment ...` extends the unchanged plain
  preview (same three GETs, same output, manual body marker) with a read-only
  plan for one managed status comment on the issue, and `unio track apply
  --comment ... --confirm SHA256 --receipt PATH` applies it explicitly.
  Comment mode reads the same release, tag-commit and open non-PR issue facts
  plus GET `user` and one page of
  `repos/OWNER/REPO/issues/N/comments?per_page=100` (GET-only, explicit
  github.com hostname, bounded streaming reads, disabled prompts), validates
  the canonical `issue.repository_url`, positive integer issue and user ids
  and the exact issue number to avoid redirects, and fails closed on
  comment-count mismatches, 100+ comments, duplicate markers, managed
  comments owned by another author, and malformed or noncanonical bodies
  (including added prose); issue descriptions, unrelated comments and
  contributor prose are never touched. The managed comment's unique first
  line is exactly `<!-- unio:status-comment v1 -->` (distinct from the legacy
  `unio:tracking` issue-body marker) with a deterministic body built only
  from the validated release, commit, issue number and explicitly
  operator-reported counts (unknown when absent); the action is add when
  absent, replace when stale, none when current.
- Apply binds safety to a plan sha256 over the target repo, issue identity,
  actor, issue updated_at and body digest, immutable release/tag commit,
  counts, the previous managed comment's id/body/version (or absence) and
  the exact proposed bytes; it refetches all facts fresh, refuses before
  any mutation when `--confirm` (full 64 lowercase hex from the preview of
  the same inputs and current state) does not match, and performs at most
  one confirmed `gh api` POST or PATCH with a JSON stdin containing only
  the body - no retries, the returned id, author, issue URL and exact body
  verified before success. `--receipt` must be a new private local JSONL
  file (exclusive 0600 create, synced): a pre-mutation `pending` line and a
  synced terminal `applied`, `unchanged` (action none; no remote write) or
  `unknown` line; any uncertain remote outcome (bad reply, transport,
  post-write persistence failure) reports unknown with a manual recheck and
  is never replayed. Preview writes nothing and shows the destination, the
  action, the exact generated comment and the confirmation digest; JSON
  success fields include repo, issue number, action, plan_sha256,
  proposed_body and state. No account ids, raw upstream output, old prose,
  paths or credentials appear in printed output or receipts, and no
  cross-machine update is claimed atomic.

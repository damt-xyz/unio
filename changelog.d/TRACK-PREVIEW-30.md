- New read-only `unio track preview` (first slice of #30, not a full
  delivery): resolves a published release, its exact tag commit through the
  fully qualified `refs/tags/<tag>` endpoint (`Accept:
  application/vnd.github.sha`, raw full sha) and an open issue through
  GET-only `gh api` calls to github.com, reports operator-supplied gate
  counts exactly (unknown when not supplied, never native proof, mismatched
  revisions refused), and suggests a bounded comment whose only owned line
  is the `unio:tracking` marker, compared against the issue body only;
  it never posts, edits, merges, closes or writes any state, refuses
  drafts, closed issues, pull requests and ambiguous markers, and never
  prints remote body text, account ids, paths, auth data or gh errors.
- Review hardening (TRACK-READ-30): gh stdout is now read streaming under
  a 1 MiB byte bound with stderr discarded, prompts disabled
  (`GH_PROMPT_DISABLED`) and the time limit enforced even when no bytes
  arrive; the one gh child is terminated and reaped on refusal, malformed
  and deeply nested JSON is refused without a traceback, invalid tag
  components (empty, leading dot, `.lock`) are rejected, and unused
  constants were removed.

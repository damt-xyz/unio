- New read-only `unio track preview` (first slice of #30, not a full
  delivery): resolves a published release, its exact tag commit and an open
  issue through GET-only `gh api` calls to github.com, reports
  operator-supplied gate counts exactly (unknown when not supplied, never
  native proof, mismatched revisions refused), and suggests a bounded
  comment whose only owned line is the `unio:tracking` marker; it never
  posts, edits, merges, closes or writes any state, refuses drafts, closed
  issues, pull requests and ambiguous markers, and never prints remote
  body text, account ids, paths, auth data or gh errors.

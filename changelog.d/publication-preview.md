- New read-only `unio publish preview` shows which exact selected files would
  change from a pinned cached base to an exact candidate commit, against the
  owner-approved release or same-remote destination, without publishing.
  Offline, fail-closed, with a deterministic digest of base plus selected
  delta; omitted private paths are counted, never named.
- Hardened the preview (issue #16 corrections): the remote must resolve to
  exactly one push destination (extra equally pinned push URLs are refused),
  selected additions whose overlay would implicitly delete an omitted
  parent/child path are refused until every prerequisite change is explicitly
  selected, and every git read runs with `GIT_NO_LAZY_FETCH=1`,
  `GIT_OPTIONAL_LOCKS=0`, an empty `GIT_ALLOW_PROTOCOL` and a subprocess
  timeout, so a partial clone never gains objects from a preview; a synthetic
  local `file://` tree:0 fixture proves the refusal with unchanged object
  files.

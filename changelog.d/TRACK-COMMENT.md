- New opt-in status-comment workflow for `unio track` (issue #30):
  `unio track preview --comment ...` shows a read-only plan for one managed
  status comment on the issue, and `unio track apply --comment ...
  --confirm DIGEST --receipt PATH` applies it only after the printed
  confirmation digest is replayed and a new private receipt file is
  created. The plain preview is unchanged.
- Apply rechecks every fact first: the plan digest binds the issue, the
  managed comment (including its updated timestamp) and the release
  (including its id and publication time), so changed state - a recreated
  release, an edited or redirected comment, another author's comment - is
  refused before any write instead of overwriting.
- A write whose outcome cannot be verified prints Unknown, records it in
  the receipt and asks for a manual recheck; it is never replayed.
- The apply output (JSON and human) no longer shows the raw numeric
  comment id; the verified id is kept only in the synced private 0600
  receipt for recovery. The public issue number is still shown.

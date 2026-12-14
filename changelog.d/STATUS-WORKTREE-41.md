- Keep every worker visible in `unio status`: an empty or unreadable worker
  directory shows ? (Unknown) values instead of aborting the whole overview
  under pipefail, rows and later sections continue, and plain folders without
  a `.git` entry never inherit an enclosing repository's status.
- Merge the branch name and uncommitted-file count into one machine-readable
  `git status --porcelain=v2 --branch` call per worktree, streamed line by
  line with no optional git locks: at most two git invocations per healthy
  worker, with the existing row format, running-lock labels and project-base
  unreviewed counting unchanged.
- Refuse values from unsuccessful git processes: the per-worker status summary
  is a bounded pipeline whose failure discards the whole summary, so a status
  that printed a valid branch header and then failed no longer shows a guessed
  count, and a failing `git rev-list` discards partial output; such rows show
  ? (Unknown) while later rows, the running-lock label and the policy section
  still render.
- The status regression records git invocations with structured arguments and
  counts them per worker regardless of a trailing slash in `-C`, requires one
  or two calls per healthy worker, and covers a status that emits lines before
  failing.

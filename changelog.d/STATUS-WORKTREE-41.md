- Keep every worker visible in `unio status`: an empty or unreadable worker
  directory shows ? (Unknown) values instead of aborting the whole overview
  under pipefail, rows and later sections continue, and plain folders without
  a `.git` entry never inherit an enclosing repository's status.
- Merge the branch name and uncommitted-file count into one machine-readable
  `git status --porcelain=v2 --branch` call per worktree, streamed line by
  line with no optional git locks: at most two git invocations per healthy
  worker, with the existing row format, running-lock labels and project-base
  unreviewed counting unchanged.

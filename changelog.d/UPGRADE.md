# UPGRADE — `unio upgrade` / `unio rollback` (issue #43)

- `unio upgrade [--check]` updates the unio CLI to the newest release and
  `unio rollback` restores the previously installed one. Both are explicit
  operator actions — unio never upgrades or rolls back itself, and
  `--check` only reports what an upgrade would do. `--help` now shows
  these exact usages instead of the updater's internal parameters.
- On an interactive terminal, unio now shows a short notice when a newer
  release is available (and only there: scripts and non-interactive runs
  stay silent, and a redirected stderr stays clean).
- Commands that start real work (`unio run`, `unio review`, `unio race`,
  `unio dispatch`, managed lead sessions, ...) hold a shared maintenance
  lock while they run, so an upgrade or rollback can never replace the CLI
  under active work. While an upgrade is actually in progress those
  commands refuse before starting anything; read-only commands are never
  touched. Every command the lock does not apply to — `unio save usage`,
  `unio save create` and the other non-continue save subcommands included —
  passes the guard with explicit success, so no normal command is ever
  killed silently by the guard itself.

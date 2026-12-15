# UPGRADE — generated upgrade wiring for `unio upgrade` / `unio rollback` (issue #43)

New `tools/embed-upgrade.py` regenerates every upgrade region of the
standalone installer from one canonical build, so the self-update wiring
issue #43 frozen at b55c49f lands as reviewed bytes instead of hand edits.
On a tree with the sibling source modules (exactly one of
tools/runtime/unio_upgrade.py or tools/unio_upgrade.py, and likewise
unio_upgrade_files.py; zero or two candidates is an error) it writes seven
regions: an install-time EMBEDDED UPGRADE block that installs both helper
modules to symlink/hardlink-checked `$CONF_DIR/lib` destinations like the
CLI-updates block; runtime EMBEDDED UPGRADE WIRING functions that exec
`python3 -I -S -B "$CONF_DIR/lib/unio_upgrade.py" --conf ... --bin
<realpath of the running executable> --completion <UNIO_COMPLETION_FILE,
else UNIO_COMPLETION_DIR/unio, else the bash-completion default>
--current "$UNIO_VERSION" --root <find_root fact, empty outside a project>`
for `unio upgrade [--check]`, `unio rollback` and internal `notice`, with
`--help` forwarding and short usage refusals for anything else; the
EMBEDDED UPGRADE AWARENESS call inside `cli_updates_awareness` after its
`UNIO_CLI_UPDATES_OFF` short-circuit, gated to a genuine interactive tty
(stdin and stdout) so scripts never see a notice and the CLI-updates line
is untouched; the `upgrade`/`rollback` dispatch arms; the help lines; and
the completion entries (`upgrade`/`rollback` commands, `--check --help`
and `--help` options). Re-running is idempotent (regions replace between
their own markers), a missing region is rebuilt from a unique anchor, an
absent or duplicated anchor fails before any write, and `--check` names
the first stale or missing region — a stale embedded helper or a stale
shell dispatch cannot pass. The generated installer is not committed on
this branch: `tests/unio-upgrade-wiring.py` exercises the helper on a
private copy of the real installer with two fake sibling modules, then
installs the generated build into a temp HOME whose paths contain spaces
and asserts the installed CLI's flag wiring, paths, version, project
fact, help forwarding, refusals, notice gate and completion behavior,
plus the untouched `unio update clis`/help/version behavior. No automatic
upgrade exists anywhere in the wiring.

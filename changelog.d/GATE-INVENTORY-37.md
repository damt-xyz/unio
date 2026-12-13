# Gate inventory: four portable suites registered (GATE-INVENTORY-37)

Register `tests/unio-route-contract.py`, `tests/unio-external-evidence.py`,
`tests/unio-review-context.py` and `tests/unio-ledger-writers.py` in the gate
catalogue (`python3 -B`, lanes: adapters, evidence-review, evidence-review,
safety-core), plus `--check` byte-identity lines for
`tools/embed-external-evidence.py` and `tools/embed-review-context.py` and a
new non-writing `--check` mode for `tools/embed-ledger-writer.py` that
verifies both embedded regions (normal refresh invocation unchanged). The
baseline snapshot records the additions under `runtime_additions`; the
original 125-command baseline, order, fail-fast and PARTIAL labels are
unchanged. The runner self-test now inventories `tests/unio-*.py` and `.sh`
so a new suite cannot silently disappear: registered wrappers must still
reference their transitive suites (`unio-quality.sh` → quality-cases and
quality-coverage, `unio-probes.sh` → index-lock; never rerun), and
`tests/unio-rust-worker-supervisor.py` is documented standalone opt-in with
a Cargo prerequisite (no normal Rust dependency). VALIDATION-MATRIX.md drops
brittle prose counts in favour of `--list` as the authoritative listing.
Follow-up (GATE-REACH-37): the inventory now counts only real invocations —
direct registration requires the script operand of a `bash`/`python3 [-B]`
gate command (an `echo` argument is text, not execution) and a wrapper
reference must be a non-comment, non-echo invocation line (including
`$(python3 -B "$HERE/x.py" 2>&1)` and `python3
"$QUALITY_REPO/tests/x.py"` forms) — and it reports stale direct
registrations plus nested suites that are also executed directly.
Follow-up (GATE-COMMANDS-37): lead recheck tightened the two coverage
predicates to the launcher shapes the catalogue and the two wrapper files
actually use. A direct registration is now exactly `bash <script>` or
`python3 [-B] <script>` — `bash -n` (a syntax check) and `python3 -c` (a
string) no longer count as execution — and a wrapper reference must start
the line (only a shell variable assignment and command substitution may
precede the interpreter), so inline comments like
`true # python3 unio-x.py` and quoted echo mentions never count. The
nested script operand must be exactly `$HERE/<suite>`,
`$QUALITY_REPO/tests/<suite>` or a literal `tests/<suite>` form, so the
same basename in a different directory no longer matches. The missing
static byte-identity check `python3 -B tools/embed-run-wait.py --check`
is registered as `embed-run-wait-check` and recorded under
`runtime_additions` in catalogue order.

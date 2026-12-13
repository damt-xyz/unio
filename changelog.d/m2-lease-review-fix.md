M2-LEASE-REVIEW-FIX-20261205: every permitted ledger append, including
the legacy 0644 mode repair, now acquires the same bounded exclusive
lease first, re-verifies the repaired lease is really private (refusing
when chmod cannot establish it) and validates the open descriptor, so a
held old-mode lease refuses without appending; a refused pre-launch
run_start aborts before any provider call, a refused post-run append
keeps the genuine Source exit (17 stays 17, never errexit's 1) with the
actual ledger refusal preserved on stderr and in the task report, and a
successful Source with a refused append returns the distinct
failed-bookkeeping status while the report keeps the real exit 0. Both
embedded writer copies regenerated; narrow regressions in
`tests/unio-ledger-writers.py`.

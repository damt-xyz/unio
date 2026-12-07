M2-LEDGER-WRITER-LEASE-20261204: all managed `coord/reports/ledger.jsonl`
appends (engine `ledger_add` + stock post-merge hook) now serialize through
one private lease, `coord/.locks/ledger-writer.lock`, with a bounded wait,
unsafe-path refusals and explicit NOT-logged evidence; regression in
`tests/unio-ledger-writers.py`.

M2-LEDGER-WRITER-HARDEN-PRIVATE-20261204: the lease is now a private owned
mode-0600 regular file (no-follow, owner/link/mode and rebind checks),
hook and engine share one byte-identical writer module
(`tools/ledger-writer.py` via `tools/embed-ledger-writer.py`) that
JSON-serializes merge subjects (Windows paths, quotes, tabs) and bounds
`UNIO_LEDGER_LOCK_WAIT` to whole seconds 0-600, refusing invalid or
excessive values immediately.

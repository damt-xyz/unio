### Changed
- Regenerated `unio-install.sh` so the packaged adapters embedded in the installer are byte-identical to the AGPL-licensed source headers (`python3 -B tools/embed-adapters.py --check` passes); no manual installer edits and no change to previous releases.
- Included the new `ledger-recovery` and `tracking-preview` helpers in the AGPL bundle: their SPDX identifiers are now `AGPL-3.0-only` and the installer embeddings were regenerated (`python3 -B tools/embed-ledger-recovery.py`, `python3 -B tools/embed-tracking-preview.py`).

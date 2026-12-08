unio-release-0.5.37 (release metadata only; feature code, embedded payloads and
runtime behavior untouched): `UNIO_VERSION` is 0.5.37 and
`docs/RELEASE-0.5.37.md` is the operator release guide. Proposed entry for the
CHANGELOG roll-up, host date 2026-12-08, two features first:

- New `unio check-in WORKER [--file PATH] [--request-id ID] [--wait N] [--tail N] [--json]` exact-session live check-in for managed routes: one bounded live question through the same hardened `steer --now` channel (exact session pinned, idempotent request id, never queued, never a new task/turn), with channel acknowledgement, the correlated assistant reply and subsequent unconfirmed activity kept distinct; managed Codex and opt-in managed Vibe deliver live while ordinary headless workers report their actual supported status instead of simulating delivery, and stale sessions or missing evidence report Unknown.
- An interactive first `unio lead-session start` now offers the read-only planner's guided setup: the `unio onboard` four-question flow, a current-versus-proposed preview and an explicit confirmation; a confirmed goal is honored for the session, only confirmed settings are applied through the real native policy engine, and skipping, declining, JSON and redirected starts never wait and change nothing.
- Carries the verified draft foundation: worker-manifest cleanup preservation; audited ledger staging/writer lease with original exit preservation; bounded review context and external-work evidence; allowlisted read-only publication preview; offline gate output isolation and AUTO long-path diagnosis.
- Describes the optional Rust supervisor as an offline pilot only. The actual ledger apply, GitHub/GitLab PM modes, account/billing changes and other platform work stay separately paused and out of this release.

Pending, lead only: observed acceptance receipts, the full quality gate, the
CHANGELOG.md heading, publication and installs. No release, real provider
trial, gate run, download or install has occurred in this preparation.

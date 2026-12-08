# Unio 0.5.37

Unio 0.5.37 adds live worker check-ins and guided setup at a managed lead
start, and collects the verified reliability and recovery foundation already
on this branch. The two features are described first; the optional Rust
supervisor remains a pilot.

## Live worker check-ins

Use `unio check-in WORKER` as the one-command live check-in. It observes the
exact latest session state and the newest bounded activity records, then
delivers one live question to the active turn through the same hardened
`steer --now` channel: the exact session is pinned, the request id is
idempotent, and the text is never queued and never starts a new task or turn.

Channel acknowledgement, the correlated assistant reply and any subsequent
unconfirmed activity stay distinct. `--wait N` (bounded 0..300 seconds,
default 30) observes the existing output stream for a visible reply after the
acknowledgement; an accepted check-in alone never proves a reply. Managed
Codex and the opt-in managed Vibe route deliver live. Ordinary headless
workers and legacy exec routes report their actual unsupported status
instead of simulating delivery, and stale sessions or missing evidence
report Unknown.

## Guided setup at a managed lead start

The first interactive `unio lead-session start` (TTY stdin and stdout, human
text output, no existing owner session) offers the read-only planner's guided
setup: the `unio onboard` four-question flow, a current-versus-proposed
preview of pace, tier, lead and budget groups with the exact native commands,
and an explicit confirmation. Nothing is applied until you confirm, and a
confirmed goal is honored for the session; the requested goal file is never
rewritten.

On confirmation, only the proposed native `unio mode`, `unio tier`,
`unio account` and `unio lead` commands run, through the real native policy
engine, so its transaction lock, real account mappings, owner holds and
capacity limits always decide; every applied and refused command is reported
honestly. Skipping, declining, `--json`, redirected input, attach flows,
`--help` and existing sessions never wait and change nothing.

## Verified reliability and recovery foundation

This release also carries the already verified draft foundation:

- The owned worker manifest stays pinned with an open descriptor for its
  lifetime, and cleanup removes only the pinned file's own name, preserving
  a same-path replacement.
- Managed ledger staging and the writer lease are audited, with a bounded
  wait through one private lease, and the original exit is preserved.
- Opt-in bounded review-context packets and external-work evidence bind
  exactly the supplied material by SHA-256 and byte length; they are manual
  evidence and never confer native acceptance.
- The allowlisted, read-only `unio publish preview` shows which selected
  files would change from a pinned cached base to an exact candidate
  commit, without publishing.
- The offline quality gate no longer passes live status destinations to
  child fixture commands, and the AUTO workspace-refusal diagnosis leads
  with the human-readable reason before the possibly very long path.

## Optional Rust supervisor pilot

The optional Rust supervisor remains a pilot: a dependency-free,
offline-only crate (`rust/worker-supervisor`) that supervises bounded
synthetic child scenarios and records exact JSON observations. It is not part
of the installed runtime and supervises no real provider processes.

## Scope and limits

- Managed Vibe steering works only on the supported, opt-in
  `vibe-app-server` route; ordinary headless workers show their actual
  supported status.
- The actual ledger apply, GitHub/GitLab PM modes, account/billing changes
  and other platform work remain separately paused and are not part of this
  release.
- This document prepares release metadata. No release has been published, no
  real provider trial has run, and the full gate, downloads and installs are
  not claimed here. The lead supplies observed acceptance receipts before
  publication.

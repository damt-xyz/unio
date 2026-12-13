- An interactive first `unio lead-session start` now offers guided setup
  (the `unio onboard` four-question flow, a current-versus-proposed
  preview and an explicit confirmation) and applies only confirmed
  pace/tier/lead/account settings through the real native policy engine;
  skipping, declining, JSON, redirected input and existing sessions
  never wait and change nothing.
- A confirmed typed goal is now honored for that start with the exact
  native goal semantics (the requested goal file is never rewritten, and
  a goal-only change gets its own confirmation); required start
  arguments are validated before any policy mutation, and proposals that
  would strand the codex-only managed route (a non-codex lead, an
  incompatible codex account remap) are refused without running so the
  original policy is preserved.

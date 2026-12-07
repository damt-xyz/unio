# M4-RUST-SUPERVISOR-20261204

Added the first Rust CLI component: `unio supervisor pilot` runs the
dependency-free `rust/worker-supervisor` crate's synthetic child-process
scenarios (fast-success, fast-failure, nested, missing-exit-evidence) via an
explicit local executable, preserving its real exit; no provider call, no
work result.

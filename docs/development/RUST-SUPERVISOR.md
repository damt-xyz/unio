# Rust worker-supervisor pilot (`unio supervisor pilot`)

The first bounded Rust core increment used by an explicit Unio CLI command.
It is a small, dependency-free (standard library only) child-process
supervision pilot that runs synthetic local worker cases on Linux/WSL.
It never talks to a provider, never launches a model, and never creates a
native work result.

## Layout

- `rust/worker-supervisor/` — the Cargo crate (`unio-worker-supervisor`).
  No crates beyond the Rust standard library.
- `tests/unio-rust-worker-supervisor.py` — real-process tests plus the
  installed-CLI wiring proof (isolated install).

## Build

Keep the Cargo build target outside the source tree:

```sh
CARGO_TARGET_DIR=/tmp/unio-rust-supervisor-scratch \
  cargo build --release --manifest-path rust/worker-supervisor/Cargo.toml
```

The test does exactly this with a per-run scratch directory. Never update
system tools for this pilot; the test fixture installs an isolated Unio
via `UNIO_BIN_DIR`/`UNIO_CONF_DIR`/`UNIO_COMPLETION_DIR` overrides only.

## Scenarios

`unio supervisor pilot /absolute/path/to/unio-worker-supervisor SCENARIO`
runs exactly one named synthetic scenario:

| scenario               | what it proves                                                |
|------------------------|---------------------------------------------------------------|
| `fast-success`         | launch success captures the exact child result (exit 0); a legitimate fast exit is preserved as observed |
| `fast-failure`         | the exact nonzero child code (3) is captured and mirrored     |
| `nested`               | owned descendants: the direct child owns and boundedly terminates a hanging fixture, signalling nothing outside its owned children; the descendant evidence is relayed in the observation |
| `missing-exit-evidence`| launch success with genuinely absent evidence: `exit` is `null` with the explicit state `no-exit-evidence`, never a fabricated exit; the owned child is then killed and reaped under a small deadline |

The deliberately hanging fixture is bounded twice: the supervisor holds the
`Child` handle and applies a small deadline (kill + reap of that handle only),
and the fixture self-exits within its own 30s budget so even an orphan cannot
linger. There is no PID scanning, no process-group signalling, and no
arbitrary signal targets.

## Exit contract

The helper's exit is preserved end to end by `unio supervisor pilot`:

- `0` — observed child exited 0 (nested: the owned tree was bounded and reaped)
- `2` — usage error (helper binary, or CLI argument/scenario refusal)
- `3` — `fast-failure`: the observed child's exact nonzero code
- `4` — launch succeeded but no exit evidence within the deadline
- `5` — launch (spawn) failure

Each run prints exactly one JSON observation line (schema 1) to stdout, for
example:

```json
{"schema_version":1,"command":"unio supervisor pilot","scenario":"missing-exit-evidence","launch":"success","state":"no-exit-evidence","exit":null,"cleanup":{"killed_owned_child":true,"reap_exit":{"kind":"signal","signal":9}},"deadline_ms":2000,"elapsed_ms":2005,"child_pid":630004}
```

## CLI rules

- The helper path must be absolute, existing and executable; anything else
  is refused clearly with exit 2.
- The scenario name must be one of the four names above; malformed names are
  refused with exit 2.
- The command works independently of provider admission and project context;
  it never launches a model and never creates a native work result. Normal
  `unio run` and existing receipts are untouched.

## Test evidence

`python3 -B tests/unio-rust-worker-supervisor.py` builds the crate into a
per-run scratch directory, exercises every scenario as real local child
processes, records a before/after comparison against equivalent local
subprocess observations, and runs one real installed isolated Unio
invocation of the new command to prove the CLI wiring.

The before/after wall times are measured evidence for this machine and run
only; no global speed gain is asserted. Scope limits: Linux/WSL, synthetic
cases only, single owned child handles — production process-group control,
native Windows/macOS, opt-in real-provider routing, a desktop shell and
publishing remain separate scope.

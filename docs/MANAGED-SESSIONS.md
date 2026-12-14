# Managed sessions and steering

Proposed/unreleased 0.5.23 first managed-session CLI slice, building on
`tools/codex-worker.py` with the opt-in managed Codex Source (`codexmanaged`,
route `codex-app-server`) and the opt-in managed Vibe backend (`--backend vibe`,
route `vibe-app-server`).
It provides stable session inspection, ordered output reconnect, and active-turn
steering without starting extra turns, unmanaged CLI instances, or provider calls
for observation.

## CLI interface

```sh
unio session status WORKER [--json]
unio session output WORKER [--after N] [--limit N] [--json]
unio session send WORKER --file PATH --request-id ID [--json]
unio steer WORKER SESSION_ID --file PATH --request-id ID [--now] [--json]
unio check-in WORKER [--file PATH] [--request-id ID] [--wait N] [--tail N] [--json]
```

Use `unio session status WORKER` to discover the session ID for `unio steer`.

Use `unio check-in WORKER` as the one-command live check-in workflow. It is a
convenience over the exact contracts above: it observes the latest session
status and the newest bounded activity records, then delivers one live
question to the active turn over the same `steer --now` channel (exact session
pinned, never queued). Channel acknowledgement and the actual assistant reply
stay distinguishable; `--wait N` (bounded 0..300 seconds, default 30) observes
the existing output stream after the acknowledgement and reports a reply only
when it demonstrably correlates: the built-in question's unique per-request
marker, never a substring or echo of caller-supplied bytes.
Routes that cannot receive live input say so instead of simulating delivery.

Use `--now` for a check-in or instruction that must enter the live channel
immediately. It requires the exact session ID and refuses when live input
is unavailable. Delivery never queues the text, restarts a worker or
interrupts its current tool. An `accepted` result confirms the channel
accepted the instruction. A reply is separate and can arrive when the
worker reaches its next processing point. Managed Codex (`codex-app-server`)
and opt-in managed Vibe (`vibe-app-server`) both deliver live through this
command, while stock headless Vibe and legacy exec routes report `unsupported`
without TTY injection or attaching to an unmanaged run. This flag makes the
live-only intent explicit for callers.

- `unio session status WORKER [--json]`: inspects local session state,
  assigned worker and task, route, supported capabilities, model, requested and
  configured effort, effective inference (Unknown), exit code, and output cursor. This operation
  reads only local metadata and makes no provider call. Completed and failed
  session records remain readable historically and work while STOP is set.
  Unsupported routes (e.g. legacy exec) report unsupported.
- `unio session output WORKER [--after N] [--limit N] [--json]`: retrieves
  ordered output records (agent messages, command output, and lifecycle
  events) from `coord/sessions/`. The default limit is 100 records (maximum 500).
  Returns `session_id`, `worker`, `task`, `next_cursor`, and `output_cursor`
  along with `truncated` and `gap` flags, allowing clients to reconnect and
  stream incremental output without silent omissions or duplicates. Invalid
  bounds refuse.
- `unio session send WORKER --file PATH --request-id ID [--json]`: delivers up
  to 8 KiB of nonempty UTF-8 text from a regular private file directly to the
  currently active turn via supported `turn/steer`. Request IDs are bounded
  portable labels. Steering is idempotent: repeating an identical request returns
  the recorded result without invoking another provider RPC. Changing content
  for an existing request ID refuses. If a transport fails or is uncertain,
  it is not silently replayed. Sending input to a completed turn refuses.

## Live worker check-in

A headless worker can appear to run for minutes with no way to ask what it is
doing. `unio check-in WORKER [--file PATH] [--request-id ID] [--wait N]
[--tail N] [--json]` is the exact-session convenience for that question:
out-of-range `--wait` (accepted 0..300) or `--tail` (accepted 1..100) values,
or an explicitly empty or invalid `--request-id`, refuse with exit 2, a
`stale-or-invalid` state and a precise note naming the accepted range or
shape, before any observation, provider call or delivery.

- **Observation first:** the command pins the exact latest session binding
  (worker, task, session ID), reports the observed session state, route and
  capabilities, keeps effective inference `Unknown`, and shows the newest
  `--tail` (default 20, maximum 100) validated activity records with cursor,
  `truncated` and `gap` honesty flags. Insufficient evidence is reported as
  `Unknown` or `stale`, never as a fabricated status or exit.
- **One live delivery, nothing implicit:** if and only if the exact session is
  active on a `steer_now` route, exactly one check-in message is delivered
  through the existing live send contract: the exact session is pinned with
  `--expect-session-id` semantics, the request ID is idempotent (generated as
  `ci-<hex>` unless supplied), and the message text is the built-in status
  question or a caller-supplied private file. A check-in never starts another
  task or turn, never queues for a later turn, never interrupts a running
  tool, and never executes instructions from worker output. Sessions that
  ended, went stale, or run on routes without live input report
  `unsupported` with the reason and a copyable follow command; nothing is
  delivered on their behalf.
- **Acknowledgement is not a reply:** the `accepted` result is only the
  channel acknowledgement. The assistant reply, when the worker reaches its
  next processing point, arrives in the existing output stream as
  `agent_message` records. With `--wait N` the command observes that stream
  after the acknowledged record and reports a reply (`reply: observed`) only
  on demonstrable correlation: the built-in status question asks for its
  unique per-request marker, so only assistant text containing that marker is
  reported as the reply. Caller-supplied `--file` bytes are delivered
  unchanged and never annotated, and the transport attaches no response to
  the request, so assistant text after the acknowledgement — even an exact
  echo of the sent bytes inside unrelated output — stays unconfirmed activity
  and is reported as `reply: not observed ... (Unknown)` with the copyable
  `unio session output WORKER --after N` continuation instead of claiming one.
  A turn that finishes without a visible reply is reported honestly, not
  retried or queued. Exit status is 0 only for an acknowledged live delivery.

Permission callbacks, account slots, STOP semantics, the stock headless Vibe
default, stale-session refusals and all recorded-history bounds above are
unchanged by this convenience; it composes the same primitives as
`unio session status`, `unio session output` and `unio steer --now`.

## Ownership and boundaries

Sessions run in the existing single-turn managed Source model. Observation and
steering do not start secondary tasks, create new turns, bypass native admission,
or alter startup permissions. File ownership, socket credentials, and live process
identities are validated before control requests take effect. Provider credentials,
tokens, and full RPC envelopes remain private and are excluded from public API output.
Session records survive normal failure and completion under `coord/sessions/`.
Existing STOP meaning is preserved: it blocks new admissions, not the control
channel of an already authorized Source.

## Recorded history and delivery results

History is limited to 16 MiB per session, 64 KiB per JSONL record, and 1 MiB
of recorded JSONL bytes per output page (also at most 500 records). A record
that would exceed the record or archive bound is replaced by an `archive_limit`
marker; subsequent history is Unknown. Ordinary Source stdout/report streaming
continues, and reaching a history limit does not change a successful provider
outcome. Steering refuses before its RPC if its intent cannot be archived.

Output stops at the first corrupt, unsupported, out-of-order, overbound or torn
record and sets `gap` and `truncated`. A torn final line may be an in-progress
append; observation never skips it to claim a complete transcript. A page limit
sets `truncated` while retaining a contiguous cursor prefix. Reconnect using
`next_cursor`; `output_cursor` describes the validated prefix, not a claim about
unreadable history. A missing transcript with recorded output also reports a gap.

Steering returns `accepted` only for a matching active-turn acknowledgement,
`rejected` for a refusal before delivery or an explicit provider rejection, and
`uncertain` when transport or the acknowledgement cannot establish delivery.
Both rejected and uncertain sends exit nonzero. Identical request IDs return
the cached result without another RPC; changed content refuses. Intent is cached
and archived before transport. An archive error after acknowledgement cannot
turn confirmed acceptance into rejection. This does not provide crash recovery
or automatic retries: a terminated Source never resumes a turn.

Status, output and send validate the exact latest/session/worker/task binding.
An archive recorded as active whose backend identity cannot be established is
`stale`, with its unobserved exit left Unknown (`null`); PID disappearance does
not prove success or failure. Recorded terminal outcomes remain terminal while
process cleanup finishes. Refused authorization or a duplicate exclusive native
claim does not replace existing history. Input is read through an owned regular
file descriptor with no symlink following or blocking FIFO open; the full 8 KiB
UTF-8 instruction fits the bounded control frame, including JSON escaping.

These are trusted-host, same-user controls, not OS isolation. Cleanup signals
only the newly created app-server process group while its leader remains
unreaped, then reaps the leader. Processes deliberately detached into another
session are outside that group and are not signalled.

## Opt-in managed Vibe live route

To opt a dedicated worker alias into live steering over `vibe-app-server`,
configure `--backend vibe` on `tools/codex-worker.py` (keeping the stock
headless Vibe adapter untouched):

```ini
vibemanaged=python3 -I -S -B "${UNIO_CONF_DIR:-$HOME/.config/unio}/lib/codex-worker.py" run --backend vibe --model mistral-large-4-0 --effort high
```

Register the worker alias under the same budget group as the ordinary Vibe
route using that subscription. For example, when the existing group is
`mistral`:

```sh
unio init vibemanaged
unio account vibemanaged mistral
unio run vibemanaged TASK
```

- **Route and capabilities:** reports `route: vibe-app-server` and
  `capabilities: ["status", "output", "steer_now"]`. Live `unio worker-effort`
  control is unsupported on this route (`supported: []`, `state: unsupported`
  for reads, `state: rejected` for writes) and never triggers new inference.
- **Startup and subscription auth:** spawns the owned `vibe-app-server` stdio
  process, completes JSON-RPC 2.0 `initialize`/`initialized`, and starts the
  session via `session/start` without `firstTurn`, with `sessionOnly: true`,
  the exact requested model and startup effort, and the exact native worker
  working directory. The requested model and effort are session-only. Before `turn/start`,
  the runner refuses API-key environment variables (`MISTRAL_API_KEY`) and
  requires a typed `providerAuth/read` confirming a first-party Mistral API
  source with active `cli_oidc`. Absent, unavailable, third-party, or API-key
  credentials refuse before inference. Unio reads the app-server's redacted
  authentication status and does not read or log credential files.
- **Permissions and callbacks:** preserves native group/owner admission holds
  and tool permission approval. Codex-only `--sandbox` and `--approval-policy`
  flags are refused on `--backend vibe`, `autoApprove` is never enabled, and
  server-initiated approval callbacks are refused with a JSON-RPC 2.0 error
  rather than auto-approved.
- **Steering and outcomes:** `turn/start` sends `sessionId` and `message`;
  `turn/steer` sends `sessionId`, `expectedTurnId`, and `message`, requiring an
  exact correlated JSON-RPC response ID and `accepted: true`. Positive
  acceptance confirms channel acceptance only, never an assistant reply.
  Stale sessions, wrong-turn or unsupported method rejections (`rejected`),
  and timeouts or unverified acknowledgements (`uncertain`) are cached per
  request ID without silent replay. Non-clean turn stop reasons (`limit`,
  `length`), turn failures, and premature process exits are preserved as failed
  outcomes, and raw provider IDs or errors remain excluded from public control
  responses.

## Relationship to managed lead sessions

`unio lead-session` (see `docs/ADAPTIVE-LEAD-EFFORT.md`) is a separate
experimental opt-in controller for one owned lead per workspace; it is not
part of the worker `unio session` surface above. Worker sessions keep
their fixed requested effort and single-turn steering model; the lead
session instead sends one explicit `turn/start` per owner turn with an
adaptive requested effort (only auto plus low and xhigh in this first
interface) on one owned thread, and never steers a turn mid-flight. Both
share the same honesty rules: no provider calls for observation, Unknown
effective settings, idempotent request ids with no replay or resend, and
STOP that blocks new turns without killing workers. A lead `run` keeps its
owned process alive until the turn ends or a bounded deadline, then
requests an exact `turn/interrupt`; an unconfirmed end stays Unknown and is
handled later by `unio lead-session recover` on the same thread.

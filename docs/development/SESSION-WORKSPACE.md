# Interactive AI session workspace

Design direction discussed with the owner on 2026-10-11; implementation is
planned. The owner is independently finishing dashboard and website details
with Opus. This document does not authorize replacing that delivered design.

Unio should let an owner move from an agent's task card to its actual live
CLI session, send input and return to its files, checks and reviews. Keep the
current dashboard as the shared interface, with a future Sessions view and
an optional desktop window around it.

## Desktop design direction

Recorded on 2026-12-14 from the owner's guidance. The delivered dashboard
keeps its own design and brand. Nothing here has shipped, and these visual
choices do not change the implementation sequence, roadmap priority or
grants. [Astryx components](https://astryx.atmeta.com/components) and
[IDE and AI chat patterns](https://astryx.atmeta.com/templates) guide the
composition as public design references, with no copied code, screenshots
or assets.

The window opens on the daily view. A left column lists the project and its
tasks, with Needs you and Running prominent and completed work quieter. The
center column carries the lead conversation alongside access to each worker,
and the right column is a resizable inspector for live output, changes and
diff, checks and review. No agent owns a permanent terminal pane. Output
opens on demand, the target of your typing is labeled before you send, and
read-only viewing stays visually separate from control. A new draft always
shows its recipient, and viewing a worker never silently retargets a lead
message.

No save is promised, and one may not exist or be resumable. When a worker
stops at a limit, the inspector shows its last confirmed checkpoint and its
age if one exists, or says there is none and shows the last available output
or its absence. It offers to inspect the saved work before deciding on a
transfer. Starting anything needs separate authorization, and no restart is
automatic.

Narrow or zoomed windows focus on one pane with a clear way back and no
horizontal page scroll. Keyboard resizing and pane navigation, visible
focus, strong contrast and reduced motion are required. The look follows
[BRAND.md](../BRAND.md) with the Doto identity, charcoal and light surfaces,
a compact status square plus text, a plain X and no colored edge bars.

The prototype check is one demonstration. Open the window and within a
minute identify what needs your attention, type a draft to the lead, inspect
that worker's changes, and return with the same draft, focus and recipient.
That is the desired experience, not the current reality.

## One engine, several entry points

The CLI, local browser and any future desktop app should use the same task
identities, account slots, saves and authority. A desktop app is an entry point
to Unio, not a second scheduler with conflicting state. Keep the visual work
map as the overview and the session view as a place to inspect and interact.

Native macOS/Windows execution is the separate
[cross-platform milestone](CROSS-PLATFORM.md). A native desktop window does
not itself port Linux worker execution. Conversely, native worker execution
does not require a new desktop design.

## Build in stages

1. **Managed interactive sessions:** launch an eligible AI CLI through Unio
   with an owned pseudoterminal, stable session identity and explicit lifecycle.
   Record worker/task ownership and shared-account admission. Headless task
   runs remain available. Do not claim arbitrary already-open terminals are
   automatically captured or attached.
2. **A session view in the existing dashboard:** select a session, follow its
   output, resize its terminal and send deliberately authorized input. Link to
   the same task, worktree, files, checks and reviews. Keep output observation
   separate from permission to type, approve, stop or launch work.
3. **Cross-platform terminal backends:** use appropriate POSIX/macOS and native
   Windows terminal/process facilities. Test input, resizing, Unicode, process
   exit, reconnect and owned-child cleanup on actual supported hosts.
4. **Optional desktop packaging:** reuse the established web interface and
   engine. Choose a desktop shell only after the managed-session contract
   works; do not commit to Electron or Tauri merely to obtain an app window.
5. **Scoped remote access:** build on session ownership and the
   [phone-pairing plan](MOBILE-SESSION-COMPANION.md). Pair with one selected
   session using revocable grants, rather than exposing the entire machine.

## Acceptance

An owner can launch a managed session, see which task and account it belongs
to, interact with that exact session and reconnect without starting a second
worker. Session termination releases its slot once and preserves available
work/saves. STOP continues to block new work under its existing meaning.

Browser authentication, origin checks and explicit input grants must protect
the terminal endpoint. Read-only dashboard access must not become shell access.
The local server remains loopback by default. Reconnecting does not authorize
a new task, an automatic retry or an extra low-tier account session.

The [Pane project](https://github.com/greenfield-inc/Pane) is an experience
reference for managing live CLI agents across sessions. This is a product
direction comparison, not a decision to copy its code or adopt its architecture.
Unio's implementation should connect those sessions to its existing recovery,
shared-account limits, delegation and independent review workflow.

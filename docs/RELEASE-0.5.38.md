# Unio 0.5.38

You can now update Unio from the terminal, choose how much project tracking to use on GitHub, and recover a damaged run history from a reviewed backup.

## Update the CLI

For 0.5.37 and earlier, rerun the released installer once. Follow the [installation guide](https://github.com/damt-xyz/unio/blob/v0.5.38/docs/user/install.md) to check the release files first. Stop active jobs across projects before changing an installation.

```bash
unio version
unio upgrade --check
unio upgrade
```

The check compares your installation with the latest stable GitHub release. An interactive notice can tell you when an update is available. You choose when to install it. Set `UNIO_UPGRADE_OFF=1` to silence upgrade notices or `UNIO_UPGRADE_OFFLINE=1` to disable upgrade network access.

An upgrade verifies the release checksum and stages the installer before replacing files. Your agent settings and existing templates stay in place. If you need the previous installation, run `unio rollback` offline and check `unio version`. A successful built-in upgrade creates one rollback point. A fresh install or a manual installer run does not create one. Project history stays separate. Busy-work detection has limited visibility across projects.

## Choose a GitHub workflow

In an initialized project, type `tracking` at the advanced setup question or select the level directly. Replace `OWNER/REPO` and the issue number before using this example.

```bash
unio track mode lightweight --repo OWNER/REPO
unio track work preview status --issue 42 --text "The first build is ready for review" --json
```

| Level | What you can do |
| --- | --- |
| Off | Block remote tracking commands for this project. |
| Lightweight | Keep one status comment current on an existing issue. |
| Standard | Also create planning issues and draft pull requests, add labels and set milestones. |
| Full | Also track blockers, reviews, handoffs and decisions, and add an issue to a GitHub Project. |

A preview reads GitHub and shows the proposed change. Applying it takes a separate command, the matching digest and a fresh local receipt. If confirmation gets lost, check GitHub before doing anything else. Unio never retries an uncertain write. Project tracking stays independent of work pace and subscription limits. No background sync, automatic issue closure or GitLab writes are included.

For release announcements, `unio track preview` still supports a manual issue-body update and an opt-in managed release comment. Existing unconfigured projects retain that explicit workflow. Selecting Off blocks it. See [GitHub tracking](https://github.com/damt-xyz/unio/blob/v0.5.38/docs/TRACKING.md) for action arguments and permissions.

## Work and recovery

- `unio status` keeps the remaining workers visible when one folder is unavailable. Live check-ins can follow a busy output stream across pages and report uncertainty when the underlying history changes.
- `unio save usage` reports remaining archive capacity. To compress new checkpoints where it helps, upgrade all readers first and then set `UNIO_SAVE_COMPRESSION=zlib`. Existing checkpoints stay unchanged.
- `unio ledger recovery-apply` can install a staged recovery package under STOP. It checks both digests, holds the writer lock and records the recovery. Use the [recovery guide](https://github.com/damt-xyz/unio/blob/v0.5.38/docs/development/LEDGER-RECOVERY.md) before applying it.
- `unio onboard` accepts pace names and offers an optional Superpowers planning or task request. No skills are installed automatically. [Guided setup](https://github.com/damt-xyz/unio/blob/v0.5.38/docs/QUICK-ONBOARDING.md) explains what changes after confirmation.
- The standalone installer carries the current AGPL adapter sources. Integration listings distinguish implementation details from the CLI versions installed on your machine.

# Install Unio

Unio is a command-line tool for Linux, including Windows through WSL (Ubuntu works well), with a local browser
dashboard. macOS is not supported yet: Unio relies on Linux tools such as `flock`. Unio is free and open source; there
is nothing to buy.

## What you need

- Linux or WSL with Bash, Git, Python 3 and standard tools such as `flock`.
- For real tasks: at least one AI coding tool, installed and signed in. The included settings cover Claude Code,
  Codex, Antigravity, OpenCode and Grok; use the ones you have.

## Install and rehearse (no AI calls)

The rehearsal needs no AI account and uses no AI allowance.

```bash
git clone https://github.com/damt-xyz/unio.git
cd unio
bash unio-install.sh
export PATH="$HOME/.local/bin:$PATH"
unio selftest
```

The self-test runs the whole workflow with pretend AIs in a temporary project. The command is `unio`. Each
[release](https://github.com/damt-xyz/unio/releases/latest) also ships `unio-install.sh` and a source archive with
checksums.

## Where Unio keeps its files

- Commands: `~/.local/bin`. The [setup guide](../SETUP.md) shows how to keep the PATH change for future terminals.
- Settings: `~/.config/unio` (for example `agents.conf`, the list of AI tools Unio can call).
- Per project: task files, results, handoffs and worker copies live in the project's own workspace, next to your
  repository.

## Choose your path

- **Already installed:** [open your project and follow everyday work](../DAILY-USE.md).
- **Let my AI coordinate:** [start with your AI](start-with-your-ai.md).
- **Show me the whole idea:** [take the worked-example tour](../EXAMPLE.md).
- **Walk me through setup:** [follow the complete guide](../GUIDEBOOK.md), including signing in to your AI tools.
- **I know terminals:** [use the compact setup reference](../SETUP.md).
- **Guided setup:** run `unio onboard` from your repository. Four short questions give you a setup plan and a prompt
  you can paste into your lead AI. See the [quick onboarding guide](../QUICK-ONBOARDING.md).
- **Starting a different project:** copy a [beginner starter prompt](../ai/NEW-USER-STARTERS.md) for one
  subscription or several.

Note that `unio onboard` on its own only prints a setup plan. The interactive
managed setup is offered by `unio lead-session start`; starting a provider CLI yourself cannot
trigger it.

## Your first real task

Try a project you do not mind experimenting on, for example with Codex:

```bash
# Use your own Git repository URL; it needs at least one commit.
unio new YOUR_REPOSITORY_URL my-project codex
cd my-project/repo
unio doctor
unio agents
```

`unio new` prepares the project and the `codex` worker folder; it starts no helper.

Next, [start your lead AI](start-with-your-ai.md) in `my-project/repo`.

If you have one AI subscription, leave the lead to do this first task solo: no helper is required. The default `low`
tier allows one workflow per shared budget group, the registered lead already holds that slot, and a helper on the
same subscription is refused before any provider call.

To run work in parallel, add a helper on a different subscription after checking `unio policy`: it shows the active
tier, the lead reservation and the account mappings. Letting a helper spend the lead's budget is a separate, explicit
opt-in that Unio never applies on its own. Copy the matching [new-user starter prompt](../ai/NEW-USER-STARTERS.md)
for [one subscription](../ai/NEW-USER-STARTERS.md#one-subscription) or
[several subscriptions](../ai/NEW-USER-STARTERS.md#multiple-subscriptions) before you begin.

`agents` shows what is installed, not remaining quota or sign-in status. `smoke` makes real test calls, so it uses
some of your allowance.

If your AI tool keeps asking before each `unio` command, or its own safety system refuses to run them,
[allow those commands once](../SETUP.md#9-lead-ai-permissions) instead of switching its safety checks off. Unio's own
refusals, such as `STOP is active`, say why in their message.

## Open the dashboard

```bash
unio dashboard ensure --open-browser
```

It prints the local link and reuses a running dashboard. The dashboard is read-only by default and stays up until
`unio dashboard stop`; closing it does not stop workers. Ask your lead to run this command at session startup so you
can follow the work. It does not attach or record an existing AI chat.

## Upgrade and rollback

New versions are listed in the [changelog](../../CHANGELOG.md) and on the
[releases page](https://github.com/damt-xyz/unio/releases). There is one supported path for each install.

Versions up to 0.5.37 do not have the commands below yet. Such older installs require re-running the released
installer once, exactly as in the first install steps above: get the new release (or `git pull` your clone) and run
`bash unio-install.sh` again. Unio may show an infrequent interactive notice about a new release and such a notice never
installs anything by itself.

From 0.5.38 on, use the upgrade commands. Close active work first, including work in other projects. Busy-work detection
is best effort and cannot promise to see every workspace.

```bash
unio upgrade --check
```

`unio upgrade --check` looks for a newer stable public release of Unio itself and changes nothing.

```bash
unio upgrade
```

`unio upgrade` stages that release, checks its published SHA256SUMS, keeps your settings and existing templates,
stores a private one-step backup, and declines changes while detected work is busy.

```bash
unio rollback
```

`unio rollback` returns to the previous install from the most recent successful upgrade, works offline and never
rewinds projects. `unio version` confirms the result.

Checking the AI tools themselves is separate. Use `unio update clis --check` for other providers' CLI versions, covered
in [CLI updates](../CLI-UPDATES.md).

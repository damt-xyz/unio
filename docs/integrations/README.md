# Optional subscription adapters

Unio packages four optional adapter helper scripts: a Mistral Vibe
implementation worker, a Perplexity Pro research and code-proposal adapter, a
routine GitHub Copilot proposal worker and an Antigravity implementation
worker. The standalone installer copies all four, and each also runs from a
source checkout. Bundled is not enabled, enabled is not signed in, and
sign-in says nothing about remaining allowance: the roles below describe what
each helper does, not which version is installed or who is authenticated.
Install and sign in to the
external tool manually; the adapter does not purchase credits, change billing or
fall back to another paid service.

## Where the adapters live

| Adapter | Source checkout | Installed copy |
| --- | --- | --- |
| Vibe worker | `tools/vibe-worker.py` | `~/.config/unio/lib/adapters/vibe-worker.py` |
| Perplexity worker | `tools/perplexity-worker.py` | `~/.config/unio/lib/adapters/perplexity-worker.py` |
| Copilot worker | `tools/copilot-worker.py` | `~/.config/unio/lib/adapters/copilot-worker.py` |
| Antigravity worker | `tools/antigravity-worker.py` | `~/.config/unio/lib/adapters/antigravity-worker.py` |

The standalone installer copies the exact reviewed adapter bytes to
the installed path above (or under `$UNIO_CONF_DIR/lib/adapters`). On an
older installation that lacks a helper, rerun the installer or use the
source-checkout path. Installing Unio installs no
Vibe, Perplexity connector or other external
dependency, and starts no model.

To see what is present, run:

```bash
unio integrations          # human-readable
unio integrations --json   # schema_version 1
```

It reports each adapter's role, installed path, whether that file is present
and its setup guide. It only reads local file metadata: it loads no adapter or
dependency, reads no token or config contents, makes no network or model
request and writes nothing. It works outside a project and while STOP is set.
Keep four states apart. **Bundled** means the installer copied the helper
file; `installed: true` asserts only that. **Enabled** means you added an
explicit `agents.conf` alias and mapped it to a budget with `unio account`.
**Signed in** belongs to the external tool, not to Unio. **Quota** is the
subscription's remaining allowance; Unio never reads it. A version inventory
is not proof of authentication, and an unsupported or missing observation is
Unknown, not a sign-out. The standalone Claude Code readiness check
([authentication observations](../development/AGENT-READINESS.md)) also
returns Unknown for a Claude Code version it does not recognize, without
meaning the account is signed out. Authentication and capacity remain
`unknown` here for every adapter.
`--json` needs Python 3, run isolated with the standard
library `json` module only. The command never launches an adapter: you still
add an explicit `agents.conf` alias, map it to its budget with `unio account`
and start it with `unio run`, so native per-budget slots stay in force.

The routes below state each helper's actual role: implementation workers
apply and test changes themselves, proposal and research helpers only draft
text or code for a separate implementation agent to check. Which tool version
you get is decided by the tool you install, not by Unio.

| Route | Use it for | Guide |
| --- | --- | --- |
| Mistral Vibe | Implementation tasks; your installed Vibe tool's own version, model and effort settings apply | [Vibe worker setup](MISTRAL-VIBE.md) |
| Copilot Free / Auto Balance | Routine documentation and small mechanical proposals; local/BYOK models excluded | [Copilot setup](GITHUB-COPILOT.md) |
| Perplexity Pro web | Research and draft code proposals using the connector's configured routes; a separate implementation agent checks, applies and tests them | [Perplexity setup and proposal workflow](PERPLEXITY-WEB.md) |
| Antigravity / agy | Implementation tasks; your installed Antigravity CLI's own version, model and effort selectors apply | [Antigravity setup](ANTIGRAVITY.md) |

Perplexity supplies research, citations and proposed code from selected context.
A capable implementation agent checks that proposal, applies suitable changes
in its own Unio worktree and runs the assigned validation. The lead reviews
the actual diff and evidence. Generating a proposal does not accept a change.
The adapter never executes suggested commands or applies a patch automatically.

Keep aliases on the same subscription in one shared budget group. Perplexity,
Mistral Vibe and OpenCode are separate account routes even when they offer the
same underlying model. In low tier, each shared budget permits one independent
native workflow, including a lead when that account hosts it. For example,
after adding the aliases from each guide:

```bash
unio account vibeglm mistral
unio account vibe35 mistral
unio account perplexityglm perplexity
unio resume
UNIO_TIMEOUT=5460 unio run vibeglm-feature TASK-ID
unio stop
```

All four adapters passed focused offline tests. The corrected Vibe wrapper also
made a real GLM 5.3 implementation run: it saved an early commit, then reported
a connection failure with native exit 2. Opus completed that saved packaging
work and passed four native checks. This is not a model-quality ranking.

A genuine Perplexity request on the GLM 5.3 Thinking route succeeded for one
owner's Pro account. Its readiness proposal referenced missing code attachments,
so it is incomplete and its claimed tests are unverified. Proposal prompts now
request code inline; the adapter does not download generated attachments.
A separate Kimi K3 request returned both code files inline. Local inspection
and its proposed tests found one incorrect fixture, so that draft remains
unmerged. Text delivery does not establish implementation correctness.
Remaining allowance and effective model identity stay Unknown. The pinned
connector names GPT-6 Sol, not GPT-6.1 Sol; do not silently equate the two.

Use the [agent fleet guide](../development/AGENT-FLEET.md) to assign all
approved accounts without duplicating their shared-budget workflows.

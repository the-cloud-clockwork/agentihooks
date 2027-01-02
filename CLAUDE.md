# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# The canonical Python is the workspace venv at ~/dev/tcc-ecosystem/.venv
# (~/.agentihooks/.venv must NEVER exist — the installer no longer looks there).
# Call the venv's binaries directly. It is shared with the other editable repos,
# so never `uv run --active` / `uv sync --active` against it (venv_guard blocks it):
# that syncs it to this repo's lock and moves the other repos' packages.
V=~/dev/tcc-ecosystem/.venv/bin

uv pip install --python $V/python -e ".[all]"                  # install/update deps
$V/ruff check .                                                # lint
$V/ruff format .                                               # format
$V/python -m scripts.ci_prepush                                # before every push: lint, format, size
agentihooks init --profile anton                                       # global install
```

`ruff check` and `ruff format --check` fail independently — CI runs both, so run
both. Tests and mutation runs execute in CI. To observe red or green on a branch, with no
pull request, run `gh workflow run proofs.yml --ref BRANCH -f proof=tests -f tests="PATHS"`;
Landings that change fresh session checks require that whole-file proof; see
`docs/reference/prepush-gate.md`. Local test runs are blocked by default;
`AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true` explicitly opts in and adds touched tests
to the prepush gate; troubleshooting mode does not open them. CI runs the whole
suite, not `-m unit`.

## Release dance

Fast to dev, gate at main: a worktree branch that passes the prepush check is
rebased on `origin/dev` and lands at once with `git push origin HEAD:dev`. No pull
request, no merge queue. Green promotion checks let CI promote
the graded head to `main`, tag a release and publish versioned and `:release`
images. CI opens and merges promotion pull requests. An agent may open a pull
request into `main`, `master` or `v1` whenever needed, with no signal; merging
into them stays with CI. Red promotion checks hold the release while `dev`
keeps merging.

"Do the release dance" authorizes only publication of that release to PyPI:

1. Run `gh workflow run publish-pypi.yml --ref main`. The workflow builds the
   latest stable tag and refuses unless its tree matches `main`.
2. Verify the workflow succeeded, the package index serves that version and a
   clean install reports it. Record the run and observed version.

For branch and promotion check ownership, read
`docs/reference/delivery-tiers.md`.

## Ledger front end

`DESIGN.md` and `.impeccable/design.json` are the ledger front end's design record; their Named Rules and Don'ts are hard
constraints. Read both before editing anything under `scripts/swarm_ledger/static/` or `palette.css`, and use the
impeccable skill to shape and critique the change. `tests/swarm_ledger/test_design_system.py` enforces the record;
a test there that a change has to rewrite means the change is wrong, not the test.

## The Four Pillars

AgentiHooks is organized around four pillars. When working on this codebase, understand which pillar a change affects:

| Pillar | Core files | What it does |
|--------|-----------|-------------|
| **Identity** | `scripts/install.py`, `profiles/`, `settings.base.json`, `scripts/targets/` | Profile system, chaining, two-axis model, bundle merge, install targets |
| **Guardrails** | `hooks/secrets.py`, `hooks/context/retry_breaker.py`, `hooks/context/branch_guard.py`, `hooks/context/prod_lockdown.py`, `hooks/context/ci_manifesto.py`, `hooks/context/_strip.py`, `hooks/context/version_guard.py`, `hooks/context/claude_md_sanity.py` | Two-tier secrets, retry breaker, branch/PR gating, prod lockdown, CI manifesto signal parsing, shared command stripping, version guard, CLAUDE.md bloat guard |
| **Context Intelligence** | `hooks/context/preprocessor.py`, `hooks/connectors/`, `hooks/context/rules_refresh.py`, `hooks/context/conditions.py`, `hooks/context/tool_matcher.py`, `hooks/mcp/` (a module per category, `tools/` the category list, `providers/`, `prompts/`, `middleware/`) | Token compression, task recall, one-shot rule refresh to running sessions, bundle conditions and the tool matcher they share with enforcements, the shared MCP server (`docs/reference/mcp-server.md`) |
| **Fleet Command** | `hooks/context/broadcast.py`, `scripts/inbox/channel_send.py`, `hooks/mcp/channels.py`, CLI in `install.py`, `scripts/claude_quota_balancer.py`, `scripts/init_agent.py`, `hooks/context/account_sessions.py`, `hooks/context/quota_policy.py` | The session list and broadcasts through the inbox with channel-based targeting, Claude account load balancing and the quota handoff policy |

## Architecture

### Install targets

Three agent CLIs — `claude` (`~/.claude`), `codex` (`~/.codex`), `copilot`
(`~/.copilot`). `SUPPORTED_TARGETS` in `scripts/targets/__init__.py`; each
implements the `TargetAdapter` protocol in `scripts/targets/<name>_target.py`.
`scripts/install.py` is target-agnostic — profile resolution, settings merging
and MCP dict assembly stay there; anything touching a target-specific path or
schema goes through the adapter.

At hook runtime `hooks/targets/` decides how to talk back to whichever CLI
invoked the hook (`AGENTIHOOKS_TARGET`, set by the codex and copilot wrappers;
claude is the default). Branch on a **capability**, not a target name:
`buffers_single_envelope()`, `can_inject_context()`,
`allowed_permission_decisions()`, `supports_arg_mutation()`. An `is_codex()` /
`is_copilot()` check is only correct when the thing really is that CLI's format.

Adding a fourth target means one adapter plus, if its hook I/O differs from
Claude's, entries in `hooks/targets/`. `profiles/`, `hooks/mcp/` and the bundle
repo need no changes — if they do, the seam is broken.

Per-target reference: `docs/reference/CODEX-COMPAT.md`,
`docs/reference/COPILOT-COMPAT.md`.

### Entry points

- **`agentihooks` CLI** → `scripts/entry.py:main()` — runs `ledger` and `api` on their own code and hands the rest to `scripts/install.py:main()`, which installs hooks/settings/MCPs, manages profiles/bundles, broadcast CLI
- **Lifecycle hooks** → all 10 hook events point to `python -m hooks` → `hooks/hook_manager.py:main()` (codex wires 10, copilot 12 — the extras fold onto the same handlers)
- **StatusLine** → `hooks/statusline.py` — 2-3 line status bar (not a hook event)
- **MCP tools** → `hooks/mcp/` — one shared HTTP process registered as `agentihooks`; layout in `docs/reference/mcp-server.md`

### Hook dispatch

`hook_manager.py:main()` reads JSON from stdin, routes to `EVENT_HANDLERS[event_name](payload)`:

| Event | Handler | Key behavior |
|---|---|---|
| `SessionStart` | `on_session_start` | Register broadcast session, inject context, brain injection, MCP warning |
| `SessionEnd` | `on_session_end` | Deregister session, clear caches, log summary |
| `UserPromptSubmit` | `on_user_prompt_submit` | Secrets scan, CI-manifesto refresh |
| `PreToolUse` | `on_pre_tool_use` | Secrets scan, guardrails pipeline, brain refresh cadence, enforcements not yet told since start or compaction |
| `PostToolUse` | `on_post_tool_use` | Bash filter, file dedup, tool error recording |
| `Stop` / `SubagentStop` | `on_stop` | Memory auto-save, cost logging |

`BlockAction` is caught at `main()` top → stderr + exit 2 → Claude Code reads the block reason.

### Configuration

`hooks/config.py` auto-loads `~/.agentihooks/.env` + `~/.agentihooks/*.env` at import time. All feature flags are env vars.

### Settings installation

`scripts/install.py` reads the target's native base (`_base/settings.base.json` for claude, `config.base.toml` for codex, `settings.base.copilot.json` for copilot), substitutes `__PYTHON__`/`/app` placeholders, deep-merges the bundle-global, profile-chain and settings-profile layers found under that target's subdir (`.claude/`, `.codex/`, `.copilot/`), and hands the result to `adapter.write_settings(native)`. Each adapter receives a document already in its own format — nothing is translated between targets. `_native_layer_path()` and `_load_native_layer()` own discovery and JSON/TOML loading.

### Profile system

3-layer merge: agentihooks built-in → bundle global → profile-specific. Profiles chained with commas. Two-axis model: persona (rules/CLAUDE.md) independent from settings (permissions/MCP).

### Broadcast system + channels

A broadcast is one inbox message to every live session of this host, found in the session list (`active-sessions.json`, beside `BROADCAST_FILE`). Sessions register and close through hooks. `agentihooks broadcast`, `broadcast emit`, `channel publish`, the `channel_publish` tool and fleet timers send through `scripts/inbox/channel_send.py`; no hook injects broadcast text. Severity and TTL are named in the text. AI-assisted `emit` spawns sandboxed Haiku (Bash(agentihooks*) only).

**Channels:** A message can name a channel; the session list records the channels of each session. Subscriptions are env-driven via `AGENTIHOOKS_BASE_CHANNELS` (comma-separated). Default ships in `profiles/default/.claude/settings.overrides.json` `env` block as `"brain,amygdala"`. Layering: profile env → repo `.claude/settings.json` → repo `.claude/settings.local.json` → container ENV at launch (highest). Empty / unset → session only receives messages with no channel.

### Brain connector

The kernel's `brain` connector, enabled by the brain overlay, delivers the feed, project memory and hot arcs once at a session or subagent start and once at the start after compaction, within its payload cap. Prompts deliver nothing; counted refresh is off by default, and explicit refresh delivers changes. Without the connector a session is told nothing of the brain, and `BRAIN_*` reads of `hooks.config` answer off values. The fleet panel reads the age of the kept feed; source failures leave that snapshot unchanged.

### Claude account load balancing

Each subscription is an `AH_CC_TOKEN_<slug>`; a routed session keeps exactly one,
so the variable **name** identifies its account (never read the value out).
`agenti` (`cmd_claude`) picks the account with the fewest live sessions, counted
from `/proc` by `hooks/context/account_sessions.py`, among those with quota left
(none under 5% of its week). A hive worker instead runs to
`AGENTIHOOKS_HIVE_SESSION_CEILING` (`session_bands.worker_cap`), dropping to zero
only once its week is exhausted, read alike by the hub admission and the hive
spawn. Every Claude master runs on a stored claude ai login, never on a pool token
(`scripts/front_door_route.py`), and keeps the current slot until 98% of its week is
used. Workers stop on the account of a live master at 70% of the week left
(`scripts/routing/reservation.py`). No five hour window gates anything.
`hooks/context/quota_policy.py` is pure code
deciding HANDOFF / STOP / PUSH from the session's statusline quota and the
router cache; STOP is an alert injected at PreToolUse and never blocks a tool. `init-agent --handoff` runs
the handoff and marks the old session `handed_off`. Register the real agent PID
(`agent_pid()`), never `os.getppid()` — that is the hook's short-lived shell.
`AGENTIHOOKS_QUOTA_POOL=false` skips this whole router for the harness's bare login or API key.
An empty pool falls back to that bare login automatically and remembers it in `launch-preference.json`.
`AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC`/`_CX` replaces the harness binary for every pool, bare and native-default launch, ahead of all of this.
Docs: `docs/pillars/load-balancing.md` (see Launch toggles).

### Testing patterns

Tests mock Redis via `patch("hooks._redis.get_redis", return_value=None)`. Run tests and lint with the workspace venv binaries as shown under Commands.

`tests/conftest.py::_isolate_real_user_paths` is autouse and refuses to run if
any target's config home still resolves under the real `$HOME` — add a new
target's resolver there or its tests will write into the operator's live
install. Live-CLI smoke tests (`scripts/codex_smoke.sh`,
`scripts/copilot_smoke.sh`, `scripts/claude_slot_smoke.sh`) are not part of the pytest suite; they need the
respective CLI installed and authenticated, and assert only hook-attributable,
session-scoped evidence.

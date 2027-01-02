---
title: Configuration
nav_order: 2
parent: Reference
---

# Configuration Reference
{: .no_toc }

All environment variables recognized by AgentiHooks, grouped by integration. Variables with no default are required for their integration to function.

The generated `~/.agentihooks/.env` contains only AgentiHooks-owned runtime
settings. Harness settings stay in native client configuration, brain settings
stay in `~/.agentibrain/.env`, and integration credentials use
connector-specific companion environment files.

## Table of contents
{: .no_toc .text-delta }

1. TOC
{:toc}

---

## Install & Automation

These variables control how `agentihooks init` installs and configures Claude Code and Codex. Harness-specific variables apply only to their named client. They are read at install time, not at hook runtime.

| Variable | Default | Description |
|----------|---------|-------------|
| `CLAUDE_CODE_HOME_DIR` | `$HOME` | Home-directory root override. When set, agentihooks targets `$CLAUDE_CODE_HOME_DIR/.claude` for all install operations. Use when `$HOME` differs from where Claude Code stores its config (e.g. shared volumes). |
| `AGENTIHOOKS_CLAUDE_HOME` | `~/.claude` | Legacy: direct path to the `.claude` directory. `CLAUDE_CODE_HOME_DIR` takes priority if both are set. |
| `AGENTIHOOKS_PROFILE` | `default` | Profile to use when `--profile` is not passed on the command line. Controls which `CLAUDE.md`, settings overrides, and MCP category selection are applied. |
| `AGENTIHOOKS_MCP_FILE` | -- | Absolute path to an MCP JSON file. When set, `agentihooks init` automatically merges the servers from this file into user-scope config (`~/.claude.json`). The path is recorded in `state.json` so subsequent runs re-apply it. Useful for CI/Docker automation where a gateway MCP file is injected at container start. |

---

## Global

| Variable | Default | Description |
|----------|---------|-------------|
| `AGENTIHOOKS_HOME` | `~/.agentihooks` | Root directory for all runtime data: logs, memory, state. Set to a shared mount for Kubernetes deployments. |
| `MCP_CATEGORIES` | `all` | Comma-separated list of MCP tool categories to load. The values are listed under [Filtering categories](../mcp-tools/index.md#filtering-categories). |
| `ALLOWED_TOOLS` | -- | Legacy: comma-separated list of specific tool names. Takes precedence over category filtering after categories are loaded. |
| `ENABLE_TOOL_SEARCH` | `true` | Set in the `env` block of `settings.json`. Makes all MCP tools lazy-loaded on demand -- shown as "(loaded on-demand)" in `/context`. Eliminates approximately 79K token upfront cost from MCP tool schemas. |

---

## Experts

| Variable | Default | Description |
|----------|---------|-------------|
| `AGENTIHOOKS_EXPERT_EFFORT_MAX` | `high` | Expert effort ceiling and default for a start: `medium`, `high` or `xhigh`. Stored efforts are clamped for launches, resumes and handovers. Invalid values, including `max`, print a refusal and use `high`. |
| `AGENTIHOOKS_EXPERT_AGENT_CAP` | `2` | Open expert lineages per swarm, running and waiting together. A whole number from zero; zero refuses every start. Invalid values print a refusal and use two. Admission and the write are atomic; refusal names the occupied places. |

Controller, hub, hives and workstation read their environment. The Helm chart's
`experts.agentCap` and `experts.effortMax` pass these same variables to the
services and hive containers. `expert status` prints effective values, sources
and places taken. Each expert lineage takes one hard mission and ends on its
accepted proof or its expert's inability report.

## MCP Transport

The `agentihooks` MCP server is one process per machine that every session
reaches over HTTP. See [MCP Transport](../hooks/mcp-transport.md).

| Variable | Default | Description |
|----------|---------|-------------|
| `MCP_TRANSPORT` | `http` | HTTP only; `sse`, `streamable-http` and `streamable_http` are warned aliases. `stdio` and unknown values are refused; init migrates legacy client entries to HTTP. |
| `MCP_HOST` | `localhost` | Bind address for network transports, and the host written into the `~/.claude.json` url. The loopback bind is the only access boundary unless `AGENTIHOOKS_LOCAL_SECRET` is set. Spelled `localhost` rather than `127.0.0.1` deliberately: an enterprise policy was observed dropping a dotted-quad entry from the client's configured-server set outright. See [MCP Transport]({{ site.baseurl }}/hooks/mcp-transport/). |
| `MCP_SCHEME` | `http` | Scheme in the `~/.claude.json` url. The daemon serves plaintext, which is correct for a loopback bind; set `https` only when a TLS reverse proxy fronts it. |
| `AGENTIHOOKS_MCP_SUPERVISOR` | `auto` | Daemon supervisor: `systemd` where a user bus exists, `pidfile` otherwise. Force either to exercise both paths on one machine; `none` leaves the server to whoever runs the container; an unrecognised value warns on stderr and falls back to detection. Drive the daemon with `agentihooks mcp start\|stop\|restart\|status`. |
| `MCP_PORT` | `8642` | Bind port for network transports. |
| `AGENTIHOOKS_SERENA_ROUTER_PORT` | `8643` | Port of the Serena router. A client entry that names the router at `127.0.0.1:8643` or `localhost:8643` is written with this port. |
| `AGENTIHOOKS_LOCAL_SECRET` | -- | While set, the MCP server and the Serena router answer only a request that carries it in `x-local-server-secret`, on every route, and refuse any other with 403. The Claude and Codex entries send it as a reference to this variable; the Copilot entry holds the value, since Copilot expands no reference. Set it in an env file of the agentihooks folder, which the servers, the login shell and every launched session load; a client started without that environment sends nothing and is refused. A start, a command or a session launch stops while a listener outside the container holds a port of the two servers. Unset, no secret is asked or sent. A hive container that runs masters makes its own, see [Servers of a masters container]({{ site.baseurl }}/pillars/hives/#servers-of-a-masters-container). |
| `MCP_STREAMABLE_HTTP_PATH` | `/mcp` | HTTP endpoint path. |
| `MCP_STATELESS_HTTP` | `true` | Serve without protocol sessions, so a restart costs a client nothing. `false` opens one per client. |
| `AGENTIHOOKS_MCP_ASK_BEFORE_MUTATION` | unset | Mark `enforcement_clear` as potentially needing the user. Unset marks it in a person's own Claude Code session only, never for a named agent, swarm session or worker run; `true` marks it for every caller and `false` for none. Filtered clears skip the question inside the call. Neither condition tool carries the mark. |
| `AGENTIHOOKS_DOCTRINE_SAMPLER` | -- | What writes the brief of a doctrine search: `gateway` serves the `doctrine://brief` resource, `borrow_caller_model` the prompt `brief` for the calling client's own model. Unset or incomplete, neither is listed and a read of the address answers with the setting to set. |
| `AGENTIHOOKS_DOCTRINE_SAMPLER_URL` | -- | Base URL of the gateway's chat completions endpoint. |
| `AGENTIHOOKS_DOCTRINE_SAMPLER_MODEL` | -- | Model name the gateway is asked for. |
| `AGENTIHOOKS_DOCTRINE_SAMPLER_KEY_VARIABLE` | -- | Name of the variable that holds the gateway key, never the key itself. |
| `MCP_SESSION_ID_BANNER_ENABLED` | `true` | Inject the session's own id at SessionStart, so the agent can pass it to the tools that take a `session_id`: timers, stopwatches, crons, workflows and connectors. One process serves every session, so its environment cannot identify the caller. |
| `AGENTIHOOKS_MCP_TRANSPORT` | -- | Read by `agentihooks init` only, overriding `MCP_TRANSPORT` for that run. Use for a one-off install without editing `~/.agentihooks/.env`. |

---

## Logging

| Variable | Default | Description |
|----------|---------|-------------|
| `LOG_ENABLED` | `true` | Enable or disable hook logging entirely. |
| `CLAUDE_HOOK_LOG_FILE` | `~/.agentihooks/logs/hooks.log` | Hook event log file path. |
| `AGENT_LOG_FILE` | `~/.agentihooks/logs/agent.log` | Agent transcript log file path. |
| `AGENTIHOOKS_LOG_MAX_MB` | `20` | Size at which `hooks.log` and `async-hooks.log` rotate. |
| `LIFECYCLE_GC_ENABLED` | `true` | Workspace lifecycle: per-call claims, disk warning, session-triggered sweeps and the hourly `agentihooks-gc` scheduler cron. `false` removes the cron on the next install. |
| `AGENTIHOOKS_GC_INTERVAL_MIN` | `60` | Minimum minutes between session-triggered sweeps. |
| `AGENTIHOOKS_DISK_WARN_GB` | `100` | Free space on the `$HOME` disk below which tool calls are warned and a sweep starts. |
| `AGENTIHOOKS_LOG_BACKUPS` | `3` | Rotated copies kept per log (`.1` newest). `0` truncates instead. |
| `LOG_TRANSCRIPT` | `true` | Auto-log conversation transcript entries on each hook event. |
| `LOG_HOOKS_COMMANDS` | `false` | Enable verbose command output logging. |
| `LOG_USE_COLORS` | `true` | ANSI colors in log output. Set `false` for CloudWatch Logs. |

---

## Memory

| Variable | Default | Description |
|----------|---------|-------------|
| `MEMORY_AUTO_SAVE` | `true` | Auto-save session digest to memory store on `Stop` event. |
| `REDIS_URL` | -- | Names a Redis of an older release. The swarm keeps its keys in NATS records only, so a process that sets this, `AGENTIHOOKS_SWARM_REDIS_URL` or `AGENTIHOOKS_HIVE_REDIS_URL` without `AGENTIHOOKS_SWARM_STORE=records` is refused. Release 2.17.1581 is the last one that moves the keys. Hooks keep their state in files under the agentihooks home, most of it in `hook-state`, and memories in `agent_memories.jsonl`. |
| `REDIS_KEY_PREFIX` | `agenticore` | Prefix of the scheduler's keys and of the event relay's streams. |

---

## Token Control

Controls the Token Control Layer, which reduces context window consumption in agentic sessions. All features are individually disableable.

| Variable | Default | Description |
|----------|---------|-------------|
| `TOKEN_CONTROL_ENABLED` | `true` | Master switch. Set `false` to disable all token control features at once. |
| `TOKEN_MONITOR_ENABLED` | `true` | Enable the `statusLine` script (`hooks/statusline.py`) context window monitor. Outputs a 3-line status bar (line 1: fill %, model, cost; line 2: token counts, burn rate, cache ratio, git branch; line 3: active agentihooks profile, settings-profile, channels subscription list from `AGENTIHOOKS_BASE_CHANNELS`) plus a conditional 4th line for threshold warnings or native rate limits. `used_pct` is recomputed from `total_input_tokens / context_window_size * 100` to avoid stale payload values. |
| `TOKEN_WARN_PCT` | `60` | Fill percentage at which a warning banner is injected into Claude's context. Edge-triggered: fires only once per session per threshold level. |
| `TOKEN_CRITICAL_PCT` | `80` | Fill percentage at which a critical banner is injected. |
| `TOKEN_REDIS_TTL` | `3600` | Seconds the files with token metrics, the warning level and the context audit are kept after the last write. |
| `BASH_FILTER_ENABLED` | `true` | Truncate verbose bash command output before it enters the context window. |
| `BASH_FILTER_MAX_LINES` | `50` | Line limit for docker/kubectl output (keeps last N lines). |
| `BASH_FILTER_MAX_CHARS` | `5000` | Character cap for install/build output. Other output (cat, git diff, grep) is never trimmed. |
| `BASH_FILTER_TEST_MAX_FAILURES` | `10` | Maximum FAILED blocks to retain from test runner output. |
| `BASH_FILTER_GIT_MAX_COMMITS` | `20` | Maximum commits to retain from `git log` output. |
| `FILE_READ_CACHE_ENABLED` | `true` | Block redundant re-reads of unmodified files within a session. Files modified since last read are always allowed through (mtime guard). |
| `FILE_READ_CACHE_TTL` | `21600` | Seconds the reads of a session are kept after the last one (6 hours). A compaction clears them. |
| `CONTEXT_AUDIT_ENABLED` | `true` | Track cumulative byte output per tool type across the session. Emits an audit report on Stop when fill exceeds `CONTEXT_AUDIT_THRESHOLD_PCT`. |
| `CONTEXT_AUDIT_THRESHOLD_PCT` | `70` | Context fill % threshold for emitting the audit report on Stop. |

---

## CLAUDE.md Sanity Check

Guardrail that prevents agents from bloating `CLAUDE.md` and `CLAUDE.local.md` files past a configurable line limit. Runs on every `PreToolUse` event for `Write` and `Edit` tools. **Enabled by default.**

For `Write`: counts lines in the new content. For `Edit`: reads the current file from disk, simulates the replacement, and counts resulting lines. If the result exceeds the limit, the tool call is blocked (exit code `2`) with a message telling the agent the current/resulting line count and the cap.

| Variable | Default | Description |
|----------|---------|-------------|
| `AGENTIHOOKS_CLAUDE_MD_SANITY_CHECK` | `true` | Enable/disable the guardrail. Set `false` or `0` to allow unrestricted edits. |
| `AGENTIHOOKS_CLAUDE_MD_MAXLINES` | `200` | Maximum allowed lines in `CLAUDE.md` / `CLAUDE.local.md` files. |

An operator can raise the cap for the current session by including
`claude-md-max-lines=<number>` anywhere in a message he types, outside a pasted
block; an inbox message or a cron prompt raises nothing. The value cannot lower the
configured baseline, and the override clears when the session ends.

---

## Delivery Requirements

| Variable | Default | Description |
|----------|---------|-------------|
| `AGENTIHOOKS_CODEREVIEW_FILELIMIT` | `100` | Changed file cap of one pull request and of the merge queue. Never split a change into several pull requests: a delivery above the cap stays whole, the agent sends its measured count to the master, and a master decision recorded for the observed head and count admits it. The merge queue counts a pull request GitHub reports above the cap again, by comparing its head with current `dev`, and judges that count, which its refusal names. |

---

## Context Preprocessor (token compression)

> **Periodic rules / CLAUDE.md re-injection was removed on 2026-07-20.** Claude
> Code loads `~/.claude/CLAUDE.md`, the project `CLAUDE.md`, and every
> `~/.claude/rules/*.md` at position 0 for the whole session. Re-emitting those
> same bytes every N turns spent thousands of duplicate tokens per session and
> broke the prompt-cache prefix on each refresh, for a re-emphasis the
> [enforcements](../pillars/guardrails.md), told once at start and
> once after each compaction, already provide more cheaply. Live re-emphasis of *edited* rules still ships to running
> sessions via the one-shot `agentihooks refresh-rules` path.

The token-compression preprocessor survives — it still compresses injected
text and verbose tool output. The variables keep their historical
`CONTEXT_REFRESH_*` names for config back-compat; they no longer gate any
periodic re-injection.

| Variable | Default | Description |
|----------|---------|-------------|
| `CONTEXT_REFRESH_COMPRESSION` | `standard` | Compression level: `off`, `light`, `standard`, `aggressive`. See [Context Preprocessor](../hooks/context-preprocessor.md). |
| `CONTEXT_COMPRESSION_SCOPE` | `refresh` | `all` compresses all injections + tool output. `refresh` (default) is a **no-op** — it once scoped compression to the removed context-refresh payload; set `all` to get any compression. |
| `CONTEXT_REFRESH_ABBREV_FILE` | *(empty)* | Path to user-supplied abbreviation dictionary (JSON). Merged on top of built-in. |

---

## Broadcast System

| Variable | Default | Description |
|----------|---------|-------------|
| `BROADCAST_FILE` | `~/.agentihooks/broadcast.json` | Its folder holds the session list, `active-sessions.json`. No broadcast text is stored. |
| `AGENTIHOOKS_BASE_CHANNELS` | `""` (empty) | Comma-separated channel subscription floor. Default ships in `profiles/default/.claude/settings.overrides.json` env block as `"brain,amygdala"`. Layered: profile env → repo `.claude/settings.json` env → repo `.claude/settings.local.json` env → container launch ENV (highest). Empty / unset → session only receives global broadcasts (no `channel` field). Wildcard `*` subscribes to everything. Whitespace and duplicates are trimmed/deduped at parse time. Mid-session change requires a session restart. |

See [Broadcast System](../hooks/broadcast.md) for the commands and who gets a message.

---

## Enforcement System

| Variable | Default | Description |
|----------|---------|-------------|
| `ENFORCEMENT_INJECTION_ENABLED` | `true` | Enable SessionStart, first-delivery, and after-compaction enforcement injection. |
| `ENFORCEMENT_FILE` | `~/.agentihooks/enforcements.json` | Mutable global runtime enforcement store. |
| `ENFORCEMENT_DELIVERY_STATE_FILE` | `~/.agentihooks/enforcement_delivery_state.json` | Per-session IDs already told, matcher entries included, keyed by session and sub agent; cleared at each compaction and session end; a sub agent's IDs at its SubagentStop and with its parent's session end. A digest of each told text is kept apart, in `~/.agentihooks/hook-state/enforcement-digests/`, for seven days and past the session end, so a resumed Claude Code session is told only new or changed entries. |

---

## Conditions

| Variable | Default | Description |
|----------|---------|-------------|
| `CONDITIONS_ENABLED` | `true` | Run bundle and profile [conditions](../hooks/conditions.md) on PreToolUse and PostToolUse. |
| `CONDITIONS_TIMEOUT_SEC` | `10` | Per-condition timeout; the condition's process group is killed on expiry and the call proceeds, unless the condition [must answer](../hooks/conditions.md#a-guard-that-must-answer). |
| `CONDITIONS_MAX_PARALLEL` | `8` | Synchronous conditions run at once for one tool call. |
| `CONDITIONS_TRUSTED_OWNERS` | `""` | Extra git remote owners whose repositories' `.agentihooks/conditions/` may run (`*` = all). Repos without a remote and repos owned like the linked bundle are always trusted. |

---

## Sub Agent Limits

The `subagents` gate counts the sub agents a swarm agent launches and continues for its task and refuses the call
past a limit, in `deny` mode. The limits are read from the environment of the gate process, so set them in the
environment a swarm agent inherits. A value that is not a whole number falls back to its default.

| Variable | Default | Description |
|----------|---------|-------------|
| `AGENTIHOOKS_SUBAGENT_LAUNCHES` | `8` | `Agent` or `Task` launches per task, mandated recon scouters and owed review readers aside. |
| `AGENTIHOOKS_SUBAGENT_CONTINUATIONS` | `8` | `SendMessage` continuations per task, mandated reader and recon scouter continuations aside. |
| `AGENTIHOOKS_REVIEW_READERS` | `2` | Reader or critic launches per task: a launch whose `subagent_type` or `name` contains `reader` or `critic`, a still owed `standards-reader` or `spec-reader` aside. |

The counts live on the machine that ran the agent, below `~/.agentihooks/swarm/<swarm>/gates/subagents/counts/<task>/`,
and those of the CI rerun budget below `gates/reruns/counts/<commit>/`. The hive beat of that machine removes what
nobody reads again, once every five minutes: the counts of a task the ledger answers as done, two days after its last
spend, the rerun counts of a commit 30 days after its last spend, and the call files under `calls/` after an hour. A task
in any other state keeps its counts, also while the ledger does not answer.

---

## Account Load Balancing

See [Claude Account Load Balancing](../pillars/load-balancing.md).

| Variable | Default | Description |
|----------|---------|-------------|
| `AH_CC_TOKEN_<slug>` | — | One Claude subscription OAuth token per account; `agentihooks claude login <slug>` writes it from `claude setup-token` |
| `NO_COLOR` | — | Set to any value, even empty, turns off the coloured output of `agentihooks claude login`, `codex login` and `codex refresh` |
| `AH_CX_TOKEN_<slug>` | — | One Codex ChatGPT workspace access token per account; once any is set the default `codex login` account leaves the pool. `agentihooks codex login <slug>` writes it |
| `AGENTIHOOKS_AICODE_TOKEN_REFRESH` | `false` | `true` makes this machine the refresh authority: `agentihooks codex refresh` and the session-start kick run only here. `agentihooks codex login` sets it |
| `AGENTIHOOKS_AICODE_TOKEN_STORE` | `local` | Where the refresher reads and writes accounts: `local` (`~/.agentihooks/codex/<slug>/auth.json`, then the rc block, then OpenBao when configured) or `openbao` (the OpenBao secret only) |
| `AGENTIHOOKS_AICODE_TOKEN_REFRESH_DAYS` | `3` | Refresh an account whose access token has fewer days left |
| `AGENTIHOOKS_CODEX_READING_MAX_AGE_H` | `6` | Hours a Codex quota reading keeps setting the account's cap while its 7-day window has not reset |
| `AGENTIHOOKS_AICODE_TOKEN_REFRESH_INTERVAL_H` | `6` | Hours between the refreshes a session start kicks off |
| `OPENBAO_URL`, `OPENBAO_TOKEN` | — | OpenBao address and token for the KV v2 secrets at `AGENTIHOOKS_CODEX_CREDS_PATH` (written by `codex login` and the refresher) and `secret/agentihooks/claude-creds` (written by `claude login`), both read by `accounts env`. The scheduled operator terminal setup reads them only from `~/.agentihooks/.env` and its `*.env` companions (see [Operator terminal from a clean install](../pillars/swarm.md#operator-terminal-from-a-clean-install)) |
| `AGENTIHOOKS_MASTER_GOOGLE_MINTER_TOKEN` | — | Hub only: OpenBao token that mints and revokes each master launch's Google sign in token at `OPENBAO_URL`; without it the hub answers `not configured` |
| `AGENTIHOOKS_MASTER_GOOGLE_SOCKET` | — | Set inside a master session on a hive that declares `gws`: the socket of the holder that runs its `gws` commands. Never set it by hand |
| `AGENTIHOOKS_CODEX_CREDS_PATH` | `agentihooks/codex-creds` | KV v2 path on the `secret` mount holding every `AH_CX_TOKEN_<slug>` and `AH_CX_REFRESH_<slug>`, read by `accounts env` and written by `codex login` and `codex refresh` |
| `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`, `CLAUDE_CODE_USE_FOUNDRY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` | — | Offer a Claude `api` slot: a `CLAUDE_CODE_USE_*` platform flag, a foreign `ANTHROPIC_BASE_URL` with either credential, or `ANTHROPIC_API_KEY` alone. Token children never inherit them |
| `CODEX_API_KEY`, `OPENAI_API_KEY` | — | Either offers a Codex `api` slot (first set wins) |
| `AH_CX_API_BASE_URL`, `OPENAI_BASE_URL` | `https://api.openai.com/v1` | Base URL of the Codex api provider; must carry no user, password, query or fragment |
| `AH_ROUTE_API` | set by the router | Name-only marker on an api child; the process counts on account `api` and the quota policy skips it |
| `AGENTIHOOKS_ROUTE_ACCOUNT` | set by the router | Account a Claude token launch was routed to (`api` for the api side); a login or bare launch removes an inherited one |
| — | — | Api weights and caps are routing settings, not variables: `agentihooks balance set` (see [CLI Commands](cli-commands.md#agentihooks-balance)) |
| — | — | An account has no live session cap while its week holds 5% or more, and takes no new session below 5% of the week; its five hour window never bounds it. The next session goes to the eligible account with the fewest live sessions, ties to the soonest resetting week. |
| `AGENTIHOOKS_BUS_COUNTS` | unset | A file to which every program that opens the message servers, the hive service, the hub, the controller, a hook or a command, appends one JSON line every 15 seconds while it asks and one when it ends. A line has its process and program and, for each function that asked and each subject it asked about, the requests, the bytes received and the requests that were answered with an error or not at all. Unset counts nothing and leaves every connection as it is. The agents a hive starts count into its file too. |
| `AGENTIHOOKS_HIVE_LAN_URL` | — | Hive endpoint a machine on the cluster LAN reaches, such as `https://swarm-lan.example.internal:8770`. Read by `agentihooks hive invite --lan` on the inviting host |
| `AGENTIHOOKS_HIVE_LAN_LEDGER_URL` | — | Ledger address a machine on the cluster LAN reaches, such as `https://swarm-lan.example.internal:8765`. Read by `agentihooks hive invite --lan` on the inviting host |
| `AGENTIHOOKS_HIVE_RECONNECT_SECONDS` | `120` | Seconds without a successful heartbeat before the hive replaces both Redis clients and restarts its helpers. Also caps the delay between reconnect attempts. |
| `AGENTIHOOKS_HIVE_POD_IDENTITY` | `true` | Names the pod that acts for a hive by its host name when absent or explicitly enabled. Set `false`, `0`, `no` or an empty value to preserve whole hive behavior. The hub, the controller and every hive read it. While it is off none of them writes, sends or reads a pod name. The hive endpoint does not read it: it honours a pod name in any request. While it is on a starting pod also keeps a hive wide drain that a person or `hive remove` set. Every participant must run a release that supports pod identity, since an older one refuses an agent record that names a pod |
| `HIVE_MEMBERS` | `1` | How many pods a hive wants, set by its chart. Read only while `AGENTIHOOKS_HIVE_POD_IDENTITY` is on; a hive with fewer live pods for 10 minutes raises the `missing hive pod` finding |
| `AGENTIHOOKS_HIVE_SESSION_CEILING` | `12` | Most live sessions one Claude login account runs across every hive until its quota is exhausted. The hub's value holds for all of them: each hive takes it over with its next heartbeat or with the next task the hub admits to it, and hands it to the panes it opens |
| `AGENTIHOOKS_LAUNCH_UNTIL` | set by `init-agent` | Epoch milliseconds at which the launch gives up. A pane whose account slot request gets no answer asks again until then; the agent it starts never sees the variable |
| `QUOTA_POLICY_ENABLED` | `true` | Hand off or stop when a session reaches its weekly quota limit |
| `AGENTIHOOKS_HANDOFF_WEEK_PCT` | `98` | 7-day used % that triggers the quota policy. A lower value also moves the line at which masters leave their login slot, 98% used at most |
| `AGENTIHOOKS_HANDOFF_MIN_LEFT` | `20` | Week left % a handoff target needs |
| — | — | Every Claude master runs on a stored claude ai login, never on a pool token, and keeps the current slot until 98% of its week is used. Workers stop on the account of a live master at 70% of the week left. Neither rule has a variable (see [Master accounts and reserved headroom](../pillars/load-balancing.md#master-accounts-and-reserved-headroom)) |
| `AGENTIHOOKS_MASTER_LOGIN_ORDER` | — | Comma list of claude ai login emails. The first stored one is where a hive with no current slot starts, and the first entry is the primary login of the reserve; after that masters and `--route claude-ai` stay on the hive's current slot until 98% of its week is used and take the next number with room (see [Live sessions on a claude ai login](account-login.md#live-sessions-on-a-claude-ai-login)) |
| `AGENTIHOOKS_MASTER_LOGIN_SLOTS` | `5` | Number of stored claude ai login slots |
| `AGENTIHOOKS_CODEX_LOGIN_SLOTS` | `5` | Number of Codex login slots |
| `AGENTIHOOKS_LOGIN_CHROME_FOLDER` | the Chrome folder of the system | Folder in which the Chrome of this machine keeps its data, read by the sign in of a master login, such as `~/.config/google-chrome-hive`. A folder on a Windows drive is not read on Linux (see [The Chrome profile of a slot](account-login.md#the-chrome-profile-of-a-slot)) |
| `AGENTIHOOKS_PRIMARY_LOGIN_RESERVE_PCT` | `2` | 7-day left % on the first entry of `AGENTIHOOKS_MASTER_LOGIN_ORDER` at or under which nothing new places there (master login placement, worker token routing, controller admission; the claude-ai route only tries it last); a master already there gets a handoff directive |
| `QUOTA_USAGE_INJECTION_ENABLED` | `true` | Inject the [quota usage banner](../pillars/load-balancing.md#quota-usage-banner) when the week enters another band |
| `QUOTA_USAGE_STALE_SEC` | `300` | Age in seconds after which a quota reading is ignored by the banner and the quota policy |

---

## Pane Restore

Read by the pane shell and by [`agentihooks pane`](cli-commands.md#agentihooks-pane).

| Variable | Default | Description |
|----------|---------|-------------|
| `AGENTIHOOKS_PANE_RESTORE` | unset (on) | The first interactive bash of each herdr pane records its typed commands. After a herdr restart it runs the last one again when it had started an agent, or when it was still running and is on the list below. `false`, `0`, `no` or `off` switches that off. |
| `AGENTIHOOKS_PANE_RESTORE_AUTO` | `ssh,mosh,watch,tail,journalctl,htop,top,btop,k9s` | Comma separated starts of commands that are no agent and come back without a question after a restart. An entry may hold several words (`kubectl logs`); `*` approves every command; an empty value approves none. A command that started an agent needs no entry. |

---

## Hook Injection Budget

Claude hook context uses a shared event budget, independently of compression.
See [Hook Injection Budget](../hooks/injection-budget.md) for priority order,
examples, inbox exceptions and size diagnostics. Codex and Copilot retain their
own limits and arrival order.

| Variable | Default | Description |
|----------|---------|-------------|
| `HOOK_INJECTION_MAX_CHARS` | `9000` | Claude event budget in UTF-16 code units. Keep positive and below 10,000; zero or negative disables fitting and priority sorting. |

---

## Session Context

| Variable | Default | Description |
|----------|---------|-------------|
| `AGENTICORE_CORRELATION_ID` | -- | Correlation ID for distributed tracing. Injected into outgoing payloads. |
| `AGENTICORE_CLAUDE_SESSION_ID` | -- | Claude Code session ID override. |
| `AGENTICORE_AGENT` | `unknown` | Agent identifier tag. |
| `AGENT_NAME` | `Agent` | Agent display name for notifications and logs. |
| `CLAUDE_CODE_MAX_OUTPUT_TOKENS` | -- | Output token limit. Injected into session context if set. |

---

## GitHub CLI Config Pin

gh 2.x moves the operator's login: the gh 2.4.0 binary on the operator's
machine carries `autoMigrateConfigDir`, recorded in #3502. When
`XDG_CONFIG_HOME` is set, `GH_CONFIG_DIR` is unset and `$XDG_CONFIG_HOME/gh`
does not exist, gh renames `~/.config/gh` into `$XDG_CONFIG_HOME/gh` on its
next run. A proof, render or
launch that points `XDG_CONFIG_HOME` at a scratch folder then takes the login
with it, and every other session on the machine loses GitHub until the folder is
moved back. This happened twice on 15 October: once from a proof wrapper and
once from the Claude session it had already started
([#3502](https://github.com/the-cloud-clockwork/agentihooks/issues/3502), fixed by
[#3505](https://github.com/the-cloud-clockwork/agentihooks/pull/3505)).

AgentiHooks pins `GH_CONFIG_DIR` to the home gh folder whenever
`XDG_CONFIG_HOME` points away from the home default, so gh reads the operator's
login in place and never migrates it.

| Variable | Default | Description |
|----------|---------|-------------|
| `GH_CONFIG_DIR` | -- | Read by gh. AgentiHooks sets it to `$HOME/.config/gh` when `XDG_CONFIG_HOME` is set to anything other than `$HOME/.config` and `GH_CONFIG_DIR` is unset or empty. A value you set is kept. |
| `XDG_CONFIG_HOME` | -- | Decides whether the pin applies. Unset, or equal to `$HOME/.config`, leaves the environment unchanged. |
| `CLAUDE_ENV_FILE` | -- | Set by Claude Code for each session. When a hook pins `GH_CONFIG_DIR`, it appends `export GH_CONFIG_DIR=...` to this file once, so the agent's own shell commands inherit the pin. |

### Where the pin applies

| Process | How |
|---------|-----|
| Every `agentihooks` CLI command and every `scripts` module | Importing the `scripts` package pins its own environment and every child it starts. |
| Every hook | The hook process pins its environment after loading `~/.agentihooks/.env` and `~/.agentihooks/*.env`, which may set `XDG_CONFIG_HOME`. |
| A Claude session's shell | The hook writes the pin to `CLAUDE_ENV_FILE`, which covers a session that was not started by an AgentiHooks launcher. The line is written once; an existing copy is left alone. |
| Agents opened by `init-agent`, including swarm spawns and handoffs | The launcher script runs the same check in shell before it starts Claude or Codex. |

The pin never stops a hook. If `CLAUDE_ENV_FILE` cannot be read, decoded or
written, the hook continues without it.

### Isolated proofs you write

A wrapper that sets `XDG_CONFIG_HOME` and runs commands outside AgentiHooks must
pin gh itself, in every shell and session it starts. The engineer role carries
this rule.

```bash
export XDG_CONFIG_HOME="$SCRATCH/config"
export XDG_STATE_HOME="$SCRATCH/state"
export XDG_DATA_HOME="$SCRATCH/data"
export GH_CONFIG_DIR="$HOME/.config/gh"
```

The same check the launcher writes, for a script that may or may not be isolated:

```bash
if [ -n "${XDG_CONFIG_HOME:-}" ] && [ "$XDG_CONFIG_HOME" != "$HOME/.config" ]; then
  export GH_CONFIG_DIR="${GH_CONFIG_DIR:-$HOME/.config/gh}"
fi
```

### Limits

- A session started before the pin shipped keeps its old environment. A long
  lived isolated session runs gh too, for example for pull request status, so it
  needs the pin as much as a new command does. Restart it.
- The pin only fills an unset value. A `GH_CONFIG_DIR` pointing elsewhere is
  used as given.
- An `XDG_CONFIG_HOME` of `$HOME/.config/`, with a trailing slash, is pinned by
  the launcher's shell check, which compares text, and left alone by hooks and
  the CLI, which compare paths. Both outcomes keep the login in place.

### Troubleshooting

Every agent reports gh as logged out at once:

1. Check whether the home folder is gone: `test -d ~/.config/gh && echo present || echo missing`.
2. Look for a moved copy anywhere under your home folder:
   `find ~ -maxdepth 8 -type d -name gh -not -path "$HOME/.config/gh"`.
   Isolated proofs usually put their config folder under `~/scratchpad`. The moved `gh`
   folder keeps its original modification time; its new parent `config` folder
   carries the time of the move.
3. Confirm nothing has recreated the home folder, `test ! -e ~/.config/gh && echo free`,
   since `mv` would otherwise nest the login inside it. Move it back with
   `mv <found folder> ~/.config/gh`, then confirm with
   `gh api user --jq .login`. List the folder rather than reading its files: it
   holds the login token.
4. The scratch folder that held the moved copy names the proof or session that
   set `XDG_CONFIG_HOME`. Add the pin to that wrapper and restart any session it
   started, which still carries the unpinned environment.

---

## Email / SMTP

| Variable | Default | Description |
|----------|---------|-------------|
| `SMTP_SERVER` | -- | SMTP server hostname. |
| `SMTP_PORT` | `25` | SMTP port. |
| `SMTP_SERVER_IP` | -- | Optional fallback IP for the SMTP server. |
| `SMTP_USER` | -- | SMTP username (authenticated mode only). |
| `SMTP_PASS` | -- | SMTP password (authenticated mode only). |
| `SENDER_EMAIL` | -- | From address for all outgoing email. |

---

## Storage (S3)

| Variable | Default | Description |
|----------|---------|-------------|
| `STORAGE_URL` | -- | S3 URL or endpoint (e.g., `s3://my-bucket`). |
| `IS_EVALUATION` | `false` | Evaluation mode -- skips actual upload. |

---

## Database

### DynamoDB

| Variable | Default | Description |
|----------|---------|-------------|
| `DYNAMODB_TABLE_NAME` | -- | DynamoDB table name. |
| `DYNAMODB_PARTITION_KEY` | `session_id` | Partition key attribute name. |
| `DYNAMODB_SORT_KEY` | -- | Sort key attribute name. Omit for tables with no sort key. |
| `DYNAMODB_ENDPOINT_URL` | -- | Custom DynamoDB endpoint (for DynamoDB Local in testing). |
| `IS_EVALUATION` | `false` | Evaluation mode -- skips actual write. |

### PostgreSQL

| Variable | Default | Description |
|----------|---------|-------------|
| `POSTGRES_HOST` | -- | Database host. |
| `POSTGRES_NAME` | -- | Database name. |
| `POSTGRES_USERNAME` | -- | Username. |
| `POSTGRES_PASSWORD` | -- | Password. |
| `POSTGRES_PORT` | `5432` | Port. |
| `POSTGRES_TABLE` | -- | Default table name. |
| `IS_EVALUATION` | `false` | Evaluation mode -- skips actual write. |

---

## Compute (Lambda)

| Variable | Default | Description |
|----------|---------|-------------|
| `LAMBDA_FUNCTION_NAME` | -- | Lambda function ARN or name. |
| `LAMBDA_INVOCATION_TYPE` | `RequestResponse` | Default invocation type. `RequestResponse` (sync) or `Event` (async). |
| `IS_EVALUATION` | `false` | Evaluation mode -- skips actual invocation. |

---

## AWS (Config reader)

| Variable | Default | Description |
|----------|---------|-------------|
| `AWS_CONFIG_FILE` | `~/.aws/config` | Path to AWS config file. |

---

## Evaluation mode

`IS_EVALUATION=true` is a shared flag recognized by storage, database, and compute integrations. When set, tools skip their actual external calls and return a simulated success response. Useful for testing agent logic without side effects.

| Variable | Integrations affected |
|----------|-----------------------|
| `IS_EVALUATION` | S3, DynamoDB, PostgreSQL, Lambda |

---

## Master Inbox Intent Grouping

See [Intent grouping](../pillars/swarm.md#intent-grouping). Read by every process that hands out a swarm's master inbox pool.

| Variable | Default | Description |
|----------|---------|-------------|
| `MASTER_INBOX_CLASSIFIER_WITH_FALLBACKS` | `on` | `1`, `true`, `yes` or `on` keep grouping on; any other value turns it off and the pool deals items round robin |
| `MASTER_INBOX_CLASSIFIER_TIMEOUT_S` | `3` | Seconds one pool pass waits for its intent verdicts before unanswered items go round robin |

---

## Swarm Tick

See [The tick](../pillars/swarm.md#the-tick) and [Tick report](tick-report.md). Each tick pass reads
`AGENTIHOOKS_TICK_STAGE` from the environment of the process that runs `agentihooks swarm tick`, so set it in
`~/.agentihooks/.env` on the machine whose scheduler ticks. `AGENTIHOOKS_TICK_CADENCE` is validated by
`scripts.tick.engine.cadence_s`, which every pass reads: `resting` uses it to decide which slow lane steps rest,
and the step starvation step floors every step's alarm window to it, critical and wide lanes included.

| Variable | Default | Description |
|----------|---------|-------------|
| `AGENTIHOOKS_AUTOSCALER_STATUS` | unset | The cluster autoscaler status ConfigMap the `autoscaler alert` slow lane step reads, as `namespace/name`, such as `kube-system/cluster-autoscaler-oci-status`. Each pass counts each node group's failed scale ups in a row in the swarm Redis and raises one `autoscaler` ledger alert to the masters on two in a row, a timed out scale up or more launched instances past the join budget, then closes it once every group recovered. The step reads the ConfigMap with the controller pod's service account, which needs get on it. Unset reads nothing; a failed read returns one action line and changes nothing |
| `AGENTIHOOKS_TICK_CADENCE` | `1` | The slow lane cadence in whole minutes, `1` to `5`. `scripts.tick.engine.cadence_s` refuses a value that is not a whole number, is below one, or breaks a guard: from six minutes the delivery guard and heartbeat limit, from eight the stale watcher as well; the lease TTL check does not depend on the cadence. It does not change when a pass starts or how long it runs: a pass runs until it finishes and the next starts after it ends, with no fixed interval and no fixed total limit; the host holder stops only a pass that made no progress for 540 seconds. It changes only how far `resting` and the step starvation step's alarm windows stretch past a pass |
| `AGENTIHOOKS_SCHEDULER_UNIT` | unset | Set to `1` only by the `agentihooks-scheduler.service` user unit. A supervisor that sees it marks its runtime folder so `ensure_running` starts the unit instead of a child, and drains a supervisor started outside the unit. Never set it by hand; see [The scheduler runs in its own user unit](../pillars/swarm.md#the-scheduler-runs-in-its-own-user-unit) |
| `AGENTIHOOKS_TICK_HOOK_READS` | `observe` | What a live site hook's read of a pass box key its site does not declare does: `observe` logs a warning and the read answers, `enforce` raises `UndeclaredHookRead`, `off` checks nothing. Stripped and lowercased; an unknown value observes. Read each time a pass builds its site hooks; see [Site hook reads](tick-engine-steps.md#site-hook-reads) |
| `AGENTIHOOKS_TICK_PROFILE_STEPS` | unset | Comma separated engine step names, as the tick step catalogue prints them, such as `master scale,reap`. `scripts.swarm.timing.within` measures the threads of each listed step, not the work beside it, and writes one `swarm_tick_step_profile` JSON line to standard error per run, with its wall time, pass id and top 10 functions by cumulative and by own time, each with its callers. Unset or empty profiles nothing. Profiling slows the listed steps, so empty it once the lines are read; see [Profile a step](tick-engine-steps.md#profile-a-step) |
| `AGENTIHOOKS_TICK_STAGE` | `S1` | Rollout stage whose round target holds new spawns at two or more outlier rounds of the last ten: `S1` 384, `S2` 240, `S3` 120, `S4` 100 seconds (the golden pass duration, `scripts.tick.engine.GOLDEN_PASS_S`), matched exactly, so `s2` is refused. Any other value makes `update_pass_budget` raise `KeyError` inside the tick pass, before the observe group runs |

Set the stage by adding or editing one `AGENTIHOOKS_TICK_STAGE=S2` line in `~/.agentihooks/.env`; keep a single line
per key. Check a cadence from the repository root with the workspace Python:

```bash
AGENTIHOOKS_TICK_CADENCE=2 ~/dev/tcc-ecosystem/.venv/bin/python -c 'from scripts.tick.engine import cadence_s; print(cadence_s())'   # 120.0
```

---

## Swarm Lane Settings

These are stored with the swarm, not read from the environment. The operator, a master or the slave of the front door sets them with
`agentihooks swarm <slug> set lane-weights=60,20,20`; see [Swarm lanes](../pillars/swarm.md#swarm-lanes).

| Setting | Default | Description |
|----------|---------|-------------|
| `lane-weights` | `60,20,20` | The shares of swarm lanes 1, 2 and 3 in the worker agents: three whole numbers from 0 to 100 that add up to 100, with lane 1 above 0. Read on every pass; a change stops no agent |
| `lane-1-intent`, `lane-2-intent`, `lane-3-intent` | unset | One line of text saying what the lane is for. An empty value clears it |

A task or a phase carries its lane as `swarm_lane`, `1`, `2` or `3`; without a value it is lane 1.

---

## Agent Class Settings

These are stored with the swarm, not read from the environment. The operator, a master or the slave of the front door
sets them with `agentihooks swarm <slug> set class.<name>.<setting>=<value>`, and `agentihooks swarm <slug> classes`
prints one line per class with what is set and what a start of it runs with now. An empty value clears a setting. A
change counts for the next start of a seat; running agents stay.

The class of an agent is its seat for a master and a slave, else the class its profile declares, else the name of its
lane. A class with no setting of its own takes the settings of the class of its lane.

| Setting | Default | Description |
|----------|---------|-------------|
| `class.<name>.hives` | `any` | `any` or a comma list of hive names. For `master` it is the swarm's `master-hives`. A seat of any other class is offered to no other hive and waits when none of them has room. For `slave` it has no effect: a slave runs beside its master |
| `class.<name>.login` | `pool`; `master` is `slots` | `pool` starts on a pool account. `slots` starts on a stored claude ai login as a master does, never on a pool token: from the current slot, then the next one with quota left, and waiting while none has any. `slot:<N>` starts from slot N. A slot with no login on this machine is refused. `master` takes only `slots`, and a slave always runs on the login of its master |
| `class.<name>.remote` | `off`; `master` is `on` | `on` starts the agent with Remote Control under its kind, number and seat, such as `expert 0530 · expert-20 · my-swarm`. It needs a login slot. It cannot be set for a slave |

The hub orders a class on a login slot only on a hive whose release says it starts one, with a claude ai login that has
quota left there, and the seat waits otherwise. An agent already ordered on a pool account keeps it when it resumes. A
worker on the account of a slot keeps its own week line: only the account of a live master closes to workers at 70
percent.

---

## Swarm Grafana Alerts

See [Grafana bottleneck alerts](grafana-bottleneck-alerts.md). The swarm tick reads alert state through the gateway with these; no listener, token or secret path of its own.

| Variable | Default | Description |
|----------|---------|-------------|
| `MCP_KEY_GATEWAY` | — | LiteLLM gateway key; its LiteLLM unit must reach the `grafana` MCP server. Unset → the tick reads no alerts |
| `LANGFUSE_MCP_URL` | — | Gateway MCP endpoint, shared with the Langfuse summary pass. Unset → the tick reads no alerts |

---

## Instructions register engine

The [instructions register engine](instruction-register-engine.md) reads gateway
settings on each adapter call.

| Variable | Default | Description |
|----------|---------|-------------|
| `AGENTIHOOKS_INSTRUCTION_REGISTER_URL` | Built in gateway | HTTPS API base; HTTP also accepts loopback or cluster Service hosts ending in `.svc` or `.svc.cluster.local` |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_KEY` | Empty | Gateway bearer key, passed only by environment reference; workstation launchers and shells read it from OpenBao `k8s/gateway-tools` field `LITELLM_KEY` when unset |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_EMBED_MODEL` | `instruction-register-embedding` | Embedding route, which supplies dimension reduction; the default route accepts its alias or its known upstream model identity |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_EMBED_DIMENSION` | `256` | Expected embedding dimension; reindex after changing it or the model |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_RERANK_MODEL` | `instruction-register-rerank` | Chat route for relevance scoring |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_JUDGE_MODEL` | `instruction-register-judge` | Chat route returning a keep or replace verdict per candidate index as strict JSON |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_RELEVANCE_FLOOR` | `0.5` | Lowest reranker score a candidate needs to reach the judge; must be finite |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_SIMILARITY_FLOOR` | `0.7` | Lowest cosine to the new instruction a stored one needs to reach the reranker and the judge; must be finite |

---

## Brain Connector

Every variable in this section is owned by Agentibrain and stored in
~/.agentibrain/.env. AgentiHooks consumes the allowlisted values without
duplicating them into its own environment file.

| Variable | Default | Description |
|----------|---------|-------------|
| `BRAIN_ENABLED` | `true` when `BRAIN_URL` is set, else `false` | Enable the brain connector, which tells a session the brain feed and gives a swarm task its recall at start. The legacy default also flips to `true` when `~/.agentihooks/brain-feed/` holds `.md` files. An explicit value always wins. |
| `AGENTIBRAIN_HOME` | `~/.agentibrain` | The brain's own config directory. Its `.env` is the source for every `BRAIN_*` and brain credential setting consumed by AgentiHooks. Database and provider credentials are not adopted into the hook process. |
| `BRAIN_URL` | discovered from `$AGENTIBRAIN_HOME/.env` | Base URL of brain-api. Setting it moves the connector off the filesystem onto HTTP and turns the reader and writer on by default. |
| `BRAIN_HTTP_TOKEN` | falls back to `KB_ROUTER_TOKEN` | Bearer token for brain-api. Without it every read and every marker POST answers 401. |
| `BRAIN_WRITER_ENABLED` | `true` when `BRAIN_URL` is set, else `false` | POST `@lesson` / `@signal` / `@decision` / `@milestone` markers to `{BRAIN_URL}/marker` on session Stop. |
| `BRAIN_WRITER_OUTBOX` | `~/.agentihooks/brain-outbox` | Local buffer for markers that could not be POSTed. Drains on the next session Stop after brain-api is reachable. |
| `BRAIN_SOURCE_TYPE` | `file` | Legacy fallback backend used only when `BRAIN_URL` is unset. |
| `BRAIN_SOURCE_PATH` | `~/.agentihooks/brain-feed` | Directory containing fallback brain `.md` files (YAML frontmatter + markdown body). |
| `BRAIN_CHANNEL` | `brain` | Channel under which older versions stored the feed; a refresh takes those messages out. Nothing is published to it. |
| `BRAIN_PAYLOAD_MAX_BYTES` | `1536` | Size limit of the task recall as a session is shown it. |

---

## Manifestos

Manifestos load from the package layer (`profiles/package/manifestos/`, shipped with agentihooks), then the linked root, shared and user bundles; a later file with the same stem replaces an earlier one. With no bundle linked the package manifestos come first, followed by any manifestos found in the legacy home folders. See [Bundles](../bundles.md).

| Variable | Default | Description |
|----------|---------|-------------|
| `CI_MANIFESTO_ENABLED` | `true` | `false` in a chain profile's settings `env` renders no manifestos, package ones included. |
| `AGENTIHOOKS_SKIP_MANIFESTO` | unset | Comma separated manifesto names, with or without `.md`, left out of every layer. |
| `MANIFESTOS_DIR` | unset | Folder that replaces the bundle manifesto folders. The package layer still loads first. |
| `CI_MANIFESTO_PATH` | unset | Single file that replaces the bundle manifesto folders. The package layer still loads first; a package manifesto of the same stem is replaced. |

---


## Guardrails

| Variable | Default | Description |
|----------|---------|-------------|
| `AGENTIHOOKS_SECRETS_MODE` | `standard` | Secrets scanning mode: `off`, `warn`, `standard`, `strict`. |
| `RETRY_BREAKER_ENABLED` | `true` | Enable the retry circuit breaker guardrail. |
| `RETRY_BREAKER_MAX` | `5` | Soft limit -- warn after this many identical failures. |
| `RETRY_BREAKER_HARD_MAX` | `10` | Hard limit -- block after this many identical failures. |
| `RETRY_BREAKER_TTL` | `300` | Seconds before a failure fingerprint expires from the counter. |
| `CONTROLS_BYPASS_ENABLED` | `true` | Enable the controls toggle (bypass mode). Operator phrase `disable controls` lifts branch, non-protected PR, hotfix and non-main force-push gates session-wide. Agents open a PR into `main`, `master` or `v1` whenever needed, with no signal; merging into them stays with CI; PyPI publication still requires `release dance`. See [Guardrail 9](/docs/pillars/guardrails/#guardrail-9-controls-toggle-bypass-mode). |
| `KUBECTL_MUTATION_GUARD_ENABLED` | `true` | HARD-FLOOR live-patching guard. PreToolUse Bash hook that blocks `kubectl exec`/`cp` writes, `kubectl edit`/`patch`/`set`/`scale`/`rollout-restart`/`annotate`/`label`/`drain`/`debug`/`create -f`/`apply -f`/`autoscale`, `helm install`/`upgrade`/`rollback` outside CI, `argocd app sync --local`, SSH-edit, `scp` INTO host, and `docker exec` writes. Does NOT honor bypass mode, hotfix signals, or release-gate signals — code is the source of truth. A Python or shell program started through `kubectl exec` in a pod of the swarm's services (namespace `agentihooks-swarm` or `agentihooks`, or no namespace and a pod named `agentihooks-swarm-…`) is logged and still runs: one `observe` row of gate `service-pod-program` in `~/.agentihooks/swarm/<slug>/gates/log.jsonl` names the pod and the allowed way, a separate pod or job with its own memory limit. See CI Manifesto §3.5 and `rules/code-is-source.md`. |
| `AGENTIHOOKS_SERENA` | `true` | Serena edit guard. PreToolUse hook that blocks a built-in or shell rewrite of Python in a linked worktree, routing it to Serena's symbol tools instead. `false` turns the whole guard off for that session or machine: every edit is let through and no Serena directive is injected; unset or any other value keeps it on. Deleting a whole Python file stays open in the session's own checkout and is refused in any other. See [Guardrail 10](/docs/pillars/guardrails/#guardrail-10-serena-edit-guard), Development Manifesto §7 and `rules/code-intelligence.md`. |

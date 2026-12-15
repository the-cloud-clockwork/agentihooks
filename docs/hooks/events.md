---
title: Events
nav_order: 2
parent: Hook System
---

# Hook Events
{: .no_toc }

AgentiHooks registers shared lifecycle handlers for Claude Code and Codex. The examples below use the Claude Code event contract; see the [Codex reference](../reference/CODEX-COMPAT.md) for registration and delivery differences. **StatusLine** is not a hook event -- it is a native Claude Code setting (`"statusLine"` key in `settings.json`) handled by a separate script (`hooks/statusline.py`).

## Table of contents
{: .no_toc .text-delta }

1. TOC
{:toc}

---

## Exit code semantics

| Exit code | Meaning |
|-----------|---------|
| `0` | Allow -- Claude Code proceeds normally |
| `2` | Block -- Claude Code cancels the action and displays the hook's **stderr** as a warning |

> **Note:** `BlockAction` exceptions print to **stderr** (not stdout). This ensures Claude Code displays the block reason cleanly rather than showing "No stderr output".

---

## SessionStart

**When:** A new Claude Code session begins.

**Payload fields:**

| Field | Type | Description |
|-------|------|-------------|
| `session_id` | string | Unique session identifier |

**Handler actions:**

1. Creates `/tmp/<session_id>/` as the session working directory
2. Injects a context message into Claude's context window with session awareness
3. Logs output token limit awareness if `CLAUDE_CODE_MAX_OUTPUT_TOKENS` is set
4. If `MCP_HYGIENE_ENABLED=true`: injects a reminder to disable unused MCP servers via `/mcp` to reduce per-turn token overhead
5. If `BROADCAST_ENABLED=true`: registers session in active-sessions.json and delivers any pending one-shot broadcasts
6. If `ENFORCEMENT_INJECTION_ENABLED=true`: injects every effective bundle, profile, runtime, and project-local enforcement once, marks those IDs seen for the session, and leaves the tool call counter unchanged; a compact start first clears the session's told IDs, so every enforcement is told once more even when no PreCompact fired. SubagentStart tells a sub agent every enforcement once, its told IDs keyed by the parent session and the agent id

---

## SessionEnd

**When:** The session ends normally (not via Stop).

**Payload fields:**

| Field | Type | Description |
|-------|------|-------------|
| `session_id` | string | Session identifier |
| `transcript_path` | string | Path to the session transcript JSONL file |

**Handler actions:**

1. Parses the transcript to extract metrics (`num_turns`, `duration_ms`)
2. Logs all transcript entries to the hooks log
3. If `FILE_READ_CACHE_ENABLED=true`: clears the file read cache for this session from Redis
4. If `BROADCAST_ENABLED=true`: deregisters session from active-sessions.json
5. Cleans up the `/tmp/<session_id>/` directory

---

## UserPromptSubmit

**When:** The user submits a prompt (before Claude processes it).

**Payload fields:**

| Field | Type | Description |
|-------|------|-------------|
| `session_id` | string | Session identifier |
| `prompt` | string | The user's raw prompt text |

**Handler actions:**

1. Scans the prompt for secrets and credentials using regex patterns
2. If secrets are detected: injects a warning into the context (does **not** block -- warnings only at this stage)
3. If `BRAIN_ENABLED=true`: counter-gated refresh of brain content (hot arcs, signals, operator intent) into the recent window, deduped by content hash
4. If `BROADCAST_ENABLED=true`: checks for undelivered [broadcasts](broadcast.md) and injects them as banners. Delivery is channel-filtered against the session's `AGENTIHOOKS_BASE_CHANNELS` env list — global broadcasts (no `channel` field) reach everyone; channel-tagged broadcasts only reach subscribed sessions. Critical+persistent broadcasts are injected on every turn; info broadcasts are delivered once per session.
5. Injects any enforcement ID this running session has not seen, then marks it seen so the next tool call cannot duplicate the first delivery

> **Removed 2026-07-20:** periodic re-injection of `rules/*.md` and `CLAUDE.md` every N turns. Claude Code already loads both at position 0 for the whole session, so re-emitting them verbatim was duplicate token spend. Live re-emphasis now comes from the brain drumbeat (above) and the [enforcements](../pillars/guardrails.md), told once at start and once after each compaction; the one-shot `agentihooks refresh-rules` path still pushes edited rules to running sessions on demand.

---

## PreToolUse

**When:** Before any tool executes. This is the primary security gate.

**Payload fields:**

| Field | Type | Description |
|-------|------|-------------|
| `session_id` | string | Session identifier |
| `tool_name` | string | Name of the tool about to run |
| `tool_input` | object | Tool input parameters |
| `transcript_path` | string | Path to transcript |
| `agent_id` | string | Optional. The calling subagent's identifier, present when the tool call is made inside a subagent; `session_id` then still names the parent session |

**Handler actions:**

0. **[Conditions](conditions.md)** -- runs every `pre-*` condition matching the tool; a deny blocks, a rewrite replaces the input that every later step judges
1. Logs the transcript entry
2. **Secret scanning** -- scans `tool_input` for credentials; exits with code `2` (block) if found
3. **File read deduplication** -- if `FILE_READ_CACHE_ENABLED=true` and `tool_name == "Read"`: checks whether the requested lines were already read by the same reader and the file is unmodified (by mtime). If so, exits with code `2` and tells Claude to use the content already in context. The cache keeps one record per reader: under `session_id` in the main session and under `session_id/agent_id` when the payload carries `agent_id`. Sibling subagents of one session and their parent therefore never refuse each other's reads, while a subagent re-reading lines it already read itself is still refused
4. **CLAUDE.md sanity check** -- if `AGENTIHOOKS_CLAUDE_MD_SANITY_CHECK=true` (default) and `tool_name` is `Write` or `Edit` targeting a `CLAUDE.md` or `CLAUDE.local.md` file: simulates the resulting file and exits with code `2` if it would exceed `AGENTIHOOKS_CLAUDE_MD_MAXLINES` (default `200`). Prevents agents from bloating critical config files
5. **Tool memory injection** -- looks up past errors for this tool and injects them as context so the agent can avoid repeating mistakes
6. **Version guard** -- if `tool_name` is `Write` or `Edit` targeting a version-managed manifest (`pyproject.toml`, `package.json`, etc.): blocks version field modifications (version bumping must go through the release workflow)
7. If `BROADCAST_ENABLED=true` and `BROADCAST_CRITICAL_ON_PRETOOL=true`: checks for critical+persistent [broadcasts](broadcast.md) and injects them via `additionalContext` JSON. Same channel-filter as UserPromptSubmit — channel-tagged broadcasts only reach sessions whose `AGENTIHOOKS_BASE_CHANNELS` includes that channel. This ensures the agent sees critical messages before every tool call, not just at the start of each turn.
8. Injects every newly discovered broadcast and enforcement once regardless of normal cadence or severity, then applies normal critical-broadcast rules. An enforcement never repeats on a tool call count: after its first delivery it returns only once after a compaction, and a matcher enforcement only on its first matching call since the session start or the last compaction. Inside a sub agent the told IDs are keyed by session and agent id. An ID is marked told only when its whole banner is in the context that went out, so a banner the context budget shortened or left out is told on the next call. Codex claims these on PostToolUse because its PreToolUse protocol has no context channel.

**Exit codes used:**

- `0` -- tool is safe to run
- `2` -- secret detected **or** redundant file read blocked; action blocked with explanation

---

## PostToolUse

**When:** After a tool completes (success or failure).

**Payload fields:**

| Field | Type | Description |
|-------|------|-------------|
| `session_id` | string | Session identifier |
| `tool_name` | string | Name of the tool that ran |
| `transcript_path` | string | Path to transcript |
| `tool_output` | string | Tool's stdout |
| `tool_error` | string | Tool's stderr (empty on success) |
| `agent_id` | string | Optional. The calling subagent's identifier, present when the tool call is made inside a subagent; `session_id` then still names the parent session |

**Handler actions:**

0. **[Conditions](conditions.md)** -- runs every `post-*` condition matching the tool; on Claude Code their output replacement and block ride the event's single JSON envelope
1. Logs the transcript entry
2. If `BASH_FILTER_ENABLED=true` and `tool_name == "Bash"`: detects verbose output categories (docker logs, kubectl, git log, test runners, build tools) and truncates to configured limits before it accumulates in the context window. Filtered output is re-emitted via `additionalContext` so Claude still sees the relevant portion
3. If `FILE_READ_CACHE_ENABLED=true` and `tool_name == "Read"`: records the file path, the lines delivered and its current mtime in the session cache (Redis or memory) so future re-reads can be detected. The record lands under the same reader scope the PreToolUse check reads: `session_id` in the main session, `session_id/agent_id` inside a subagent
4. If `tool_error` is non-empty: records the error pattern to the tool memory file (`~/.agenticore_tool_memory.ndjson`) for future injection
5. On targets without PreToolUse context injection, emits any enforcement due for the completed tool call
6. On Codex, emits and claims newly discovered broadcasts and enforcements that could not be injected before the tool call

---

## Stop

**When:** The agent stops (task complete or unrecoverable error). This is the most active handler.

**Payload fields:**

| Field | Type | Description |
|-------|------|-------------|
| `session_id` | string | Session identifier |
| `transcript_path` | string | Path to transcript |

**Handler actions:**

1. Parses transcript to extract metrics (`num_turns`, `duration_ms`)
2. Scans transcript for MCP errors that `PostToolUse` may have missed
3. If errors found and email is configured (`SMTP_SERVER`): sends an error notification email
4. Logs all transcript entries
5. If `MEMORY_AUTO_SAVE=true`: saves a session digest to the memory store

---

## SubagentStop

**When:** A subagent (spawned agent) stops.

**Payload fields:**

| Field | Type | Description |
|-------|------|-------------|
| `session_id` | string | The parent session's identifier |
| `agent_id` | string | The subagent's identifier |
| `agent_transcript_path` | string | Path to subagent transcript |

**Handler actions:**

1. Logs the subagent's transcript entries to the hooks log
2. Clears the subagent's live helper record, which SubagentStart wrote under the parent session; while a record lives, for at most one hour, the push stop gate does not demand a commit for uncommitted changes
3. Forgets the enforcement IDs the subagent was told, keyed by the parent session and the agent id; SessionEnd forgets the session's own and every one of its subagents'

---

## StatusLine (native setting, not a hook event)

**StatusLine is not a hook event.** It is configured as a native Claude Code setting in `settings.json`:

```json
"statusLine": {
  "type": "command",
  "command": "cd /app && python3 -m hooks.statusline"
}
```

Claude Code pipes a JSON payload to `hooks/statusline.py` on every turn. The script reads the payload and prints 2-3 lines to stdout that appear in the terminal status bar.

**Payload fields:**

| Field | Type | Description |
|-------|------|-------------|
| `session_id` | string | Session identifier |
| `context_window` | object | `{context_window_size, total_input_tokens, used_percentage, current_usage, ...}` |
| `model` | object | `{display_name, ...}` -- active model |
| `cost` | object | `{total_cost_usd, total_duration_ms, total_api_duration_ms, total_lines_added, total_lines_removed}` |
| `worktree` | object | Active worktree info (name, path) -- if in a worktree |
| `vim` | object | Vim mode info (`{mode}`) -- if vim keybindings are active |

**Output (printed to stdout):**

Line 1 -- context fill bar, model, cost, duration:
```
########## 54% | claude-sonnet-4-6 | $0.0231 | 12s
```

Line 2 -- token counts, burn rate, lines changed, cache ratio, git branch:
```
ctx: 540K/1M | burn: 23K/turn | +12-3 | cache: 67% | main
```

Line 3 -- active agentihooks profile, settings-profile overlay, the overlays rendered into the session's home (the `overlays` its render stamp records, else `none`), channel subscription list (read from `AGENTIHOOKS_BASE_CHANNELS` env via `hooks.config.BASE_CHANNELS`). A profile launch through `select-profile` subscribes to the brain channel when the brain overlay is rendered into its home, for Claude and Codex alike:
```
agentihooks: engineer  settings:engineer  overlay:brain  channels:brain,amygdala
```

Line 4 (conditional) -- threshold warning if fill % crosses `TOKEN_WARN_PCT` or `TOKEN_CRITICAL_PCT` or native rate limits:
```
CONTEXT 61% -- consider /compact soon
```

**Key implementation detail:** `used_pct` is recomputed from `total_input_tokens / context_window_size * 100` rather than using the payload's `used_percentage` field, which can carry stale values from the previous session's final state.

**Threshold warnings** are **edge-triggered**: each level fires at most once per session (tracked in Redis at `agenticore:token_warn:{session_id}`). When Redis is unavailable, warnings fire every time the threshold is exceeded.

**Burn rate** is computed as the delta in `total_input_tokens` vs the previous turn's value stored in Redis at `agenticore:tokens:{session_id}`. When Redis is unavailable, burn rate is omitted.

Configure via [`TOKEN_CONTROL_ENABLED`, `TOKEN_MONITOR_ENABLED`, `TOKEN_WARN_PCT`, `TOKEN_CRITICAL_PCT`](../reference/configuration/#token-control).

---

## Notification

**When:** Claude Code sends a notification (e.g., requesting user attention).

**Payload fields:** varies -- the entire notification data object.

**Handler actions:**

1. Logs the notification event and payload

---

## PreCompact

**When:** Claude Code is about to compact the context window.

**Payload fields:**

| Field | Type | Description |
|-------|------|-------------|
| `session_id` | string | Session identifier |

**Handler actions:**

1. Logs a pre-compaction event marker
2. Clears the session's enforcement delivery state and matcher counts, so every enforcement is told once more on the compact start or the next prompt or tool call, and a matcher enforcement on its next matching call

---

## PermissionRequest

**When:** Claude Code requests permission for an action that requires user approval.

**Payload fields:**

| Field | Type | Description |
|-------|------|-------------|
| `tool_name` | string | Tool requesting permission |
| _(other fields)_ | varies | Permission metadata |

**Handler actions:**

1. Logs the permission request and tool name

---

## Token Control Layer

`PreToolUse`, `PostToolUse`, `SessionStart`, `SessionEnd`, and the native **StatusLine** script work together to reduce context window consumption:

```mermaid
sequenceDiagram
    participant Agent
    participant SessionStart
    participant StatusLine as StatusLine<br/>(native setting)
    participant PreToolUse
    participant PostToolUse
    participant SessionEnd
    participant Redis

    SessionStart->>Agent: MCP hygiene reminder
    loop Each turn
        StatusLine->>Redis: read prev used tokens
        StatusLine->>Agent: emit 2-line status bar (fill%, burn rate, cost, git)
        StatusLine->>Agent: inject warning line (first threshold crossing only)
        Agent->>PreToolUse: about to Read file.py
        PreToolUse->>Redis: was file.py read + unmodified?
        Redis-->>PreToolUse: yes -> BlockAction (exit 2 via stderr)
        PreToolUse-->>Agent: "already in context, use it"
        Agent->>PostToolUse: Bash docker logs ... output
        PostToolUse->>Agent: re-emit truncated output via additionalContext
        PostToolUse->>Redis: mark file.py as read (mtime stored)
    end
    SessionEnd->>Redis: delete file_cache + file_mtime keys
```

Configure via the [Token Control](../reference/configuration/#token-control) environment variables.

---

## Tool memory learning

`PreToolUse` and `PostToolUse` work together to implement cross-session error learning:

```mermaid
sequenceDiagram
    participant Agent
    participant PreToolUse
    participant ToolMemory as Tool Memory<br/>(.ndjson)
    participant PostToolUse

    Agent->>PreToolUse: about to call tool X
    PreToolUse->>ToolMemory: look up past errors for tool X
    ToolMemory-->>PreToolUse: last N error patterns
    PreToolUse-->>Agent: inject error patterns as context
    Agent->>PostToolUse: tool X returned error Y
    PostToolUse->>ToolMemory: record error Y for tool X
```

Configure via:

| Variable | Default | Description |
|----------|---------|-------------|
| `AGENTICORE_TOOL_MEMORY_PATH` | `~/.agenticore_tool_memory.ndjson` | Memory file path |
| `AGENTICORE_TOOL_MEMORY_MAX` | `100` | Maximum stored entries |
| `AGENTICORE_TOOL_MEMORY_SHOW` | `5` | Maximum selected entries per PreToolUse, each limited to 160 characters |

Tool memory is fitted last within the [hook injection budget](injection-budget.md).

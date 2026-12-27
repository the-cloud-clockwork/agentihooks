---
title: "Broadcast Channels + Brain Adapter"
parent: The Four Pillars
nav_order: 6
---

# Broadcast Channels + Brain Adapter
{: .no_toc }

Channels target Claude Code and Codex sessions that share the broadcast store. Claude settings examples below use its native `env` hierarchy; configure Codex using its [native settings](../reference/CODEX-COMPAT.md).

> The broadcast system talks to every session. Channels let you whisper to the right ones. Together, they turn a fleet of isolated sessions into a coordinated nervous system.

## Table of contents
{: .no_toc .text-delta }

1. TOC
{:toc}

---

## The problem

The broadcast system is a megaphone — every session hears every message. That's perfect for incidents and deploy freezes. But a fleet doing real work needs **selective delivery**:

- Your infrastructure agent doesn't need hot arcs about frontend design patterns.
- Your coding agent doesn't need amygdala alarms about database replication lag.

Channels solve this.

---

## Channels

### How channels work

A channel is a named topic. Messages published to a channel only reach sessions that have subscribed to it. Global broadcasts (no channel) still reach everyone — full backward compatibility.

```
                ┌──────────── channel: "brain" ──────────────┐
                │                                             │
                │  ┌─────────┐    ┌─────────┐                │
                │  │ Session A│    │ Session B│  (subscribed)  │
                │  │ brain ✓  │    │ brain ✓  │                │
                │  └─────────┘    └─────────┘                │
                │                                             │
                │  ┌─────────┐                                │
                │  │ Session C│  (not subscribed → skipped)   │
                │  │ ops ✓    │                                │
                │  └─────────┘                                │
                └─────────────────────────────────────────────┘

                ┌──────────── global (no channel) ───────────┐
                │                                             │
                │  All sessions receive. Always.              │
                └─────────────────────────────────────────────┘
```

### Subscribing

Sessions subscribe to channels via the **`AGENTIHOOKS_BASE_CHANNELS`** env var (comma-separated). The value is read once at `hooks.config` import time and shared between the broadcast filter and the statusline display.

**Layering** (lowest precedence → highest, Claude Code's native settings.json `env` block merge):

1. **Profile default** — `profiles/<name>/.claude/settings.overrides.json` `env` block. The `default` profile ships `"AGENTIHOOKS_BASE_CHANNELS": "brain,amygdala"`. Rendered into `~/.claude/settings.json` by `agentihooks init`.
2. **Per-repo override** — `<repo>/.claude/settings.json` `env` block (committed).
3. **Per-repo local override** — `<repo>/.claude/settings.local.json` `env` block (gitignored, operator-private).
4. **Container launch ENV** — `docker run -e AGENTIHOOKS_BASE_CHANNELS=...` or K8s `env:` block. Wins over everything because it's set before the hook subprocess starts.

```json
// example: <repo>/.claude/settings.local.json
{
  "env": {
    "AGENTIHOOKS_BASE_CHANNELS": "brain,amygdala,deploy"
  }
}
```

**Special values:**
- empty / unset → only receive global broadcasts (messages with no `channel` field)
- `*` → wildcard, receive everything on every channel
- whitespace and duplicates are trimmed/deduped at parse time

Mid-session changes require a session restart — same constraint as `agentihooks refresh-rules`.

### Publishing

Publish to a channel via CLI:

```bash
agentihooks channel publish brain "Hot arcs updated: 3 active" -s info -t 1h
agentihooks channel publish ops-alerts "DB replica lag > 5s" -s alert -t 30m
agentihooks channel publish deploy "Deploy freeze until 3am" -s critical -t 4h
```

The command sends one inbox message to each live session on this host that listens to the channel. The two ways below still write the broadcast file.

Or via MCP tool from inside a session:

```
agent → channel_publish(channel="brain", message="...", severity="info")
```

Or programmatically from any script or daemon:

```python
from hooks.context.broadcast import create_broadcast

create_broadcast(
    message="Hot arcs updated",
    severity="info",
    channel="brain",
    ttl_seconds=3600,
)
```

### Delivery mechanics

Channel filtering is a **read-time filter** — messages are stored once in `broadcast.json`, and each session filters at delivery time based on its subscriptions. No per-session copies. The existing severity tiers apply within channels:

| Severity | Delivery | Channel behavior |
|----------|----------|-----------------|
| `critical` | Every turn + every tool call | Only to subscribed sessions |
| `alert` | Every user turn | Only to subscribed sessions |
| `info` | Once per session | Only to subscribed sessions |

Global broadcasts (no `channel` field) bypass the filter entirely — they reach all sessions regardless of subscriptions. This preserves the existing broadcast behavior as a fleet-wide PA system.

### MCP tools

| Tool | Purpose |
|------|---------|
| `channel_publish(channel, message, severity, ttl)` | Publish to a channel |
| `channel_list()` | List active channels with message counts |
| `channel_subscribe(channel)` | Removed — subscriptions are operator-configured via the `AGENTIHOOKS_BASE_CHANNELS` env var (see [Subscribing](#subscribing) above), not via runtime tool calls. |
| `channel_unsubscribe(channel)` | Removed — same reason. Edit the env var in `settings.json` / `settings.local.json` and restart the session. |

---

## Brain adapter

The brain adapter reads the brain feed and keeps it on disk for the project memory pack. It publishes nothing: no session is given the feed. Agents read it with the `brain_feed` tool of the brain.

### Source interface

The adapter uses a pluggable source interface:

```python
class BrainSource:
    def fetch(self) -> list[BrainEntry]: ...

class FileBrainSource(BrainSource):
    """Reads markdown files from a directory."""

# Future:
class McpBrainSource(BrainSource):
    """Fetches from an MCP tool or API."""
```

The foundation ships with `FileBrainSource`. It reads from a configurable directory — point it at your vault via NFS mount, symlink, or direct path. The interface is designed so swapping to an API-backed source later is a one-module change.

### Brain file format

Markdown files with YAML frontmatter in the brain directory:

```markdown
---
id: hot-arcs-2026-04-10
title: Active Hot Arcs
priority: 10
ttl: 3600
severity: info
---

## Currently Active

| Arc | Heat | Status |
|-----|------|--------|
| LiteLLM MCP Overhaul | 9.2 | shipping |
| Brain MVP | 8.7 | block-1 |
| Overlay System | 7.5 | shipped |
```

| Field | Required | Default | Purpose |
|-------|----------|---------|---------|
| `id` | No | filename stem | Dedup key |
| `title` | No | filename stem | Display name in injection |
| `priority` | No | 5 | Sort order (higher = first) |
| `ttl` | No | 3600 | Seconds until the message expires |
| `severity` | No | info | Severity tier |

### Refresh mechanism

The adapter reads the source again at each `SessionStart` and on every `BRAIN_REFRESH_TOOL_CALLS`th tool call (default: 20), and offers the project memory pack when it changed. Feed messages an older version left in the broadcast file are taken out at the same time. An unavailable source leaves the kept feed as it is.

### Configuration

```bash
# ~/.agentihooks/.env
BRAIN_URL=http://127.0.0.1:8103          # brain-api; setting it defaults the next two on
BRAIN_HTTP_TOKEN=                        # falls back to KB_ROUTER_TOKEN
BRAIN_ENABLED=true                       # master switch (default: true with BRAIN_URL, else false)
BRAIN_WRITER_ENABLED=true                # marker write-back (same default rule)
BRAIN_SOURCE_TYPE=file                   # filesystem fallback, ignored while BRAIN_URL is set
BRAIN_SOURCE_PATH=~/.agentihooks/brain-feed # fallback directory to read from
BRAIN_HOT_ARCS_TOP_N=10                 # hot arcs in the project memory pack
BRAIN_PAYLOAD_MAX_BYTES=1536            # size limit of the project memory pack and of the task recall
BRAIN_REFRESH_TOOL_CALLS=20             # re-read source every N tool calls
```

### MCP tools

| Tool | Purpose |
|------|---------|
| `brain_refresh()` | Read the source again now. An older name for `connector_refresh("brain")` |
| `brain_status()` | Return source type, entry count, content hash, refresh cadence, and warnings. An older name for `connector_status("brain")` |

---

## Putting it together: the nervous system

```
brain-api /feed
    ↓ HttpBrainSource (preferred)
brain_adapter.py
    ↓ keeps the feed on disk
project memory pack
    ↓ inject_context()
Agent sees the memory of its project, and asks the brain tools for the rest
```

The brain-keeper daemon maintains the vault and feed. `FileBrainSource` remains an offline fallback when `BRAIN_URL` is unset.

The amygdala (emergency broadcast) publishes directly to a channel like `"amygdala"` at `critical` severity — every subscribed session gets the alarm on every tool call. Non-subscribed sessions are insulated.

### Example: antoncore as test bunny

To subscribe a single repo to the `brain` channel beyond the operator's default subscription:

```json
// antoncore/.claude/settings.local.json
{
  "env": {
    "AGENTIHOOKS_BASE_CHANNELS": "brain,amygdala,deploy"
  }
}
```

Any agent launched in the antoncore working directory inherits this list (Claude Code merges it on top of the user-global `~/.claude/settings.json`). Agents launched in repos without the override see only the profile-level default. The `settings.local.json` form is gitignored — use `settings.json` instead if the team should share the override.

---

## Design decisions

**Why channels on broadcast, not a separate system?**

The broadcast system already solves delivery: per-turn injection, severity tiers, TTL, expiry, dedup. Adding a `channel` field and a read-time filter gives us targeted delivery without duplicating infrastructure. One state file, one delivery path, one set of hooks.

**Why read-time filtering instead of write-time routing?**

Messages are written once, read many times. A session's subscriptions can change without touching the message store. No session-specific message copies to manage. The tradeoff is that every session scans every message — but with a 50-message cap and JSON parsing, this is sub-millisecond.

**Why a tool-call counter for brain refresh instead of file watchers?**

Hooks run in a subprocess that exits after each event. Autonomous runs may execute many tools without another user prompt, so the persistent tool-call counter keeps refreshes moving on the active path.

**Why is the brain adapter disabled by default?**

Not every AgentiHooks user has a brain. The adapter defaults on when `BRAIN_URL` resolves or a legacy feed directory contains content; an explicit `BRAIN_ENABLED` value always wins.

---

*See also: [Fleet Command](fleet-command.md) for the global broadcast system that channels extend.*

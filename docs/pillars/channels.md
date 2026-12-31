---
title: "Broadcast Channels + Brain Connector"
parent: The Four Pillars
nav_order: 6
---

# Broadcast Channels + Brain Connector
{: .no_toc }

Channels target the live Claude Code and Codex sessions of this host. Claude settings examples below use its native `env` hierarchy; configure Codex using its [native settings](../reference/CODEX-COMPAT.md).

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

Sessions subscribe to channels via the **`AGENTIHOOKS_BASE_CHANNELS`** env var (comma-separated). The value is read once at `hooks.config` import time; the session list records it when the session registers, and the statusline shows it.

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
- empty / unset → only receive messages that name no channel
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

Or via MCP tool from inside a session:

```
agent → channel_publish(channel="brain", message="...", severity="info")
```

Or at a time, with `agentihooks timer`, `stopwatch` or `cron` and the target `--fleet`, which reaches every live session.

### Delivery mechanics

Each way sends one inbox message to every live session on this host that listens to the channel, found in the session list, which holds the channels of each session. A session sees it once, at its next tool call. `alert` and `critical` are named at the start of the text, and a TTL adds the time the message ends. Sub agents and worker runs get none, and neither does the sender, except the owner of a timer.

A message with no channel reaches every live session on the host. When nobody listens, the command and the tool say so and send nothing.

### MCP tools

| Tool | Purpose |
|------|---------|
| `channel_publish(channel, message, severity, ttl_seconds)` | Send to the inbox of every session that listens |
| `channel_subscribe(channel)` | Removed — subscriptions are operator-configured via the `AGENTIHOOKS_BASE_CHANNELS` env var (see [Subscribing](#subscribing) above), not via runtime tool calls. |
| `channel_unsubscribe(channel)` | Removed — same reason. Edit the env var in `settings.json` / `settings.local.json` and restart the session. |

---

## The brain

The brain publishes to no channel. A home that names the [brain connector](../reference/connectors.md#the-brain) is told the feed and the memory of its project at each start; every agent can read them with the `brain_feed` and `kb_search` tools of the brain.

Without `BRAIN_URL` the connector reads a folder of files.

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
| `title` | No | filename stem | Name of the entry as a session reads it |
| `priority` | No | 5 | Sort order (higher = first) |
| `ttl` | No | 3600 | How long the kept entry is still told while the brain is away |
| `severity` | No | info | `critical` marks the entry as an alert |

### Configuration

```bash
# ~/.agentibrain/.env, or the environment
BRAIN_URL=http://127.0.0.1:8103          # brain-api; setting it defaults the next two on
BRAIN_HTTP_TOKEN=                        # falls back to KB_ROUTER_TOKEN
BRAIN_ENABLED=true                       # master switch (default: true with BRAIN_URL, else false)
BRAIN_WRITER_ENABLED=true                # marker write-back (same default rule)
BRAIN_SOURCE_TYPE=file                   # filesystem fallback, ignored while BRAIN_URL is set
BRAIN_SOURCE_PATH=~/.agentihooks/brain-feed # fallback directory to read from
BRAIN_PAYLOAD_MAX_BYTES=1536            # size limit of an entry and of the task recall
```

---

## Putting it together: the nervous system

```
brain-api /feed
    ↓ brain connector, at the start of a session
session of a home that names it, and the kept feed on disk
    ↓
fleet panel
    shows the age of the feed

Agent asks the brain tools, for its project or the fleet
```

The brain-keeper daemon maintains the vault and feed. The connector reads a feed folder when `BRAIN_URL` is unset.

The `"amygdala"` channel carries what somebody publishes to it, and only subscribed sessions get it. The brain's own emergency signal is told to no session; an agent reads it with the brain tools.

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

**Why do channels live in the session list?**

A sender reads the channels of each live session from the session list and sends one inbox message to those that listen. The list is written when a session starts, so a send needs no message store of its own and no hook reads one.

**Why does no tool call read the brain feed?**

A session is told the feed at its start, so a tool call would wait for a read it does not need. The fleet panel takes the age of the feed from the last start on the machine and marks it stale after an hour without one.

**Why is the brain off by default?**

Not every AgentiHooks user has a brain. Without the brain package it is off. With it, the brain defaults on when `BRAIN_URL` resolves or a legacy feed directory contains content; an explicit `BRAIN_ENABLED` value always wins.

---

*See also: [Fleet Command](fleet-command.md) for the global broadcast system that channels extend.*

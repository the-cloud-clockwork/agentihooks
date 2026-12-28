---
title: Broadcast System
nav_order: 4
parent: Hook System
permalink: /docs/hooks/broadcast/
---

# Broadcast System
{: .no_toc }

A broadcast is one inbox message to every live session on this host. No hook injects broadcast text.

## Table of contents
{: .no_toc .text-delta }

1. TOC
{:toc}

---

## Overview

`agentihooks broadcast` reads the session list, finds the live sessions and sends each of them one inbox message. A session reads it at its next tool call, the way it reads any other inbox message, and gets it once. The command prints whom it reached. Sessions on other hosts are not reached, and the command says so.

Messages to agents have one entry point, the inbox. The earlier delivery, a text file that hooks injected into every session, is gone with its settings, its `--list` and `--clear` flags, the `channel list` command and the `channel_list`, `channel_acknowledge` and `channel_clear` tools. A `broadcast.json` an older install left reaches no session; a forced install removes it.

---

## Quick Start

```bash
# Tell every live session on this host
agentihooks broadcast "SonarQube is down"

# Name the severity and the time it ends in the text
agentihooks broadcast -s alert -t 8h "Deploy freeze until 06:00. No pushes to any branch."
agentihooks broadcast -s critical -t 15m "Production incident. Do not deploy."

# Natural language: Haiku picks the severity and the TTL
agentihooks broadcast emit "we have a prod incident, all agents should halt any deployments"

# Only the sessions that listen to a channel
agentihooks channel publish deploy "Staging deploy starting" -s info -t 1h
```

---

## Who gets a message

| Session | What it gets |
|---|---|
| A live session with a name | The message under its name |
| A live session without a name | The message under its session id |
| The session that sends | No copy |
| A sub agent | Nothing: it reads no inbox |
| A worker run | Nothing: it is shown no inbox |
| A session on another host | Nothing: the session list is this host's |

A send that stops half way names the sessions it reached and those it did not. When the inbox store does not answer, the message is queued and sent once it does.

---

## Severity and TTL

| Flag | Effect |
|---|---|
| `-s info` (default) | The text as written |
| `-s alert`, `-s critical` | The text starts with `[ALERT]` or `[CRITICAL]` |
| `-t 15m`, `-t 8h`, seconds | The text ends with the time the message is valid until |

Nothing repeats a message and nothing takes one back: an inbox message is read once and closed by its reader.

---

## Senders

| Sender | Reaches |
|---|---|
| `agentihooks broadcast TEXT` | Every live session on this host |
| `agentihooks broadcast emit TEXT` | The same, after Haiku read severity and TTL out of the text |
| `agentihooks channel publish CHANNEL TEXT` | The live sessions that listen to the channel |
| `channel_publish` MCP tool | The same, from inside a session |
| Timers, stopwatches and crons that target the fleet | Every live session, the owner too |

A channel whose name starts with `masters.` is refused: master seats post there with `agentihooks swarm SLUG masters-channel say`.

---

## Channel Subscriptions

A message published to a channel reaches only the sessions that listen to it. A message without a channel reaches every live session.

The channels a session listens to come from the `AGENTIHOOKS_BASE_CHANNELS` environment variable, a comma separated list read when the session registers. The session list keeps them, so a sender finds who listens. A session registered by an older build has no channels recorded; a channel message names it as not reached until it registers again.

### Layering (lowest precedence → highest)

Claude Code merges the `env` block across its settings files and hands the result to every hook process:

1. **Profile default**: the `env` block of the profile's `settings.overrides.json`, rendered into `~/.claude/settings.json` by `agentihooks init`.
2. **Per repo**: the `env` block of `<repo>/.claude/settings.json`.
3. **Per repo, local**: the `env` block of `<repo>/.claude/settings.local.json`.
4. **Container launch**: `docker run -e AGENTIHOOKS_BASE_CHANNELS=...` or a Kubernetes `env:` block.

```json
{
  "env": {
    "AGENTIHOOKS_BASE_CHANNELS": "brain,deploy,ops-alerts"
  }
}
```

### Special values

- empty or unset: the session gets only messages without a channel
- `*`: the session listens to every channel
- whitespace and duplicates are dropped when the list is read

A changed list takes effect when the session registers again, at its next start.

---

## Active Session Tracking

On `SessionStart` the hook writes the session into `active-sessions.json`, beside the path `BROADCAST_FILE` names: its id, process, folder, model, account, name and channels. On `SessionEnd` it marks the session closed. A session whose process is gone is marked dead at the next read, and a record older than a day is dropped. Inbox addressing and account counts read the same list.

```bash
agentihooks status
```

---

## Configuration

| Variable | Default | Description |
|---|---|---|
| `BROADCAST_ENABLED` | `true` | Off, `agentihooks status` reports no sessions. Sessions register and get inbox messages either way. |
| `BROADCAST_FILE` | `~/.agentihooks/broadcast.json` | Its folder holds the session list, `active-sessions.json`. |
| `AGENTIHOOKS_BASE_CHANNELS` | profile default | The channels a session listens to. |

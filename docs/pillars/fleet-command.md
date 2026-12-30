---
title: "Pillar 4: Fleet Command"
nav_order: 4
parent: The Four Pillars
permalink: /docs/pillars/fleet-command/
---

# Pillar 4: Fleet Command
{: .no_toc }

**One message to every live session on this host.**

A broadcast is one inbox message to each live session. No hook injects broadcast text.

## Table of contents
{: .no_toc .text-delta }

1. TOC
{:toc}

---

## The Broadcast Flow

```bash
agentihooks broadcast -s critical "Production incident. Do not deploy."
```

The command reads the session list, finds the live sessions of this host and sends each one inbox message. A session reads it at its next tool call and gets it once. The command prints whom it reached and says that sessions on other hosts are not reached.

```mermaid
flowchart LR
    CLI["agentihooks broadcast"] --> LIST["session list"]
    LIST --> INBOX["one inbox message per live session"]
    INBOX --> S1["session 1"]
    INBOX --> S2["session 2"]
    INBOX --> SN["session N"]
```

A session with a name gets the message under its name, one without under its session id. The sender, a sub agent and a worker run get none.

---

## Channel Filtering

A message published to a channel reaches only the sessions that listen to it. A session listens to the channels in its `AGENTIHOOKS_BASE_CHANNELS` environment variable, a comma separated list; `*` listens to every channel, and an empty list hears only messages without a channel. See [Broadcast System, Channel Subscriptions](../hooks/broadcast.md#channel-subscriptions) for the layering.

```bash
agentihooks channel publish deploy "Staging deploy starting" -s info -t 1h
```

---

## Severity and TTL

`-s alert` and `-s critical` put `[ALERT]` or `[CRITICAL]` in front of the text. `-t 15m`, `-t 8h` or a number of seconds ends the text with the time the message is valid until. Nothing repeats a message and nothing takes one back.

---

## CLI Usage

```bash
agentihooks broadcast "SonarQube is down"
agentihooks broadcast -s alert -t 8h "Deploy freeze until 06:00. No pushes to any branch."
agentihooks broadcast -s critical -t 15m "STOP ALL WRITES"
agentihooks broadcast emit "deploy freeze for the next 2 hours, critical"
```

`broadcast emit` hands the text to Claude Haiku, which picks the severity and the TTL and runs `agentihooks broadcast`.

---

## Session Registry

The session list is `active-sessions.json`, beside the path `BROADCAST_FILE` names. `SessionStart` writes the session into it with its process, folder, model, account, name and channels; `SessionEnd` marks it closed; a session whose process is gone is marked dead at the next read, and a record older than a day is dropped. Inbox addressing and account counts read the same list.

```bash
agentihooks status
```

---

## Limitations

- A broadcast reaches the sessions of one host. Sessions on other hosts keep their own session list.
- An idle session reads the message at its next tool call.
- A message cannot be taken back once it is sent.

---

## Related

- [Broadcast System (full reference)](../hooks/broadcast.md)
- [CLI Commands — broadcast](../reference/cli-commands.md)
- [Configuration — broadcast env vars](../reference/configuration.md)
- [Pillar 1: Identity](identity.md)
- [Pillar 2: Guardrails](guardrails.md)
- [Pillar 3: Context Intelligence](context.md)

## GitHub App credentials

`agentihooks github-app token` prints an installation token for scripts. `agentihooks github-app exec COMMAND ...` supplies current gh and git credentials to a process tree. `agentihooks github-app credential get|store|erase` is the GitHub HTTPS credential helper; it never stores tokens. See the [worker chart authentication choices](../../deploy/helm/agentihooks-swarm/README.md) for App and token Secret references.

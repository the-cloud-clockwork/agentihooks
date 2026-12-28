---
title: Getting Started
nav_order: 2
has_children: true
---

# Getting Started

AgentiHooks is a lifecycle hook system and MCP tool server for **Claude Code and Codex** agents. Start with the [Docker Compose bundle quick start](compose-quick-start.md), or use [native installation](installation.md) for standalone sessions.

## What you get

- Profiles, shared instructions and skills for Claude Code and Codex, with native settings for each harness.
- Lifecycle hooks for guardrails, context delivery and tool error memory.
- MCP tools for channels, enforcement, conditions and scheduling.
- Broadcasts and targeted channels: one inbox message to every live session on the host.
- Optional swarm services for task coordination, durable inbox messages, quota routing and handoffs.

Harness capabilities differ. See the [Codex reference](../reference/CODEX-COMPAT.md) for hook delivery, permissions and configuration limits.

## Prerequisites

- Python 3.12+
- [uv](https://github.com/astral-sh/uv) (recommended) or pip
- Claude Code CLI or Codex CLI for native agent sessions; Docker with the Compose plugin for the service quick start

## Pages in this section

| Page | What it covers |
|------|---------------|
| [Docker Compose quick start](compose-quick-start.md) | Start the packaged swarm services, connect clients and reach the ledger through its front |
| [Single machine quick start](single-machine-quick-start.md) | Run the whole swarm and its hive on one machine |
| [Kubernetes quick start](kubernetes-quick-start.md) | Install the swarm hub from the OCI Helm chart with NATS and JetStream |
| [Add a hive](add-hive-quick-start.md) | Join a machine or a Kubernetes hive to a running hub with one invite |
| [CI platform](ci-platform.md) | Run GitHub Actions on your own Kubernetes machines, with settings that keep job files out of the drive |
| [Installation](installation.md) | Install native Claude Code and Codex hooks; [synchronize editable tool dependencies](installation.md#synchronize-an-editable-tool-installation) |
| [Profiles](profiles.md) | Choose and switch agent profiles, 3-layer merge |
| [Portability & Reusability](portability.md) | Move setups across machines, manage credentials |

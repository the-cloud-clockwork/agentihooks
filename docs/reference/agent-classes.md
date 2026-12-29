---
title: Agent classes
parent: Reference
nav_order: 106
---

# Agent classes
{: .no_toc }

Every agent has a class: one value its profile declares, such as `engineer`, `master` or `tax-runner`. It says what
kind of agent runs, whatever the harness, the machine or the swarm.

1. TOC
{:toc}

## Declare it

Creating, changing, importing or reviewing a profile requires its own mandatory
declaration under `otel` in `profile.yml`:

```yaml
otel:
  agent_class: engineer
```

An agentihub package declares the same mandatory pair in `command.yml`; preserve
it on import and require it in package reviews:

```yaml
otel:
  agent_class: tax-runner
```

- The value is lowercase words joined by dashes. `unclassified` is taken: it names an agent without a class.
- An overlay (`kind: overlay`) is worn on top of a role, is no agent and declares none.
- A profile never takes the class of a profile it extends. Each one declares its own.
- `python -m scripts.profiles.hub_import` carries the class of an agent package into the bundle profile it writes.

## The class of a running agent

`hooks.context.agent_class` holds the one rule. `of_agent(lane, profile)` answers for a swarm agent and
`of_session(environ, cwd)` for a session:

| Agent | Class |
|---|---|
| A master or slave seat | `master` or `slave`, whatever profile it wears |
| Any other swarm agent | The class its profile declares, else the name of its lane: `engineer`, `ci`, `planner`, `dispatcher`, `reviewer` or `expert` |
| An agent started inside an agent package | The class the nearest `command.yml` above its folder declares |
| Any other agent | The class of the first profile of its chain that declares one |
| None of these | `unclassified` |

An agent without a class starts and works like any other. Only the check refuses its profile.

## Check a checkout

```bash
agentihooks profile classes [CHECKOUT]
```

It reads every `profile.yml` under `profiles/` and every `agents/*/package/command.yml` of the checkout, the current
folder by default, and prints one line per file with its class, or `overlay`:

```text
engineer  profiles/engineer/profile.yml
overlay  profiles/headed/profile.yml
```

It exits 1 when a file declares no class or a malformed one, and names each on stderr:

```text
ERROR: profiles/bare/profile.yml: declares no otel.agent_class
```

A checkout with no profile and no agent package exits 1 too, so a wrong path is never a pass.

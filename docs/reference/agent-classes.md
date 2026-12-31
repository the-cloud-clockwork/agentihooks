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
| An agent started inside an agent package | The class the nearest `command.yml` above the folder it was started in declares, wherever it works later |
| Any other agent | The class of the first profile of its chain that declares one |
| None of these | `unclassified` |

An agent whose profile declares no class counts under its swarm lane, else as `unclassified`, and works like any other.
Only the check refuses its profile.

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

## The agents running now

agentihooks reports every running agent as one OpenTelemetry gauge point:

| Metric | Value | Attributes |
|---|---|---|
| `agentihooks.agent.running` | 1 while the agent's process runs, idle or not; 0 once after it ended | `agent_class`, `session.id`, `agent`, `swarm`, `hive`, `harness` |

An agent is one process: its sub agents and the sessions it had before a cleared context count with it. A session that
handed its work off, ended or lost its process does not count, nor does a process that took the number of an ended one.

An agent process without a session counts as well, a minute after its start. Codex opens its session with the first
message, so an agent that still waits for one is found by its process and has the class of its folder.

One sender serves each machine and pod. It reads the [session list](../hooks/broadcast.md#active-session-tracking) every
10 seconds and checks each process, so an idle agent stays and a killed one leaves.

| Where | Sender |
|---|---|
| A machine or pod that runs `agentihooks hive run` | A thread of the hive daemon, which goes on while the swarm store is out |
| Any other machine | A detached helper process. A hook event starts it when it is missing, at most once a minute, and it ends a minute after the last agent and when a hive daemon starts |

A session list that cannot be read ends no agent: the pass is logged in the hook log and the next one tries again. Both
senders need the collector the hooks use, `AGENTIHOOKS_OTLP_ENDPOINT` or `OTEL_EXPORTER_OTLP_ENDPOINT`. Without one nothing
is sent. The helper gets no credential of the agent whose hook started it. On native Windows sessions are not listed, so
nothing is sent there.

### Count them

Every point repeats once a minute, and a start or an end is sent at once. Count the newest point of each session and drop
a session that has not been heard from for five minutes: its machine was switched off, restarted or lost its network, and
it counts again as soon as it is heard again. In ClickHouse, filled by the collector's own exporter:

```sql
SELECT agent_class, count() AS agents
FROM (
    SELECT argMax(Attributes['agent_class'], TimeUnix) AS agent_class, argMax(Value, TimeUnix) AS running
    FROM otel.otel_metrics_gauge
    WHERE MetricName = 'agentihooks.agent.running' AND TimeUnix >= now() - INTERVAL 5 MINUTE
    GROUP BY Attributes['session.id']
)
WHERE running > 0
GROUP BY agent_class
ORDER BY agents DESC, agent_class
```

A class appears with its first agent and is gone with its last one. No list of classes is kept anywhere.

### When a count looks wrong

| Seen | Cause |
|---|---|
| `unclassified` | The profile or package declares no class. `agentihooks profile classes` names it |
| A machine's agents are missing | No collector is set there, the collector cannot be reached, or the machine runs a release without this metric |
| An agent stays up to five minutes after it is gone | Its whole machine stopped, or the sender restarted in the moment the agent ended, so nobody told its end |

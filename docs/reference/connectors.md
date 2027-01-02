---
title: Context connectors
parent: Reference
---

# Context connectors

A context connector is the part of a package that gives a session its context: text at the start, on a prompt or every
few tool calls, and tools on the shared MCP server. AgentiHooks runs connectors the same way under Claude Code, Codex
and Copilot, so a package writes one and knows nothing of the harness.

`project-rules` is on by default through the setting `AGENTIHOOKS_CONNECTORS`; no profile that ships with AgentiHooks
names a connector. This page is about context connectors only: the MCP servers
a profile mounts are set as [bundles](../bundles.md) describe, and the old `agentihooks connector` command is
[gone](../connectors.md).

## Turning one on

Name it under `connectors` in `profile.yml`, as a list of names or as a mapping of names to settings. The rendered home
keeps the names. The settings of the table below reach a session only where the chain has the
[`disclosure`](progressive-disclosure.md) key, because the home keeps them in its doctrine record; without the key the
names alone count, with the connector's own numbers.

Keep the profile's own mandatory `otel.agent_class` when editing this manifest:

```yaml
otel:
  agent_class: engineer
```

Use lowercase words joined by dashes. Hub packages declare it in `command.yml`;
`kind: overlay` declares none. Imports and reviews retain the same requirement.

```yaml
disclosure: {}
connectors:
  brain:
    every: 20
    max_bytes: 4096
  project-rules: false
```

| Setting | Meaning |
|---------|---------|
| `every` | Tool calls between two refreshes. `0` means never, not even after a compaction. Left out, the connector's own number holds |
| `max_bytes` | Bytes all blocks of one event may take together, 4,096 by default for a connector without `cadence()`. Longer text is cut and says so |
| `max_chars` | Characters all blocks of one event may take together, in place of the connector's own number. With `max_bytes` set as well, both limits hold |
| `false` in place of the settings | Turns off a connector that an earlier profile of the chain turned on |

A later profile of the chain changes only the settings it names. Any other key or value is refused at render.

Render the profile again and start a new session. `connector_status` tells what is installed, what your home names and
what each reports. A connector that is named but not installed is left out and named in the hooks log.

`AGENTIHOOKS_CONNECTORS` holds the names that are on with no profile, parted by commas: `project-rules` when it is unset
or `true`. The connectors of the profiles come on top, and a profile takes a default out with `false`. The value `false`
turns every connector off, those of the profiles too.

## Keeping its package installed

The shared MCP server loads connectors from the Python of the `agentihooks` command, and a reinstall of that command
drops every package it does not name. So `agentihooks init` from a source checkout and `agentihooks update` of a uv tool
install name the checkout of each [linked
profile](../getting-started/profiles.md#linking-external-profile-dirs-into-the-chain) whose `pyproject.toml` offers a
connector; the project file nearest above the profile decides. The brain comes this way: link its profile from a checkout
of its repository and run `agentihooks init`.
Nothing changes for a machine with no such link. A command linked from a wheel, as in the hive images, holds what its
image was built with.

## Settings namespace

| Setting | Owner |
|---------|-------|
| Which connectors are on, `every`, `max_bytes`, `max_chars` | The profile, through AgentiHooks |
| Addresses, tokens, paths and everything else the connector needs | The connector's package, under its own names. AgentiHooks keeps none of them and asks only [the brain's](#the-brain) connector for some |

Give every environment variable of a connector its package's own prefix, as `PROJECT_BRIDGE_` is that of `project-rules`,
and read it in the package. The host turns a connector on and limits it; it keeps no settings for another project.

## Writing one for another project

A package offers a connector as an entry point. The name is the connector's name, lower case words joined by a dash; the
value is a class or a function that returns the connector when called with no argument.
AgentiHooks finds it by that entry point, makes it once per process and checks it against the contract: one that does not
load or breaks the contract is left out, with the reason in the hooks log.

```toml
[project.entry-points."agentihooks.connectors"]
weather = "my_package.connector:Weather"
```

```python
from hooks.connectors.contract import Block, Cadence, Event


class Weather:
    def cadence(self) -> Cadence:
        return Cadence(every=20, on_compact=True, max_chars=4096)

    def start(self, event: Event) -> list[Block]:
        return [Block("Storm in the north.", title="Weather")]

    def prompt(self, event: Event) -> list[Block]:
        return []

    def refresh(self, event: Event) -> list[Block]:
        return []

    def compact(self, event: Event) -> None:
        event.state.clear()

    def status(self, event: Event) -> dict[str, object]:
        return {"source": "station 4"}
```

To try it, install the package in the Python of the `agentihooks` command, name `weather` in a profile, render the
profile, start a session and ask `connector_status(name="weather")`.

## The protocol

`hooks.connectors.contract` holds the protocol `Connector` and the types `Event`, `Block` and `Cadence`. The first five
methods are required.

| Method | Called |
|--------|--------|
| `start` | When a session or a helper starts, is resumed, or comes back from a compaction |
| `prompt` | On each prompt, with its text in `event.prompt` |
| `refresh` | Every `every` tool calls, on the first tool call after a compaction unless its numbers turn that off, and by `connector_refresh` |
| `compact` | Before the harness shortens the conversation: what the session was told is about to be lost |
| `status` | By `connector_status`. Return a mapping and no secret |
| `cadence` | Optional, without an event. Returns the connector's own numbers |
| `stop` | Optional. At [the end of a turn](#the-end-of-a-turn) |
| `provider`, `proxy` | Optional, without an event. For [tools and content](#tools-and-content) |

| `Cadence` | Default | Meaning |
|-----------|---------|---------|
| `every` | `None` | Tool calls between two refreshes; `None` and `0` mean never |
| `on_compact` | `True` | Whether the first tool call after a compaction refreshes. A profile with `every: 0` turns that off too |
| `max_chars` | 4,096 | Characters all blocks of one event may take together |

A connector without `cadence` has a number `every` instead: `0` means never, any other also refreshes after a compaction.

An `Event` carries the session, its folder, its harness and `state`: JSON values the connector keeps for that session
and may change. They are saved after a call that did not fail and removed at the end of the session.

A `Block` with no `channel` is text for the session itself. It goes before the brain in the order in which a full hook
drops text; with the severity `alert` or `critical` it goes with the alerts.

A `Block` with a `channel` goes to the inbox of every live session on this host that listens to that channel, and is not
told to the session that asked. A listener gets the same text once, and the new one when it changes. Each event, `start`,
`prompt` or `refresh`, keeps its own text for a channel until the same event answers again, in any session of the home: an
answer without a block for that channel then withdraws it and tells the listeners so. The empty answer of another event
changes nothing. While the text of another event still stands, the notice names the text that ended. To withdraw at once, at any event, answer with a block that names the channel and has an empty text: it
ends what every event of the connector gave for that channel. With nobody listening nothing is sent and the hooks log
says so. To send one message yourself, use `agentihooks channel publish`.

## Host rules

Each call runs with a deadline of five seconds. A connector that raises, hangs or answers something else loses its own
text for that event, with the reason in the hooks log. The next event asks it again, except after a hang: then the
session leaves it alone for five minutes, so one slow source does not hold up every prompt.

- One connector's failure costs no other connector its text.
- The line with the connector's name before each block counts against its limit.
- A `state` that is not JSON is not saved, and the hooks log says so.

### The end of a turn

`stop` is optional. A connector that has it gets the end of each turn of a session or a helper: `event.transcript` names
the file of the conversation and `event.message` holds its last words. It answers nothing, gets no `state`, and runs in
a detached job of at most 60 seconds, so the deadline above does not hold for it. A turn that left neither a transcript
nor a message is not handed on.

The brain's package has no `stop`: AgentiHooks keeps the brain markers of the turn for it, while the brain's settings
turn the writer on. A session whose home names no brain writes no marker.

### Tools and content

Two more methods are optional. The shared MCP server asks for them once, when it starts.

- `provider()` returns a FastMCP provider or a `FastMCP` server.
- `proxy()` returns the address or the client configuration of another MCP server. Requests to it carry what the
  connector configured and none of the caller's own headers.

A connector that has both serves its `provider`. For a proxy that needs a fixed protocol mode, return
`ProxySpec(target, mode)` of `scripts.mcp_serving.connectors` in place of the address. The connection of a proxy is made
for its first caller, so a server that is away delays no other.

Everything they offer is served under the connector's name, with an underscore for each dash: the tool `forecast` of
`weather` is `weather_forecast`, its resource `sky://today` is `sky://weather/today`. A connector that offers resources
alone, in a scheme of its own, sets `own_scheme = True` and keeps its addresses as written, as `project-rules` does with
`project://rules`. Only callers whose home names the connector can list, read or call it.

## The brain

The brain reaches a session through its connector alone. The package `agentibrain` offers it, under the names `brain`
and `agentibrain`, and a home names it with its profiles; the hive and swarm images carry the package. At a start it
tells the feed, the memory of the project and what the brain knows on the title of the swarm task, and at a refresh only
what changed. On no count of tool calls does it read again, so `connector_status` names its pace as `every: 0`, which
means never. A home that names no brain, and one whose connector is missing or does not load, is told nothing.
`brain_status` and `brain_refresh` are older names for `connector_status` and `connector_refresh` with the name
`agentibrain`. [`agentihooks brain`](cli-commands.md#agentihooks-brain) asks the installed connector from a shell in every
home.

The settings of the brain belong to the connector too. A `BRAIN_*` name read from `hooks.config` answers from it, with one
line in the log that this way is deprecated; without the package each one stands for a brain that is off.
Code of agentihooks asks `hooks.connectors.host.connector_settings()` instead. A value that a caller sets on `hooks.config`
under such a name outweighs the connector, with the same one line in the log.

What the connector tells a swarm task's session is counted in the consultation record: one
record for each start and each refresh, without the text. It is `delivered` when the connector said something,
`deduplicated` when it had nothing new for a session it already told, and `missing` when it failed or said nothing to a
session that was told nothing. The fleet's feed age reads the file in which the connector keeps the feed it last read
well, in `brain/connector` under the AgentiHooks home, so an unreachable brain shows as an ageing feed.

A brain connector with a `proxy` puts the brain's tools on the shared server, where a home may already mount the brain
as `agentibrain`. So that a session lists each tool once, the render asks the running shared server which tools a home
gets by naming the brain. When there are any, Claude and Codex homes leave `agentibrain` out, and its tool filter, in
Codex its approval too, moves to those tools. In every other case the direct server stays: the server is down, the proxy
is off, its brain does not answer within ten seconds, asked twice, or the home is a rendered one of Copilot, which does not tell
the shared server who calls. A swarm launch bound to a brain gives its own entry up only when the address the connector reports as `mcp`
in its `status` has the bound origin. The answer is part of the render stamp, so the next render after a change brings
the direct server back or takes it out. Sessions that run keep the list they started with.

A plain session, one on the installed home and not on a rendered one, gets the same from `agentihooks init`. At its end,
once the shared server runs, the install names the installed home in the `agentihooks` entry of Claude, Codex and
Copilot; a session that sets `CLAUDE_CONFIG_DIR` or `CODEX_HOME` still names its own, and one that sets `COPILOT_HOME`
reads the entry of that home. Then it asks the same question and leaves out
the `agentibrain` it wrote. An `agentibrain` of your own stays, in Codex and Copilot only where no profile ships one,
because the install writes over that name there. One with a tool filter stays in Claude, whose list cannot hold the
filter, and in Copilot. Nothing asks again until the next `agentihooks init`: run it after the brain connector or its
proxy was turned off, and the direct server is back.

The shared server answers a caller that names its harness from the home variable of that harness only, so a Codex session
started from inside a Claude session never reads the Claude home.

The shared server serves the brain connector to no swarm session that was refused a brain, though its home names the
brain. It reads the refusal from the process that calls, so one decided after the render counts too; where that process
says nothing, the launch the home was rendered for decides. A session bound to a swarm brain is served the connector only
where the server's own `BRAIN_MCP_URL` has the bound origin; elsewhere, as on a workstation whose shared server forwards to
a personal brain, it keeps its own `agentibrain` server alone. For such a session `connector_refresh` reads nothing unless
the server's `BRAIN_URL` has the bound origin, and `connector_status` shows a fault when neither address has it. A session
without a binding is served as before. A brain tool of the shared server is known by its name on
the direct one where searches are counted and where a trigger or an enforcement names `mcp__agentibrain`:
`mcp__agentihooks__brain_kb_search` is `mcp__agentibrain__kb_search` there. `brain_status` and `brain_refresh` are the
shared server's own tools and stay outside.

## The examples

`project-rules` ships with AgentiHooks and is on unless `AGENTIHOOKS_CONNECTORS` or a profile leaves it out. Where the
harness does not load the `.claude` tree itself, it gives a session the project banner: the rule files of the repository
and Claude's memory of the project, once at the start and once after a compaction, never on a count of tool calls. In
Claude Code it says nothing. For Codex a start also links the repository's skills where Codex looks for them; with the
connector off there is no banner and no link.

| Setting | Meaning |
|---------|---------|
| `PROJECT_BRIDGE_ENABLED` | `true` by default; `false` turns off the banner and the skills link |
| `PROJECT_BRIDGE_MAX_BYTES` | Characters the connector may say at once; `0`, the default, means 12,000 |

In every harness the shared MCP server lists the rule files of the caller's repository as the resource `project://rules`,
with the address of each: read resource `project://rules/<name>`, such as `project://rules/python-files.md`, for the
text of one. Both take another repository as `?folder=<path>`, percent encoded: `project://rules?folder=%2Fsrc%2Fapp`.
The files are those of `.claude/rules` at the repository's root and those of the nearest `.claude/rules` from that folder
up to the root, such as the one of a package; a name found in both is answered from the nearest.
`connector_status` names the repository's root, the number of rules, the memory file and both settings of the
process that answers.

[agentibrain-kernel](https://github.com/The-Cloud-Clockwork/agentibrain-kernel/tree/dev) is the second reference, on its
`dev` branch. `agentibrain/connector` is a connector in a package of its own, with context, a refresh, an alert check
and a proxy. `services/mcp/app/server.py` is the second server built to the
[FastMCP manifesto](https://github.com/The-Cloud-Clockwork/agentihooks/blob/dev/profiles/package/manifestos/FASTMCP-MANIFESTO.md),
after the shared server of AgentiHooks.

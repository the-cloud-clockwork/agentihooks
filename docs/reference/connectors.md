---
title: Context connectors
parent: Reference
---

# Context connectors

A context connector is the part of a package that gives a session its context: text at the start, on a prompt or every
few tool calls, and tools on the shared MCP server. AgentiHooks runs connectors under Claude Code and Codex,
so a package writes one and leaves harness-specific delivery to the host.

`project-rules` is on by default through the setting `AGENTIHOOKS_CONNECTORS`; no profile that ships with AgentiHooks
names a connector. This page is about context connectors only: the MCP servers
a profile mounts are set as [bundles](../bundles.md) describe, and the old `agentihooks connector` command is
[gone](../connectors.md).

## Turning one on

Name it under `connectors` in `profile.yml`. The rendered home records its connector selection;
[`disclosure`](progressive-disclosure.md) homes keep the settings in their doctrine record.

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
| `every` | Tool calls between two counted refreshes. `0` disables counted refresh and the forced post-compaction refresh. Left out, the connector's cadence holds |
| `max_bytes` | Explicit UTF-8 byte limit for all blocks of one event together; the legacy default is 4,096. Longer text is cut and says so |
| `max_chars` | Character limit overriding `Cadence.max_chars`; a connector offering `cadence()` defaults to 4,096 characters. An explicit byte limit still applies |
| `false` in place of the settings | Turns off a connector that an earlier profile of the chain turned on |

Render the profile again and start a new session. `connector_status` tells what is installed, what your home names and
what each reports. A connector that is named but not installed is left out and named in the hooks log.

`AGENTIHOOKS_CONNECTORS` supplies the default comma-separated names. `true` selects `project-rules`;
`false` disables all connectors. Otherwise the profile chain overrides individual defaults, including removing a
connector with `false`.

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
| Which connectors are on, `every`, `max_bytes` | The profile, through AgentiHooks |
| Addresses, tokens, paths and everything else the connector needs | The connector's package, under its own names. AgentiHooks never reads them, passes them on or prints them |

Keep private settings behind the connector's own loader and environment-variable namespace. The host selects and
bounds the connector; it does not become a settings store for another project. Status answers contain no credentials.

## Discovery and writing one for another project

A package offers a connector as an entry point. The name is the connector's name, lower case words joined by a dash; the
value is a class or a function that returns the connector when called with no argument.
Discovery loads and validates the factory result once per process. Install the package in the shared server's Python,
declare its name in the profile, render the home and start a session before checking `connector_status(name="weather")`.

```toml
[project.entry-points."agentihooks.connectors"]
weather = "my_package.connector:Weather"
```

```python
from hooks.connectors.contract import Block, Cadence, Event


class Weather:
    every = 20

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

## Protocol and host rules

The public Protocol is `hooks.connectors.contract.Connector`; `Block`, `Event` and `Cadence` live in that module too.
The original plan called it `hooks.connectors.protocol`; use the implemented module when importing the contract.
The five lifecycle methods are required. Context methods return a sequence of `Block`, `compact` returns `None`,
and `status` returns a mapping.

| Method | Called |
|--------|--------|
| `start` | When a session or a helper starts, is resumed, or comes back from a compaction |
| `prompt` | On each prompt, with its text in `event.prompt` |
| `refresh` | At the configured tool-call cadence and by `connector_refresh`; compaction can schedule a refresh for the next tool call |
| `compact` | Before the harness shortens the conversation: what the session was told is about to be lost |
| `status` | By `connector_status`. Return a mapping and no secret |
| `cadence` (optional) | Supplies `Cadence(every=None, on_compact=True, max_chars=4096)`; profile values override its cadence and limits |

Without `cadence()`, the host accepts the legacy `every` attribute; its positive value also enables post-compaction
refresh. With `cadence()`, `on_compact` controls that refresh, except that an explicit profile `every: 0` disables it.

An `Event` carries the event name, session, folder, harness, prompt text and `state`: JSON values the connector keeps for that session
and may change. They are saved after the call and removed at the end of the session.

A `Block` without a channel is text for the calling session. Information joins the context blocks; `alert` and
`critical` join the alerts. A `channel` names lowercase words joined by dashes. The host reconciles channel blocks
through inbox delivery to subscribers and excludes them from direct session text; changed generations and
withdrawals are delivered through that channel. For an explicit channel message, use `agentihooks channel publish`.

Each call runs with a deadline of five seconds. A connector that raises, hangs or answers something else loses its own
text for that event, with the reason in the hooks log. The next event asks it again, except after a hang: then the
session leaves it alone for five minutes, so one slow source does not hold up every prompt. Other connectors still run.
The host validates blocks and applies the configured byte and character budgets, including the connector banner.
Keep `Event.state` JSON-serializable; the host logs and omits state it cannot save.

## Mounting tools and content

Two methods are optional. The shared MCP server asks for them once, when it starts.

- `provider()` returns a FastMCP provider or a `FastMCP` server.
- `proxy()` returns the address or the client configuration of another MCP server. Requests to it carry what the
  connector configured and none of the caller's own headers.

`scripts.mcp_serving.connectors.connector_providers` returns `(provider, namespace)` pairs. `ProxySpec` supplies a
proxy target and mode to `create_proxy`; incoming caller headers are disabled. Facets are loaded lazily after the
caller has passed its connector visibility check. Adding a connector requires no new branch in the shared server.

Everything they offer is served under the connector's name, with an underscore for each dash: the tool `forecast` of
`weather` is `weather_forecast`, its resource `sky://today` is `sky://weather/today`. Only callers whose home names the
connector can list, read or call it.

## The brain

The brain's package supplies lifecycle context and optional MCP facets through the same connector contract.
For a selected and loaded connector, the host delivers start, prompt and refresh events instead of the legacy
adapter path; prompt handling is where its alert check belongs. The connector owns feed access and private settings.
`connector_status(name="...")` reports its state and `connector_refresh(name="...")` requests a refresh.
The deprecated `brain_status` and `brain_refresh` tools now call those generic tools directly with `agentibrain`,
forwarding the caller's session and folder. These aliases do not add an adapter fallback.
[`agentihooks brain`](cli-commands.md#agentihooks-brain) asks the same source from a shell.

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
says nothing, the launch the home was rendered for decides. A brain tool of the shared server is known by its name on
the direct one where searches are counted and where a trigger or an enforcement names `mcp__agentibrain`:
`mcp__agentihooks__brain_kb_search` is `mcp__agentibrain__kb_search` there. `brain_status` and `brain_refresh` are the
shared server's own tools and stay outside.

### Adapter migration remains incomplete

Generic alias and mounting support does not retire the legacy context adapter. Existing host and profile paths still
recognize the connector name `brain`, while the deprecated tools select `agentibrain`; the real package registration
and profile selection must be reconciled before relying on those names interchangeably.

The public `BRAIN_*` settings compatibility shim, removal of the brain environment loader and allowlist, and adapter
deletion remain unfinished. The Stop writer and project-cache imports also require migration. Homes not served by
the selected brain connector can still reach legacy context delivery. Keep these conditions explicit until the
connector wiring dependency finishes; the generic MCP tools provide no fallback on their behalf.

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
served under the connector's name as `project://project_rules/rules`, and the tool `project_rules_read` reads one by
name. `connector_status` names the repository's root, the number of rules, the memory file and both settings of the
process that answers.

[agentibrain-kernel](https://github.com/The-Cloud-Clockwork/agentibrain-kernel/tree/dev) is the second reference, on its
`dev` branch. `agentibrain/connector` is a connector in a package of its own, with context, a refresh, an alert check
and a proxy. `services/mcp/app/server.py` is the second server built to the
[FastMCP manifesto](https://github.com/The-Cloud-Clockwork/agentihooks/blob/dev/profiles/package/manifestos/FASTMCP-MANIFESTO.md),
after the shared server of AgentiHooks.

---
layout: default
title: Server Startup
parent: MCP Tools
nav_order: 1
---

# Server startup

One `agentihooks` MCP server runs per machine and answers every session over
HTTP. It is built on FastMCP 4 and version 2 of the MCP Python SDK. The harness
connects to it and never starts it.

## Who starts it

| Moment | What happens |
|---|---|
| `agentihooks init` | Restarts the server after writing the url into each harness's settings |
| A hive starts, or launches an agent | Starts the server when nothing answers on its port; the launch goes on when it does not come up |
| A worker container starts its agent | Starts the server first, inside the container |
| A reboot | systemd restarts it; without a systemd user session run `agentihooks mcp start` once |

`AGENTIHOOKS_MCP_SUPERVISOR=none` leaves the server to whoever runs the
container. Supervisors, the port and `agentihooks mcp status` are described in
[MCP Transport](../hooks/mcp-transport.md).

## Run it in the foreground

```bash
MCP_PORT=8700 MCP_CATEGORIES=channels python -m hooks.mcp
```

A free port keeps it apart from the machine's own server. The process drops the
identity of the shell that started it, because that shell is not its caller.

| Variable | Default | Effect |
|---|---|---|
| `MCP_TRANSPORT` | `http` | HTTP only. `sse`, `streamable-http` and `streamable_http` are warned aliases for HTTP; `stdio` and unknown values are refused. |
| `MCP_CATEGORIES` | `all` | Comma separated categories. An unknown one is skipped with a warning. |
| `ALLOWED_TOOLS` | unset | Comma separated tool names within the selected categories. Unset or blank serves all of them; matching ignores case. |

These apply to every client of the process. Restart the server to change them.

## Call it from Python

```python
import asyncio

from fastmcp import Client


async def main() -> None:
    async with Client("http://localhost:8700/mcp") as client:
        print([tool.name for tool in await client.list_tools()])
        print((await client.call_tool("enforcement_list")).content[0].text)


asyncio.run(main())
```

Every tool answers one JSON text and declares no output schema.

## Limits and troubleshooting

| Observation | Check or action |
|---|---|
| A tool is absent | Check `MCP_CATEGORIES` and `ALLOWED_TOOLS` in `~/.agentihooks/.env`, then run `agentihooks mcp restart`. |
| No tools are advertised | A selection that serves no tool warns on stderr; read `~/.agentihooks/logs/mcp-daemon.log`. |
| A session opened before the move to HTTP still has its old server | It keeps that process until it ends. New sessions use the shared server. |

## Memory

Before the shared server each session held its own process. On 24 December 2026
one hive host ran 19 of them, 504 MiB resident in total and 26.5 MiB each. The
shared server is one process for all of them.

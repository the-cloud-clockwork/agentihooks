---
title: MCP server registration
parent: Reference
nav_order: 106
---

# MCP server registration

One agentihooks MCP server runs on a machine and answers over HTTP. `agentihooks init` registers it in Claude Code
and Codex. For any other client, `agentihooks mcp config` prints the entry in the form that client reads. It
writes no file and changes no client.

```bash
agentihooks mcp config --format mcp-json         # the default
agentihooks mcp config --format claude-desktop
agentihooks mcp config --format cursor
agentihooks mcp config --format gemini-cli
agentihooks mcp config --format goose
```

[MCP Transport](../hooks/mcp-transport.md) describes the server itself, and [MCP Tools](../mcp-tools/index.md) what it
offers.

## Where each entry goes

| Format | File | What the entry holds |
|--------|------|----------------------|
| `mcp-json` | Any client that reads `mcpServers`, such as Windsurf or a FastMCP client | `type`, `url`, `headers` |
| `claude-desktop` | `claude_desktop_config.json` | A command that starts the `mcp-remote` bridge |
| `cursor` | `~/.cursor/mcp.json` or `.cursor/mcp.json` in a project | `type`, `url`, `headers` |
| `gemini-cli` | `~/.gemini/settings.json` | `httpUrl`, `headers` |
| `goose` | `~/.config/goose/config.yaml` | YAML under `extensions`, type `streamable_http` |

Add the entry to what the file already holds; the printed text is a whole document with this one server in it.
`agentihooks mcp export` prints the `mcp-json` form too.

### Claude Desktop

Its file starts commands and has no documented form for an address, and its connectors run in Anthropic's cloud, where
`localhost` is another machine. The entry therefore starts [`mcp-remote`](https://github.com/geelen/mcp-remote) with
`npx`, at a fixed version, which passes the calls on to the server. The machine needs Node.js. The server itself stays
on HTTP and starts nothing.

```json
{
  "mcpServers": {
    "agentihooks": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote@0.20.0",
        "http://localhost:8642/mcp",
        "--transport",
        "http-only",
        "--header",
        "x-agentihooks-target:${X_AGENTIHOOKS_TARGET}"
      ],
      "env": {
        "X_AGENTIHOOKS_TARGET": "other"
      }
    }
  }
}
```

Header values stand in `env` because Claude Desktop on Windows breaks an argument that holds a space. The entry gets
`--allow-http` when the server's address is plain HTTP on another machine.

### Cursor

The entry goes to standard output and an install link to standard error, so a redirect keeps the JSON clean. FastMCP
makes the link. Cursor documents such links for servers started by a command; use the JSON if a link with an address is
not taken.

### Gemini CLI

New releases call `httpUrl` deprecated and still read it. Older ones take `url` for SSE, so the entry keeps `httpUrl`.

### Goose

```yaml
extensions:
  agentihooks:
    enabled: true
    name: agentihooks
    description: agentihooks MCP server
    type: streamable_http
    uri: http://localhost:8642/mcp
    headers:
      x-agentihooks-target: other
    envs: {}
    env_keys: []
    timeout: 300
```

## The FastMCP install targets

`fastmcp install` has targets for Claude Desktop, Cursor, Gemini CLI, Goose and plain JSON, but each takes a server file and registers a command that starts a new
server from it. The agentihooks server already runs, so only the part that takes a ready entry is used: the Cursor link.
The other forms are written by `agentihooks mcp config` itself.

## What the entry leaves out

- **No secret.** With `AGENTIHOOKS_LOCAL_SECRET` set, the server refuses a request without it. Add the
  `x-local-server-secret` header by hand, as a reference and not as the value: Cursor fills
  `${env:AGENTIHOOKS_LOCAL_SECRET}`, and `mcp-remote` fills `${AGENTIHOOKS_LOCAL_SECRET}`, each from the variables the
  client was started with.
- **No session.** The entry names no caller, so a tool or resource that depends on the caller asks for an argument,
  such as `home` on a `doctrine://` read. [Caller identity](../hooks/mcp-transport.md#caller-identity) lists the
  headers a client may add.

The address follows the server's own settings: `MCP_HOST`, `MCP_PORT`, `MCP_SCHEME` and `MCP_STREAMABLE_HTTP_PATH`. Print
the entry again after a change. The server asks for no token by default, so keep `MCP_HOST` on loopback.

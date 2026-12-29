---
layout: default
title: MCP Transport
parent: Hooks
nav_order: 5
---

# MCP Transport

One HTTP daemon serves every Claude Code and Codex session on a machine. Each
request carries its caller identity; the daemon never uses its own launch shell
as the caller.

## How it works

`agentihooks init` writes the harness registration, installs the systemd user unit
where available, and ensures the daemon runs the installed code and settings.
It fails with a recovery command if the daemon cannot become ready. A healthy,
current server keeps running so calls from other sessions are not interrupted.

SessionStart synchronously ensures the daemon before completing its startup
kicks. If a stopped daemon cannot start, the hook reports the failure on stderr.

`GET /healthz` is the readiness address. An open TCP port or a live process alone
is not readiness. The probe uses the configured host and port and carries the
local server secret when configured.

## Which transport

The canonical transport is `http`, using the streamable HTTP protocol. Existing
`sse`, `streamable-http` and `streamable_http` settings are aliases for HTTP.
They use the HTTP path, never the old SSE endpoint. `stdio` and unknown transport
settings are refused with a message naming HTTP.

The default endpoint is `http://localhost:8642/mcp`. Keep the spelling
`localhost`: some Claude enterprise policies omit entries using the equivalent
`127.0.0.1` address. The daemon serves plaintext; use `MCP_SCHEME=https` only when
a TLS proxy fronts it.

## Caller identity

Claude registrations contain `type: http`, a URL and `headersHelper`. The helper
runs `python -m hooks.mcp --headers` in the session environment and returns only
present caller values, including the agent, profile, home and session. The
registration also retains environment header references for compatible clients.
Codex registrations contain `url` and `env_http_headers`, so Codex reads each
header from its own session environment.

The documented `X-Agentihooks-Agent` header and the older
`x-agentihooks-agent-name` spelling both identify the calling agent. A shared
server can receive concurrent Claude requests from two agents and send each
inbox message under its own sender. The old acknowledgement tool was removed
when messaging moved to the one inbox; sender isolation is proven through the
send tool instead.

Init and profile rendering migrate the built-in server's legacy SSE and command
registrations to HTTP. An unrelated operator-owned command under the same name
is preserved. Rendered Claude and Codex homes use the same registration rules.

The default loopback bind limits access to local processes. Keep it on loopback
unless access is protected separately. With `AGENTIHOOKS_LOCAL_SECRET` configured,
requests, including health, must carry the local secret. Helpers send it without
writing its value into harness configuration.

## Driving the daemon by hand

```bash
agentihooks mcp status
agentihooks mcp start
agentihooks mcp restart
agentihooks mcp stop
```

Status compares configuration, supervisor state, health and the client HTTP
entry. It exits 0 when running and matching, 1 when stopped, and 2 when diverged.
Restart always restarts; an ensure leaves a healthy daemon unchanged.

### Supervisors

A usable systemd user session starts `agentihooks-mcp.service`; its unit restarts
the server on exit. Else the daemon runs detached under the existing pidfile
backend. SessionStart recovers a stopped pidfile daemon automatically.

The swarm container entrypoint supervises its foreground MCP child, restarts it
on exit, and terminates and reaps it when its worker ends or the container receives
termination. `AGENTIHOOKS_MCP_SUPERVISOR=none` delegates process ownership to that
external supervisor; it still checks HTTP health.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `MCP_TRANSPORT` | `http` | HTTP, with legacy SSE and streamable HTTP aliases; stdio is refused. |
| `MCP_HOST` | `localhost` | Bind address and default client host. |
| `MCP_PORT` | `8642` | Daemon port, including its health route. |
| `MCP_STREAMABLE_HTTP_PATH` | `/mcp` | HTTP MCP endpoint path. |
| `MCP_STATELESS_HTTP` | `true` | Disable protocol sessions so clients can reconnect after restarts. |
| `MCP_SCHEME` | `http` | Client URL scheme when a proxy supplies TLS. |
| `AGENTIHOOKS_MCP_TRANSPORT` | unset | Installer transport override. |
| `AGENTIHOOKS_MCP_SUPERVISOR` | `auto` | `systemd`, `pidfile`, `none` or automatic backend selection. |

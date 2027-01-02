---
layout: default
title: MCP Transport
parent: Hooks
nav_order: 5
---

# MCP Transport
{: .no_toc }

One `agentihooks` MCP server runs per machine and Claude Code and Codex sessions connect to it over HTTP. The [MCP server reference](../reference/mcp-server.md) names its categories, tags and versions. See [Codex MCP registration](../reference/CODEX-COMPAT.md#7-mcp-registration).

1. TOC
{:toc}

---

## How it works

| | |
|---|---|
| Who starts the server | `agentihooks init`, the synchronous SessionStart kick, or the container supervisor |
| Processes | one, shared by every session |
| Which Python | the one of the installed `agentihooks` command, never the environment the hooks run from |
| Caller identity | read from each request, never from the server's own environment |
| If nothing is running | SessionStart ensures the daemon before completing its startup kicks |

`agentihooks init` reads the same `~/.agentihooks/.env` the server does, so one
edit drives the `~/.claude.json` entry, the systemd unit, and the running process
together.

**HTTP is the only transport.** The canonical value is `http`; `sse`,
`streamable-http` and `streamable_http` settings are warned aliases for HTTP. A stored
`stdio` is refused with a message naming HTTP. Init and rendered homes migrate
legacy built-in SSE and command registrations to HTTP. An unrelated
operator-owned command under the same name is preserved.

**Init restarts the server only when something it runs changed.** Every session
shares the process, so a restart cuts each call in flight. The server answers
`GET /agentihooks/state` with its Python, transport and folder, and with the
project modules it loaded, the package versions and the settings files that
changed since it started. Init keeps a server whose answer matches the disk and
restarts any other, one that does not answer included. A daemon that cannot answer `GET /healthz` is reported as
`[ERROR] Daemon did not start`, with the reason and `agentihooks mcp start`
to retry; init exits unsuccessfully for a managed startup failure. External
supervision (`AGENTIHOOKS_MCP_SUPERVISOR=none`) is reported without failing init,
including on hosts without a systemd user bus. Automatic supervision uses the
pidfile fallback when the user bus is unavailable. An open TCP port or live process is not
readiness. Both systemd and pidfile startup wait for HTTP health. `agentihooks mcp restart` always restarts.

**A living server that has not answered yet is still starting.** That holds until the start limit,
`START_LIMIT_SECONDS`, 60 seconds after its start. Init, `agentihooks mcp start` and `agentihooks mcp restart` wait
that long and fail earlier only when the process ended or another container holds the port. A session start waits at
most four seconds and leaves such a server running, so the session may open before its tools answer. A server past the
limit that misses a health look gets two more seconds to answer; only one that stays silent is replaced.

Measured on 29 December 2026 on a CI runner with three processors, first start of a fresh install, three starts at
each level: 2.4 to 2.6 seconds with nothing beside the tests, 5.1 to 7.1 with four busy processes and 12.2 to 26.8
with twelve. The limit is about twice the slowest.

**A pull under a running server restarts it at the next tool call.** Before each
tool call the server looks whether a project module it loaded was written since
it started. If one was, the call does not run: it answers one line that says the
server restarts, and the server runs its own command again in the same process
once the calls in flight ended, after 30 seconds at the latest. A call never
runs old modules beside new ones. Under any supervisor the process number stays
the same. In the pidfile fallback the server renews its recorded start time as it
restarts, so the start limit counts from there.

The server keeps no protocol session by default, so a session's next call after
a restart simply works.

### Which Python

The server, the Serena router, the inbox channel and the browser proxy need
FastMCP 4 and MCP SDK 2. They run from the environment of the installed
`agentihooks` command, which `agentihooks init` and `agentihooks deps sync` keep
at the declared versions. The documented install brings the same two packages into
the environment the hooks run from. Other programs may share that environment and
move them, so no hook loads an MCP package. A program there that needs MCP SDK 1
stops importing after the install. Without an installed command, the server runs
from the Python of the hooks.

### Which transport

Use `http`. Legacy SSE and streamable HTTP settings warn and resolve to HTTP; they
use `MCP_STREAMABLE_HTTP_PATH`, never the old SSE endpoint.

Note the naming mismatch, which is easy to get wrong: the SDK calls it
`streamable-http`, but Claude Code's config schema calls it `http`. The
installer emits `http`, and the server runs FastMCP with that transport.

| `MCP_TRANSPORT` | `~/.claude.json` entry |
|---|---|
| `http` (default), `sse`, `streamable-http`, `streamable_http` | `{"type": "http", "url": "http://localhost:8642/mcp", "headersHelper": "… -m hooks.mcp --headers"}` |
| `stdio` | Refused; select HTTP |

### Spell the host `localhost`

The default host is `localhost`, not `127.0.0.1`, and that is load-bearing under
an enterprise policy.

Observed on a policy-filtered machine: an entry whose url named `127.0.0.1` was
dropped from the client's configured-server set outright — it did not appear in
`claude mcp list`, and `claude mcp get agentihooks` answered *no MCP server
named "agentihooks"*. Changing only the host spelling to `localhost`, with the
same daemon on the same port serving the same transport, connected immediately.

Both names address the loopback interface, so nothing about the access boundary
changes. What changes is whether the client considers the server configured at
all, and the failure is silent — it reads as "the server was never installed"
rather than as a policy denial. `MCP_HOST` still overrides the default; setting
it to the dotted quad on such a machine reintroduces the fault.

## Caller identity

One process serves every session, so its own environment names whichever shell
started it and never the caller. The server drops that identity at start and
reads the caller from each request:

| Source | Used for |
|---|---|
| A tool argument, such as `session_id` or `home` | always wins |
| Request headers `x-agentihooks-*` | agent name, swarm, lane, task, profile, profile home, working folder, worker run and harness |
| The process that opened the connection | the session id when no argument names it, the right to write a condition, the worker run flag, the session grant and the ledger token |

Claude registrations include a dynamic `headersHelper` that runs
`python -m hooks.mcp --headers` in the session environment. It prints present
caller headers and carries the local server secret without storing its value in
configuration. `X-Agentihooks-Agent` and the older `x-agentihooks-agent-name`
spelling both name the caller. Two Claude clients on one daemon send inbox
messages under their own senders; the send tool proves isolation after removal
of the old acknowledgement tool.

`agentihooks init` also retains headers as references, such as
`${AGENTIHOOKS_SWARM:-}`. Claude Code expands them from the session's own
variables, and Codex sends them through `env_http_headers`. Copilot sends a
header as it stands, so its entry names the harness and, written at the end of
`agentihooks init --target copilot`, the installed home as a fixed path. A tool
that needs any other part of the identity asks Copilot for the argument. The
entry of a rendered Copilot home names no home yet. [`agentihooks mcp export`](../reference/cli-commands.md#export)
prints an entry of that kind for any other client, and
[`agentihooks mcp config`](../reference/mcp-server.md) prints it in the form Claude Desktop, Cursor, Gemini CLI or Goose reads.

A call that needs an identity and carries none is refused. An empty header or an
unexpanded reference counts as none. Failing beats acting as the wrong agent.

**A header is a claim any local process can make**, so `condition_set` and
`condition_clear` do not read one. The server finds the process at the other end
of the loopback connection and asks whether it is a master session. When it finds
none, for example on a machine without `/proc`, it refuses.

SessionStart injects a banner naming the session's own id for the tools that
take a `session_id`. Set `MCP_SESSION_ID_BANNER_ENABLED=false` to suppress it.

## What a shared server costs

- **One category set for everyone.** A url entry carries no per-client `env`
  block, so `MCP_CATEGORIES` in the daemon's `.env` applies to every session
  pointing at it.
- **Shared fate.** A crash takes the tools out for all sessions at once, which
  is why the unit restarts on any exit.
- **No authentication by default.** HTTP is plaintext with no token by default. The
  loopback bind *is* the boundary: any local process that can reach the port can
  call every tool. On a single-user workstation that is no worse than
  filesystem access to `~/.agentihooks`. On a shared-account host it is a real
  exposure — keep `MCP_HOST` on loopback, and do not widen it without adding a
  gate.
- **A secret where two homes share localhost.** With `AGENTIHOOKS_LOCAL_SECRET`
  set, the server refuses every request that does not carry it with a 403, the
  state and reload routes included. The entries `agentihooks init` writes send it.
  `agentihooks mcp export` leaves it out, so add the `x-local-server-secret`
  header by hand for a client it does not write.

### Measured memory and latency

Measured on 29 December 2026 with FastMCP 4.2.11, 1,000 tool listings at each level and `GET /healthz` asked at least
1,000 times beside them:

| Connected sessions | Daemon memory | p95 of a tool listing | `/healthz` |
|---|---|---|---|
| 10 | 135.5 MiB | 187.1 ms | 1,065 of 1,065 answered |
| 30 | 154.2 MiB | 524.4 ms | 1,000 of 1,000 answered |

The budget is 1,218 MiB: 29 server processes of about 42 MiB, one per session, the figure of the plan of
19 October 2026, not measured again. With `MCP_STATELESS_HTTP=false` the
daemon held 134.6 and 152.0 MiB, with p95 latency of 180.6 and 449.6 ms; all 1,000 health requests at each level
answered. The latency is that of all sessions asking at once. Memory is one RSS reading while the clients remain connected.

The default health address is `http://localhost:8642/healthz`. The probe starts its own isolated daemon on an
allocated loopback port and asks `http://127.0.0.1:<allocated-port>/healthz`.

`python -m scripts.mcp_memory_probe` measures it again on a daemon of its own and exits 1 on a broken limit;
`agentihooks mcp probe` loads the running one. In CI the measurement takes over a minute, so the suite leaves it out and
the tests proof runs `tests/mcp_memory_topology_probe.py` by name. The method and the runs are in
`evidence/disclosure/topology-2026-12-29.md`.

## Driving the daemon by hand

```bash
agentihooks mcp status     # config vs. reality
agentihooks mcp start
agentihooks mcp restart
agentihooks mcp stop
```

`status` is the one worth knowing. It prints the configured transport and
endpoint, what the client file declares and which file that is, which supervisor is in play, whether
the process is up, whether the port answers — and names every mismatch between
them. Exit codes make it scriptable: **0** running and matching, **1** stopped,
**2** diverged.

```
agentihooks daemon
  configured transport : http
  configured endpoint  : localhost:9111
  ~/.claude.json       : http http://localhost:8642/mcp
  supervisor           : pidfile
  process              : running (pid 3542456)
  port                 : closed
  DIVERGED:
    - daemon on port 8642, config says 9111
    - localhost:9111 not answering despite a live process
    - ~/.claude.json url 'http://localhost:8642/sse' does not name port 9111
```

Three lines for one edit, because a port change desynchronises three things at
once — the daemon, the probe, and the client entry. Each is separately
actionable, so each is named.

That is the failure this command exists for. Before it, the same state printed
nothing at all: the client pointed at one port, the daemon served another, and
the only symptom was tools that quietly did not appear.

### Supervisors

Two backends, chosen automatically.

| | when | survives reboot |
|---|---|---|
| **systemd** | a user session exists | yes — the unit restarts it |
| **pidfile** | everything else | no |

The pidfile backend covers WSL2 without `systemd=true`, containers and macOS —
anywhere `systemctl --user` answers *Failed to connect to bus: No medium found*.
It runs the daemon as a detached child and records the pid in
`~/.agentihooks/mcp-daemon.pid`, with output in
`~/.agentihooks/logs/mcp-daemon.log`. There is no supervisor behind it, so
SessionStart recovers a stopped daemon automatically, including after a reboot.
The swarm container entrypoint instead supervises the foreground MCP child,
restarts it after exit, and terminates and reaps it when its worker ends or the
container receives termination.

Set `AGENTIHOOKS_MCP_SUPERVISOR=systemd|pidfile` to force one, which is mainly
useful for exercising both paths on a machine that has systemd. `none` leaves the
server to the external container supervisor and still checks HTTP health. An unrecognised value warns on stderr and
falls back to detection.

The log is appended to across restarts and rolled to `mcp-daemon.log.1` once it
passes 5 MB, keeping one previous generation. Nothing else prunes it —
`agentihooks init --force` clears state files but leaves `logs/` alone.

## The systemd unit

Written to `~/.config/systemd/user/agentihooks-mcp.service`, rendered from a
template in the package. Two details are load-bearing:

**The transport is baked in** as `Environment=MCP_TRANSPORT=…`, from the value
`agentihooks init` validated. This is what stops the daemon and `~/.claude.json`
from disagreeing about which protocol is in play. Transport is an install-time
decision — changing it must rewrite the url too — so it belongs to `init`, not
to a runtime edit.

**There is deliberately no `EnvironmentFile=`.** systemd's parser is not a
shell: it does not strip an `export ` prefix, so `export MCP_TRANSPORT=http`
would set a key literally named `export MCP_TRANSPORT` and leave the real one
unset. The daemon does not need it anyway — `hooks/config.py` parses
`~/.agentihooks/.env` itself at import, handling `export`, quotes and inline
comments. It parses with `os.environ.setdefault`, so anything systemd injected
would take precedence over the correctly-parsed value.

Every other knob (`MCP_CATEGORIES`, `MCP_HOST`, `MCP_PORT`, …) is an edit to
`~/.agentihooks/.env` plus `agentihooks mcp restart` — which works under either
supervisor, unlike `systemctl --user restart`.

Where there is no systemd user session the unit is still written, and simply
never used; `init` says so and starts the daemon under the pidfile backend
instead.

## Verifying it works

Two checks, in this order — they fail differently and that difference is the
diagnosis.

```bash
# 1. is the daemon up, and does it match the config
agentihooks mcp status

# 2. does the client accept the entry
claude mcp list
```

`claude mcp list` is the one that matters. It reports each configured server and
whether it connects, so it separates the three failures that otherwise look
alike:

| What you see | What it means |
|---|---|
| `agentihooks: … - ✔ Connected` | done |
| `agentihooks: … - ✗ Failed to connect` | entry accepted, daemon down or on the wrong port |
| no `agentihooks` line at all | the client is not reading the entry — policy, or a host spelling it rejects |

That third row is the quiet one. `claude mcp get agentihooks` confirms it by
answering *no MCP server named "agentihooks"* even though the entry is sitting
in `~/.claude.json`.

```bash
journalctl --user -u agentihooks-mcp.service -f   # or: tail -f the nohup log
```

In a live session, `enforcement_list()` should return success.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `MCP_TRANSPORT` | `http` | HTTP, with `sse`, `streamable-http` and `streamable_http` aliases. `stdio` and unknown values are refused. |
| `MCP_HOST` | `localhost` | Bind address, and the host written into the url. Keep the two identical. Widening this off loopback removes the only access boundary. |
| `MCP_SCHEME` | `http` | Scheme written into the `~/.claude.json` url. The daemon serves plaintext — correct for loopback, where TLS buys nothing. Set `https` only when a TLS reverse proxy fronts it. |
| `MCP_PORT` | `8642` | Bind port. |
| `MCP_SSE_PATH` | unused | Legacy SSE paths are replaced by the HTTP endpoint. |
| `MCP_STREAMABLE_HTTP_PATH` | `/mcp` | streamable-http endpoint path. |
| `MCP_STATELESS_HTTP` | `true` | Serve without protocol sessions, so a restart costs a client nothing. `false` opens one per client. |
| `MCP_SESSION_ID_BANNER_ENABLED` | `true` | Tell the agent its own session id at SessionStart. |
| `AGENTIHOOKS_MCP_TRANSPORT` | -- | Installer-only override of `MCP_TRANSPORT`, for a one-off `agentihooks init` without editing `.env`. |
| `AGENTIHOOKS_MCP_SUPERVISOR` | `auto` | `systemd`, `pidfile`, `none` or `auto`. Forces a backend instead of probing for a user bus; `none` starts nothing. |

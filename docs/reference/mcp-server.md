---
title: MCP server
parent: Reference
nav_order: 106
---

# MCP server
{: .no_toc }

One `agentihooks` MCP server runs on a machine and answers every Claude Code and Codex session over HTTP. It runs
`python -m hooks.mcp`, is built on FastMCP 4 and version 2 of the MCP Python SDK, and `agentihooks init` registers it.
[MCP Transport](../hooks/mcp-transport.md) describes the running process: supervisors, port, restarts and memory.

1. TOC
{:toc}

---

## Topology rule

**One server for each machine, over HTTP, on loopback.** A container or hive pod counts as a machine of its own.

- No session starts a server of its own. The harness connects to the running one, and a second start finds it.
- HTTP is the only transport. `stdio` and unknown values of `MCP_TRANSPORT` are refused; `sse`, `streamable-http` and
  `streamable_http` are warned aliases for HTTP.
- `MCP_HOST` is `localhost` by default. The loopback bind is the access boundary, because the server asks for no token
  by default. Nothing in the code refuses a wider address, so do not widen it without a gate in front.
- The server keeps no protocol session by default, so a restart costs a client nothing.
- The server drops the identity of the shell that started it and reads the caller from each request; see
  [Identity](#identity).

### Who starts it

| Moment | What happens |
|---|---|
| `agentihooks init` | Restarts the server after writing the url into each harness's settings |
| A hive starts, or launches an agent | Starts the server when nothing answers on its port; the launch goes on when it does not come up |
| A worker container starts its agent | Starts the server first, inside the container |
| A reboot | systemd restarts it; without a systemd user session run `agentihooks mcp start` once |

`AGENTIHOOKS_MCP_SUPERVISOR=none` leaves the server to whoever runs the
container. Supervisors, the port and `agentihooks mcp status` are described in
[MCP Transport](../hooks/mcp-transport.md).

## Layout

`hooks/mcp/` holds what the server offers and who is calling. `scripts/mcp_serving/` holds the parts that build on the
MCP packages, which the hooks never load.

| Place | What it holds |
|---|---|
| `hooks/mcp/__init__.py` | `build_server` composes the categories into one FastMCP server; `serve` runs it |
| `hooks/mcp/__main__.py` | The entry point; `--headers` prints the caller headers of the session it runs in |
| `hooks/mcp/` modules without an underscore | One category each, with a `register(mcp)` function |
| `tools/` | `CATEGORY_MODULES`, the one list of categories and their modules |
| `providers/` | The skill folders and the templates served as resources |
| `prompts/` | The workflow prompts: `release_dance`, `audit_ci`, `init_swarm`, `handoff`, `take_master` |
| `middleware/` | The log of each request |
| `hooks/mcp/_session.py`, `hooks/mcp/_peer.py` | Who calls: the headers, and the process at the other end of the connection |
| `hooks/mcp/_library.py` | The profile homes last asked for, each read once per version |
| `hooks/mcp/_tags.py`, `hooks/mcp/_tools.py` | The tags with the old names, and how a tool is registered |
| `hooks/mcp/_confirm.py`, `hooks/mcp/_current.py` | The question put to the user, and whether the running server matches the disk |
| `scripts/mcp_serving/` | Visibility, limits, documents, skills, connectors, the content watcher and the restart into new code |

A new category is a module with `register(mcp)` and one row in `CATEGORY_MODULES`; see
[Extending](../extending.md).

## Identity

A call is answered for the session that sent it. A tool argument such as `session_id` or `home` always wins. Without one,
the request headers name the agent, the swarm, the profile and the folder, and the process that opened the connection
gives the session id, never a header. A call that needs an identity and carries none is
refused; an empty header or an unexpanded reference counts as none.

| Header | Names |
|---|---|
| `x-agentihooks-target` | The harness: `claude`, `codex`, `copilot` or `other` |
| `x-agentihooks-agent-name`, or the newer `x-agentihooks-agent` | The agent |
| `x-agentihooks-swarm`, `x-agentihooks-swarm-lane`, `x-agentihooks-swarm-task` | Its swarm, lane and task |
| `x-agentihooks-profile` | The profile chain, such as `master+brain` |
| `x-agentihooks-claude-config-dir`, `x-agentihooks-codex-home`, `x-agentihooks-copilot-home` | The profile home. A caller that names its harness is answered from that harness's home only |
| `x-agentihooks-pwd` | The folder the caller works in |
| `x-agentihooks-worker-run` | A worker run; the server takes the value from the calling process |

**A header is a claim any local process can make.** It chooses what a read shows and authorizes nothing. What a header
must not decide comes from the calling process itself: the right to write a condition, the worker run, the session grant
and the ledger token. Pass `session_id` to the timer, stopwatch, cron, workflow and connector tools; SessionStart names it.
[Caller identity](../hooks/mcp-transport.md#caller-identity) tells how each harness sends the headers.

## Tags

A tag says who is shown a component or what the component is. [`agentihooks mcp tags`](cli-commands.md#tags) prints what a
session holds.

| Tag | Kind | Held by |
|---|---|---|
| `role:<name>` | Audience | A session whose home has that role |
| `master` | Audience | The master role, and the `master` and `slave` lanes |
| `ci` | Audience | The `cicd` role and the `ci` lane |
| `doctor` | Audience | The swarm of a Doctor |
| `swarm` | Needed | A session whose swarm header names one |
| `connector:<name>` | Needed | A session whose home names the connector |
| `operator`, `doctrine`, `skill`, `template`, `sampling`, `deprecated`, `quota` | Description | Shown to everyone |

- A component tagged `role:<name>`, `master`, `ci`, `doctor`, `connector:<name>` or `swarm` is listed, read and called
  only by callers that hold the tag. Where a component carries more than one of the role, `master`, `ci` and `doctor`
  tags, holding one of them is enough. The role and the connectors come from the caller's home; where the home names
  no role, the `x-agentihooks-profile` header does, such as `master+brain`. A caller holds `swarm` when its
  `x-agentihooks-swarm` header names one, so the culture resources and prompt are not offered outside a swarm. It
  holds `master` in the master role or in a `master` or `slave` lane of the `x-agentihooks-swarm-lane` header, `ci` in
  the `cicd` role or the `ci` lane, and `doctor` in the swarm of a Doctor. This chooses what is shown; it authorizes
  nothing. [`agentihooks mcp tags`](cli-commands.md#tags) prints what a session holds.
- The other tags say what a component is and are shown to everyone: `operator` on the enforcement and condition tools,
  `doctrine` on the doctrine tools and documents, `template` on template files, `skill` on skill files, `sampling` on
  the brief, `deprecated` on an old tool name, and `quota`, which no component carries yet.
- A document written for named roles carries `role:<name>` for each where the role of its home is one of them. A home
  with another role or none is served it without these tags, so no home loses a document it holds.
  What a [context connector](connectors.md) offers follows the same rule and is served under the
  connector's name.

## Versions

**The server version is the package version.** `build_server` passes `installed_version()` to FastMCP, so a client reads
the installed release of `agentihooks` in the server information, or `unknown` where the package has no metadata. Nobody
sets a server version by hand.

**A component has no version until it changes for its callers.** The policy for `version=`:

| Change | What to do |
|---|---|
| New component | Register it without a version |
| New optional argument, or a field added to the answer | Keep it as it is; no version |
| An argument or an answer changes for existing callers of a tool | Keep the old function as `version="1"` and register the new one as `version="2"` beside it |
| A tool is renamed | Keep the old name as a deprecated alias; no version |
| A resource changes the form of its content | Raise its version. `doctrine://index` is the one resource that carries a version, `1`, and repeats it as `doctrine/version` in its metadata |
| A prompt changes its text | No version. No prompt carries one |

Versions are whole numbers and count the contract of one component. They follow neither the package version nor the `version`
of a section in a [`doctrine.yaml`](doctrine.md#schema), which is a note on its text.

### Versions and old names

A tool whose arguments or answer change for its callers keeps the old function as version `1` beside version `2`. The
list shows it once, the highest version answers, and a call that pins `1` in its request metadata, as
`call_tool(name, version="1")` of FastMCP does, gets the old one. Register both with the `version` argument of
`hooks.mcp._tools.tool`; a name has a version on each of its tools or on none.

A renamed tool keeps its old name through `deprecated_alias(mcp, old, new)` of `hooks.mcp._tags`: the same tool under the
old name, tagged `deprecated`, with the name to use in its description and in `agentihooks/replaced-by` of its metadata.
`brain_status` and `brain_refresh` are deprecated the same way, with functions of their own: use `connector_status` and
`connector_refresh` with the name `brain`.
`agentihooks refresh-rules` is likewise the old name of the command `agentihooks doctrine reload`.

---

## Categories

| Category | Tools |
|----------|-------|
| **Channels** (`channels`) | `channel_publish` — a message to the inbox of the sessions that listen to a channel |
| **Sessions** (`sessions`) | `session_list`, `session_search`, `session_get`, `session_records` — the session catalog, read only. They are registered only where `AGENTIHOOKS_SESSION_CATALOG` names a catalog |
| **Culture** (`culture`) | The resources `swarm://{slug}/culture` and `swarm://{slug}/seats/{seat}` and the prompt `swarm_culture`; no tool |
| **Agents** (`agents`) | `agent_list`, `agent_show`, `agent_run` — the profile cards, and one profile run as a workflow of one stage |
| **Plans** (`plans`) | `plan_ingest` — puts a plan into a ledger, as `agentihooks plan ingest` does |
| **Workflows** (`workflows`) | `workflow_list`, `workflow_run`, `workflow_status`, `workflow_schedule`, `workflow_unschedule` — see [Workflows](agents-workflows-plans.md) |
| **Conditions** (`conditions`) | `condition_set`, `condition_clear` (a swarm engineer, ci, planner, dispatcher or reviewer does not change conditions), `condition_list`, `condition_show` — see [Conditions](../hooks/conditions.md#creating-conditions-from-a-session) |
| **Enforcement** (`enforcement`) | `enforcement_set`, `enforcement_list`, `enforcement_clear`, `enforcement_ttl` (a time to live up to 90 days or never to expire on one enforcement) — doctrine banners injected at PreToolUse; `type="rule"` with an absolute `path` injects the complete current file; `matcher` limits one to matching tool calls; `local=true` scopes it to the session's repository |
| **Scheduler** (`scheduler`) | `timer_add`, `timer_list`, `timer_cancel`, `stopwatch_start`, `stopwatch_stop`, `stopwatch_show`, `cron_add`, `cron_list`, `cron_remove` — deliver a message once, when a stopwatch crosses its limit, or on a cron expression; `target` is `fleet` (a broadcast), `swarm` (one inbox item per live agent of the swarm in `name`), `seat` or `session` (an inbox item to `name`). On a shared network server a caller passes `agent_name` or `session_id` so its schedule has an owner and a swarm firing skips it. The same commands run as `agentihooks timer`, `agentihooks stopwatch` and `agentihooks cron` |
| **Recall** (`recall`) | `recall_search`, `recall_get`, `recall_timeline`, `recall_sources` — read only recall of earlier ledgers and swarms; see [Recall](#recall) |
| **Doctrine** (`doctrine`) | `doctrine_index(home)` and `doctrine_read(id, home)` list and read [profile instructions on demand](progressive-disclosure.md). Pass the rendered home where the harness sends none. `doctrine_reload` makes the server read every changed home it holds again and tells the connected sessions |
| **Connectors** (`connectors`) | `connector_status(name, session_id, cwd)` and `connector_refresh(name, session_id, cwd)` tell how the [context connectors](connectors.md) of the caller's home stand and make one read its source again |
| **Disclosure** (`disclosure`) | `doctrine_lookup`, `resource_list`, `resource_read`, `prompt_get`, and `doctrine_brief` where a sampler is configured — the documents, skills, templates and prompts of the caller's home; see [Disclosure](#disclosure) |

> Earlier releases shipped generic cloud-utility categories (aws, email, storage, database, compute, observability, utilities). These were removed; only the agentihooks-native categories above ship now. Releases before 2.14 registered the server as `hooks-utils`; `agentihooks init` replaces that entry.

---

## Recall

The recall tools read the recall archive (`$AGENTIHOOKS_HOME/recall/recall.sqlite3`), which holds the tasks, phases, comments, chat, questions and follow ups of every indexed ledger. Use them when the operator says remember, yesterday, or names earlier work, instead of reading ledger files. They never write: a missing archive is an error that names `agentihooks recall reindex --all`.

| Tool | Returns |
|------|---------|
| `recall_search(query, scope, kinds, author, seat, period, limit)` | `hits`: ranked items, each with its item key, kind, ref, title, author, time, snippet, archived flag and parent chain. A task id, ref or pull request number in the query comes first |
| `recall_get(ref, scope)` | `item`: one item in full, all of its text, its parent chain and its comments and answers, replies nested under each |
| `recall_timeline(scope, kinds, period, limit)` | `entries`: items oldest first |
| `recall_sources()` | `sources`: each indexed ledger or swarm with its record count, item count, archived item count, last indexed time in epoch milliseconds (the last sync that changed it) and whether its slug sits in the ledger bin; `swarms`: each swarm with its sources and their summed counts, latest indexed time, and binned when every source is binned |

- `scope` empty means the caller's own swarm, read from the session identity; outside a swarm it means every source. A ledger or swarm slug narrows it, and `all` crosses swarms.
- `kinds` is a comma separated list of record kinds such as `task,comment`.
- `period` is `SINCE`, `SINCE..UNTIL` or `..UNTIL`, each an ISO time, epoch milliseconds or a span back from now such as `1d` or `3h`.
- `ref` in `recall_get` is an item key from a search hit (`<ledger>/tasks/<id>`) or a ref inside the scope (`tasks/<id>`). A ref that names items in several ledgers is refused with the item keys to choose from.
- Every result is JSON: `{"success": true, ...}`, or `{"success": false, "error": "..."}`.

The same calls run in a shell as `agentihooks recall search|get|timeline|sources`; see the [CLI reference](cli-commands.md#agentihooks-recall).

---

## Disclosure

The server serves the profile home that the caller's request names, and nothing of any other home. A caller whose
harness sends no home, such as Copilot, sees no document, skill or prompt here; it passes `home` to
`doctrine_read`, `doctrine_index` and `doctrine_lookup`.

The home a request names is a claim that any local process can make, in a header or as `home`. It chooses which
doctrine is shown and protects no secret.

| Address | Content |
|---------|---------|
| `doctrine://index` | Every document and numbered section of the home as JSON: id, title, disclosure, digest and address |
| `doctrine://manifesto/{name}`, `doctrine://rule/{name}` | A manifesto or a rule, such as `doctrine://manifesto/ci` |
| `doctrine://{doc}/{section}{?format,depth}` | One numbered section, such as `doctrine://ci/3.1?depth=0`. `format` is `md`, `json` or `digest`; `depth` is how many levels of subsections come along, 1 when left out |
| `doctrine://docs/{id*}{?offset,limit,etag}` | One document, a group such as a manifesto, or a citation. `offset` and `limit` count characters. With the `etag` you hold, an unchanged document comes back empty and marked `agentihooks/not-modified` |
| `doctrine://assets/<document id>/<asset>` | A template the document's [sidecar](progressive-disclosure.md#describing-sections-in-a-sidecar) names |
| `skill://<name>/<file>` | Every file of every skill of the home, those the install of a Codex or Copilot home keeps in `~/.agents/skills` included; `skill://<name>/_manifest` lists them with their digests |

- A `#` in an id is written `%23` in an address: `doctrine://docs/CI-MANIFESTO%232.1`.
- Each listed document carries its etag, size, place, group, digest and triggers in its metadata, and the `id` of the
  address completes as you type.
- A document or template longer than 80,000 characters comes in parts, each naming the next offset. A skill file always
  comes whole, so that it matches its digest.
- A skill whose `SKILL.md` breaks the Agent Skills specification is left out and named in the hooks log.

| Tool | Returns |
|------|---------|
| `doctrine_lookup(query, limit, home)` | `matches`: the closest documents with id, title, description, disclosure, digest, address and score, ranked as `agentihooks doctrine lookup` ranks them. `words` still works as the older name of `query`. Claude Code always loads it and `doctrine_read` |
| `doctrine_read(id, home, format, depth)` | `text`: one document in the format and depth of the addresses above. An unknown id is an error that names `doctrine_lookup` |
| `resource_list(prefix, page)` | `resources`: addresses and descriptions, fifty to a page |
| `resource_read(uri, offset)` | `text`: at most 40,000 characters, with `next_offset` when there is more |
| `prompt_get(name, arguments)` | `text`: one prompt filled in; without a name, `prompts` lists them |
| `doctrine_brief(query)` | `brief`: at most 400 characters on the three closest documents, and their ids as `sources`. `words` still works as the older name of `query` |

The prompts `release`, `audit`, `handoff` and `swarm` carry one document of the home each, name the related ones and
link their templates. A prompt whose document the home does not hold is not listed and not answered. Each takes an
optional `request`.

Claude Code gives each declared argument one typed word and drops the words left over. So a Claude caller sees the
optional arguments `word_2` to `word_50` after `request`, and the server joins them into one request. When all of them
are filled, the prompt says that the command line holds the whole request. Codex and Copilot see `request` only. The
workflow prompts, such as `release_dance`, work the same way.

The server greets a caller with the `instructions` of its home's sidecar, else with those of the package.

### Changes on disk

One watcher in the server looks at the homes last asked for every 15 seconds. When one changed, the server reads it
again and reports changed lists to the listening clients that name this home; clients of other homes hear nothing. Other
clients of the home see a `notice` with the time of the change in later answers of the doctrine tools. The home a render
makes to ask whether the server serves the brain is answered and not watched.

### A brief from a model

`doctrine_brief` is not served unless `AGENTIHOOKS_DOCTRINE_SAMPLER` names a model; see
[Configuration](configuration.md). `borrow_caller_model` asks the calling client for its model and is
refused where the client lends none or speaks a protocol older than 2026-07-28.

## Limits and visibility

What a caller is shown follows the [tags](#tags).

- An answer of a tool is cut at 80,000 characters and says so. Lists come in pages of 50, those of
  `resource_list` too.
- Each caller may send 20 requests a second, with a burst of 200.
- A failed request leaves its method, component, kind of failure and duration in the hooks log, never an argument or
  a message.
- `condition_set`, `condition_clear` and `enforcement_clear` are marked destructive. Setting and clearing conditions
  require a master and run without confirmation in every session. They carry no client asking mark.
  In a person's own Claude Code session, `enforcement_clear` carries `anthropic/requiresUserInteraction` to advertise
  possible user interaction, even with permissions skipped. A named agent, a swarm session, a worker run or a caller
  that sends no identity gets no such mark. `AGENTIHOOKS_MCP_ASK_BEFORE_MUTATION` set to `true` or `false` decides
  that enforcement mark for every caller; it never marks either condition tool.
- `enforcement_clear` with neither an id nor a tag asks the user first. Any answer but a yes clears nothing. A client
  that cannot ask is refused with `needs the operator; refused`, and so is a client on a protocol older than
  2026-07-28 while the server keeps no session. Every swarm pane is such a client.
- `doctrine_read`, the generated `read_resource` tool and `connector_status` tell the client to keep an answer over
  8,000 characters out of the context: Claude Code writes it to a file and shows where.

---

## Filtering categories

By default, all categories load. Use `MCP_CATEGORIES` to restrict:

```bash
MCP_CATEGORIES=channels python -m hooks.mcp
```

Valid values, separated by commas: `channels`, `enforcement`, `conditions`, `scheduler`, `recall`, `sessions`, `culture`,
`agents`, `plans`, `doctrine`, `disclosure`, `connectors`, `workflows`.

Setting `MCP_CATEGORIES=all` (the default) loads every category.

An unknown category is skipped with a warning on stderr; if every requested category is unknown the server starts with zero tools and warns loudly.

The setting holds for the whole machine, since a url entry in `~/.claude.json` carries no `env` block.

## Running it by hand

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

### Call it from Python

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

### Troubleshooting

| Observation | Check or action |
|---|---|
| A tool is absent | Check `MCP_CATEGORIES` and `ALLOWED_TOOLS` in `~/.agentihooks/.env`, then run `agentihooks mcp restart`. |
| No tools are advertised | A selection that serves no tool warns on stderr; read `~/.agentihooks/logs/mcp-daemon.log`. |
| A session opened before the move to HTTP still has its old server | It keeps that process until it ends. New sessions use the shared server. |

### Memory before the shared server

Before the shared server each session held its own process. On 24 December 2026
one hive host ran 19 of them, 504 MiB resident in total and 26.5 MiB each. The
shared server is one process for all of them.

---

## Registering another client

`agentihooks init` registers it in Claude Code
and Codex. For any other client, `agentihooks mcp config` prints the entry in the form that client reads. It
writes no file and changes no client.

```bash
agentihooks mcp config --format mcp-json         # the default
agentihooks mcp config --format claude-desktop
agentihooks mcp config --format cursor
agentihooks mcp config --format gemini-cli
agentihooks mcp config --format goose
```

### Where each entry goes

| Format | File | What the entry holds |
|--------|------|----------------------|
| `mcp-json` | Any client that reads `mcpServers`, such as Windsurf or a FastMCP client | `type`, `url`, `headers` |
| `claude-desktop` | `claude_desktop_config.json` | A command that starts the `mcp-remote` bridge |
| `cursor` | `~/.cursor/mcp.json` or `.cursor/mcp.json` in a project | `type`, `url`, `headers` |
| `gemini-cli` | `~/.gemini/settings.json` | `httpUrl`, `headers` |
| `goose` | `~/.config/goose/config.yaml` | YAML under `extensions`, type `streamable_http` |

Add the entry to what the file already holds; the printed text is a whole document with this one server in it.
`agentihooks mcp export` prints the `mcp-json` form too.

#### Claude Desktop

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

#### Cursor

The entry goes to standard output and an install link to standard error, so a redirect keeps the JSON clean. FastMCP
makes the link. Cursor documents such links for servers started by a command; use the JSON if a link with an address is
not taken.

#### Gemini CLI

New releases call `httpUrl` deprecated and still read it. Older ones take `url` for SSE, so the entry keeps `httpUrl`.

#### Goose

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

### The FastMCP install targets

`fastmcp install` has targets for Claude Desktop, Cursor, Gemini CLI, Goose and plain JSON, but each takes a server file and registers a command that starts a new
server from it. The agentihooks server already runs, so only the part that takes a ready entry is used: the Cursor link.
The other forms are written by `agentihooks mcp config` itself.

### What the entry leaves out

- **No secret.** With `AGENTIHOOKS_LOCAL_SECRET` set, the server refuses a request without it. Add the
  `x-local-server-secret` header by hand, as a reference and not as the value: Cursor fills
  `${env:AGENTIHOOKS_LOCAL_SECRET}`, and `mcp-remote` fills `${AGENTIHOOKS_LOCAL_SECRET}`, each from the variables the
  client was started with.
- **No session.** The entry names no caller, so a tool that depends on the caller asks for an argument, such as `home`
  for `doctrine_read`. [Caller identity](../hooks/mcp-transport.md#caller-identity) lists the headers a client may add.

The address follows the server's own settings: `MCP_HOST`, `MCP_PORT`, `MCP_SCHEME` and `MCP_STREAMABLE_HTTP_PATH`. Print
the entry again after a change. The server asks for no token by default, so keep `MCP_HOST` on loopback.

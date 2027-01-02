---
title: MCP Tools
nav_order: 5
has_children: true
---

# MCP Tools

The AgentiHooks MCP server (`agentihooks`) serves Claude Code and Codex. The server runs `python -m hooks.mcp` and is registered automatically during `agentihooks init`.

See [Server Startup](startup.md) for who starts the server, configuration
examples, memory and troubleshooting.

## Categories

| Category | Tools |
|----------|-------|
| **Channels** | `channel_publish` — a message to the inbox of the sessions that listen to a channel |
| **Conditions** | `condition_set`, `condition_clear` (a swarm engineer, ci, planner, dispatcher or reviewer does not change conditions), `condition_list`, `condition_show` — see [Conditions](../hooks/conditions.md#creating-conditions-from-a-session) |
| **Enforcement** | `enforcement_set`, `enforcement_list`, `enforcement_clear`, `enforcement_ttl` (a time to live up to 90 days or never to expire on one enforcement) — doctrine banners injected at PreToolUse; `type="rule"` with an absolute `path` injects the complete current file; `matcher` limits one to matching tool calls; `local=true` scopes it to the session's repository |
| **Scheduler** | `timer_add`, `timer_list`, `timer_cancel`, `stopwatch_start`, `stopwatch_stop`, `stopwatch_show`, `cron_add`, `cron_list`, `cron_remove` — deliver a message once, when a stopwatch crosses its limit, or on a cron expression; `target` is `fleet` (a broadcast), `swarm` (one inbox item per live agent of the swarm in `name`), `seat` or `session` (an inbox item to `name`). On a shared network server a caller passes `agent_name` or `session_id` so its schedule has an owner and a swarm firing skips it. The same commands run as `agentihooks timer`, `agentihooks stopwatch` and `agentihooks cron` |
| **Recall** | `recall_search`, `recall_get`, `recall_timeline`, `recall_sources` — read only recall of earlier ledgers and swarms; see [Recall](#recall) |
| **Doctrine** | `doctrine_index(home)` and `doctrine_read(id, home)` list and read [profile instructions on demand](../reference/progressive-disclosure.md). Pass the rendered home explicitly on network transports. |
| **Connectors** | `connector_status(name, session_id, cwd)` and `connector_refresh(name, session_id, cwd)` tell how the [context connectors](../reference/connectors.md) of the caller's home stand and make one read its source again |
| **Disclosure** | `doctrine_lookup`, and `doctrine_brief` where a sampler is configured — the documents, skills, templates and prompts of the caller's home; see [Disclosure](#disclosure) |
| **Every category** | `list_resources`, `read_resource`, `list_prompts`, `get_prompt` — the FastMCP tools that give a client without resources or prompts the same content; see [Disclosure](#disclosure) |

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

The same calls run in a shell as `agentihooks recall search|get|timeline|sources`; see the [CLI reference](../reference/cli-commands.md#agentihooks-recall).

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
| `doctrine://assets/<document id>/<asset>` | A template the document's [sidecar](../reference/progressive-disclosure.md#describing-sections-in-a-sidecar) names |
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
| `doctrine_brief(words)` | `brief`: at most 400 characters on the three closest documents, and their ids as `sources` |

A client that cannot browse resources or prompts uses the four tools FastMCP makes from them. They go through the same
visibility as the resources and prompts, are marked read only and name an unknown address or prompt in their error. Claude Code always loads the first two.

| Tool | Returns |
|------|---------|
| `list_resources(prefix, page)` | A JSON array of addresses, names and descriptions, fifty to a page. When there are more, a second text says which page of how many it is |
| `read_resource(uri, offset)` | The text, at most 40,000 characters. A second text names the next offset when there is more. Binary content is base64 |
| `list_prompts()` | A JSON array of prompts with their arguments, without `word_2` to `word_50` |
| `get_prompt(name, arguments)` | JSON with the `messages` of the prompt filled in |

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
[Configuration](../reference/configuration.md). `borrow_caller_model` asks the calling client for its model and is
refused by a client that lends none. The shared server keeps no session by default, so it refuses every caller there
until `MCP_STATELESS_HTTP` is `false`.

## Limits and visibility

- An answer of a tool is cut at 80,000 characters and says so. Lists come in pages of 1,000, those of
  the `list_resources` tool in pages of fifty.
- Each caller may send 20 requests a second, with a burst of 200.
- A failed request leaves its method, component, kind of failure and duration in the hooks log, never an argument or
  a message.
- A component tagged `role:<name>`, `master`, `ci`, `doctor`, `connector:<name>` or `swarm` is listed, read and called
  only by callers that hold the tag. Where a component carries more than one of the role, `master`, `ci` and `doctor`
  tags, holding one of them is enough. The role and the connectors come from the caller's home; where the home names
  no role, the `x-agentihooks-profile` header does, such as `master+brain`. A caller holds `swarm` when its
  `x-agentihooks-swarm` header names one, so the culture resources and prompt are not offered outside a swarm. It
  holds `master` in the master role or in a `master` or `slave` lane of the `x-agentihooks-swarm-lane` header, `ci` in
  the `cicd` role or the `ci` lane, and `doctor` in the swarm of a Doctor. This chooses what is shown; it authorizes
  nothing. [`agentihooks mcp tags`](../reference/cli-commands.md#tags) prints what a session holds.
- The other tags say what a component is and are shown to everyone: `operator` on the enforcement and condition tools,
  `doctrine` on the doctrine tools and documents, `template` on template files, `skill` on skill files, `sampling` on
  the brief, `deprecated` on an old tool name, and `quota`, which no component carries yet.
- A document written for named roles carries `role:<name>` for each where the role of its home is one of them. A home
  with another role or none is served it without these tags, so no home loses a document it holds.
  What a [context connector](../reference/connectors.md) offers follows the same rule and is served under the
  connector's name.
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

### Versions and old names

A tool whose arguments or answer change for its callers keeps the old function as version `1` beside version `2`. The
list shows it once, the highest version answers, and a call that pins `1` in its request metadata, as
`call_tool(name, version="1")` of FastMCP does, gets the old one. Register both with the `version` argument of
`hooks.mcp._tools.tool`; a name has a version on each of its tools or on none.

A renamed tool keeps its old name through `deprecated_alias(mcp, old, new)` of `hooks.mcp._tags`: the same tool under the
old name, tagged `deprecated`, with the name to use in its description and in `agentihooks/replaced-by` of its metadata.
`brain_refresh` and `brain_status` are such names for the connector tools.

---

## Filtering categories

By default, all categories load. Use `MCP_CATEGORIES` to restrict:

```bash
MCP_CATEGORIES=channels python -m hooks.mcp
```

Valid values (comma-separated):

```
channels, enforcement, conditions, scheduler, recall, sessions, culture, agents, plans, doctrine, disclosure, workflows
```

Setting `MCP_CATEGORIES=all` (the default) loads every category.

An unknown category is skipped with a warning on stderr; if every requested category is unknown the server starts with zero tools and warns loudly.

## Transport

One server per machine answers every session over HTTP; `agentihooks init` starts
it and registers its url in each harness. See [MCP Transport]({{ site.baseurl }}/hooks/mcp-transport/).

Two consequences of one process serving every session:

- The server reads who calls from the request, not from its environment. Pass
  `session_id` to the timer, stopwatch, cron, workflow and connector tools; SessionStart names it for each session.
- `MCP_CATEGORIES` is machine-wide, since a url entry in `~/.claude.json` carries
  no `env` block.

---
title: Compaction handoff
parent: Reference
nav_order: 107
---

# Compaction handoff

A session that does not hand over, such as one the operator keeps open for days, compacts
its conversation when it reaches one limit. A swarm or quick swarm seat hands over
earlier, at `AGENTIHOOKS_COMPACT_LIMIT`, and so never reaches it.

## The limit

`AGENTIHOOKS_AUTO_COMPACT_AT` holds the limit in thousands of tokens (default 650, an
operator standing rule that gives the handoff offset room — it was 600 before 2 January
2027). It is read when the settings are rendered, at install, and written for each harness:

| Harness | What is written | With the default |
|---|---|---|
| Claude Code | `autoCompactWindow` and `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, the limit plus 33 thousand, because Claude Code compacts 33 thousand tokens below its window | 683000 |
| Claude Code | `idleCompaction` false and `DISABLE_AUTO_COMPACT` 0: a session compacts at the limit and never while it sits idle | |
| Codex | `model_auto_compact_token_limit`, the limit itself. Codex lowers it to 90 percent of the window of its model | 650000 |

The setting wins over a profile or bundle layer: a layer can neither raise the window nor
turn idle compaction on. A changed value reaches a new session with the next install. A running
Claude Code session reloads its settings file and follows the changed limit: on 1 January
2027 every open Claude Code session of one computer that was started before the limit was
installed reported the new window from its own harness, and one of them raised its event
before a compaction at 519914 tokens with the window 633000, where the window of its start,
933000, would have raised it near 820 thousand. A limit given to Codex on its own command line does not
reach the hooks: `compact_at` in the JSON of that session still names the setting.

Claude Code prepares its compaction ahead of the cut. About 80 thousand tokens before it,
at 570 thousand with the default, it raises its event before a compaction, asks the model
for the summary in the background and keeps it in `precompact.json` in the folder of the
session. At the cut it swaps the summary in and keeps what was said since word for word,
82 to 113 thousand tokens in the nine automatic compactions of 25 to 30 December 2026. A
session that ends or hands over between the two never compacts: a seat that runs past 520
thousand before its handover pays for one summary it never uses.

## What Codex shows

Codex names two figures, and only one of them compacts. `Context` is the size of its last
model call against the window of its model: a session compacts when that call holds the
limit, 650 thousand tokens, which is about 78 percent of the 828 thousand Codex reports as
its window, so with about a fifth of the context left. The used or total
figure adds up every token the session spent since it started, call after call. It only
grows, never falls after a compaction and passes 650 thousand without one: it says what the
session cost, not how full it is.

A running Codex session keeps the limit its config file held when it started, within a
turn. Measured on Codex 0.180.0 on 1 January 2027: a session started with 400 thousand, its
config file was changed to 20 thousand while it ran, and each of its next three model calls,
all above 20 thousand tokens, named the limit 400000 in the trace of Codex and made no
compaction. A later prompt in the same open session was not measured. A changed limit
reaches a session with its next start.

## What a session really runs with

The statusline of Claude Code records the window
its own harness runs with, read from `CLAUDE_CODE_AUTO_COMPACT_WINDOW` of that process alone,
in the context snapshot of the session, and the JSON of the pair names it as
`harness_window` under `numbers`, beside `compact_at`, the limit the install wrote.

```bash
agentihooks compaction sessions          # one line for each open session of this machine
agentihooks compaction sessions --json
```

| Column | Holds |
|---|---|
| `in use` | the tokens the session holds, from its statusline |
| `compacts at` | the window its harness runs with less 33 thousand; `unknown` until its statusline was drawn once by this code, and for Codex, which names none |
| `installed` | the limit the install wrote |
| state | `as installed`, `another limit than installed` or `no window recorded yet` |

A session that reads `another limit than installed` runs with a window its own settings or
its own environment gave it, such as a profile home rendered with another limit. Inside a
Claude Code session `/autocompact` with no value prints the same window. A swarm or quick
swarm seat is listed too and hands over before either limit.

## A first install

Every install writes the limit, on any machine, with no setting, no bundle and no profile.
`python -m scripts.feature_checks.compaction_first_install --root HOME` reads what an
install wrote below a home and prints each piece that is missing or wrong: for Claude Code
the window as a setting and as a variable, automatic compaction on, idle compaction off; for
Codex the limit and its hooks switched on; for both the hooks at the session start, the
prompt, the tool call and the event before a compaction. `--target` reads one harness and
`--limit` another limit than the shipped default, as on a machine that sets its own.
`--gate` also runs the installed hooks with that home as theirs and proves that a tool call
is refused after a compaction until the brief; it is only for a home no session works in.
With no root the command writes into an empty home through the settings renderer and each
adapter and reads that, which is the fresh session check `compaction-first-install`.

The gate run proves it on the built wheel: the `install-smoke` job runs
`agentihooks init --target claude` and `agentihooks init --target codex`, each into an
empty home, and reads both with `--gate` and no limit, so it wants the shipped default.

## The pair

Every session that is not a sub agent keeps a compaction handoff, two files in its scratch
folder, so that what a compaction drops can be read again. The sessions of one swarm task
share the scratch folder of that task, so there each session keeps its pair in a folder of
its own below it, named `session-` and the first eight characters of its session id:

| File | Written by | Holds |
|---|---|---|
| `compaction-handoff.md` | the agent, from a template laid at session start and never written over | the intent of the session, the orders in force, pending work and the next step, automations, decisions, files that matter, and the key map of the JSON |
| `compaction-handoff.json` | the hooks alone | every prompt the operator typed, word for word with its time, the task list and the background commands as the tool calls leave them, and, written at the event before each compaction and again at the session start after it, the session, its profile chain and overlays, the instruction files with the reason of their last load, the context size, the limit, every compaction the harness prepared and what the session holds: its schedules, live sub agents and open inbox items |

In Claude Code the summary writer of a compaction is pointed at the pair and told to
summarise only what the two files do not hold. Codex takes no text before a compaction,
so there the pair is written and nothing is told.

A typed prompt is appended as one line to `compaction-handoff.orders.jsonl` beside the
pair, so a prompt never rewrites the JSON; the hooks copy every line into `orders` of the
JSON before each compaction. The JSON is read and written under a file lock, so two hook
processes of one session lose no update.

A row under `compactions` is written at the event before a compaction, with `at`, `trigger`
and `context_tokens`, so it names a compaction the harness prepared. The session start with
source `compact` confirms the last row that waits: it takes `confirmed_at` and
`context_tokens_at_cut`, the largest size the harness reported until then, since Codex
already reports the size after the compaction at that start, and the state
is written again, because the event can lie 80 thousand tokens back. When no row waits, that
session start writes a confirmed row itself. A row without `confirmed_at` did not happen,
and `compactions` under `numbers` counts confirmed rows only.

A compaction of a sub agent can reach the hooks under the session id of its master. So when
the gate opens in Claude Code, the row is checked against the session record: the compact
boundary of the session itself, written after the confirmation, gives the row `pre_tokens`,
`post_tokens` and `prepared_ahead`, the sizes the harness measured at the cut. A row the
record holds no such boundary for loses `confirmed_at` and takes `not_in_record`. Without a
readable record, as in Codex, the confirmation stands.

`AGENTIHOOKS_COMPACTION_HANDOFF` (default true) switches the pair off.

A session keeps the pair it started with: when it moves to another repository, its
prompts and compactions still go to the folder of its first use.

## What the session holds

The JSON carries what a summary cannot be trusted to keep exact. Each text is cut at 300
characters. The three lists read before a compaction hold at most 20 rows each and `numbers`
counts them whole; `tasks` and `background` hold every row.

| Key | Holds | Read |
|---|---|---|
| `schedules` | the session crons of the harness, and the crons, timers, stopwatches and workflow schedules the session owns in the agentihooks scheduler, under its session id or its agent name | before each compaction and at the session start after it |
| `subagents` | the sub agents running at that moment, with their start | before each compaction and at the session start after it |
| `inbox` | the open inbox items of the session, with sender, state, time and text | before each compaction and at the session start after it |
| `tasks` | the task list without what is done, from `TodoWrite`, `TaskCreate` and `TaskUpdate` in Claude Code and `update_plan` in Codex | at each of these tool calls |
| `background` | each background command and monitor the session started, with its id, command, output file and, for a monitor, the time it expires | when it starts; dropped when `TaskStop` stops it, when its notification says it completed, failed or was killed, and when a monitor has expired |
| `gaps` | each of the first three keys whose source did not answer, with the error | before each compaction and at the session start after it |

A source that does not answer, such as a message server that is down, leaves its key in
`gaps` and the rest of the JSON is written all the same: a key named there is unknown, not
empty. Codex tells no hook when a background process ends, so there a row of `background`
stays until the session ends: the agent checks it before it counts on it.

## When a session ends

A pair that holds nothing, the template untouched, no typed prompt and no JSON, is removed
with its folder when its session ends; a Markdown that cannot be read is left alone. Every
other pair stays, so a session that is resumed finds its orders and its Markdown again.

A session holds the scratch lease of its pair folder from its start, so no sweep takes the
pair of a live session. The file under the agentihooks home that names the pair folder of a
session also keeps the path of its transcript, from the first hook event that carries one.
While that transcript exists the session can be resumed, and a pair with typed prompts is
then kept, however long it lay idle: the scratch sweep keeps the folder around it with the
reason `holds the orders of a session that can be resumed`.

The hourly sweep removes every other pair folder of a session that is not live once nothing
in it was written for the idle days of its scratch root, 7 by default, together with the
files under the agentihooks home that name the folder and hold the two gates; where the
folder is already gone it removes those files alone. It removes a folder only when it
carries the name of the session and lies under a scratch root, and it looks once more whether
the session is live right before it removes. Its report lists them under
`compaction_handoffs`.

## Before the limit

`AGENTIHOOKS_COMPACTION_MARGIN` holds a margin in thousands of tokens (default 50). Once a
session holds the limit less the margin, 550 thousand tokens with the defaults, its tool
calls are refused until the agent has written its `compaction-handoff.md`: the refusal
names the file. Reading, writing that file, the inbox and a seat handoff pass. The gate
opens when the file is newer than the first refusal, and asks again only at the next
approach, after the context fell below the edge. A swarm or quick swarm seat is never
asked: it hands over earlier. The size comes from the statusline in Claude Code and from
the last token count of the session record in Codex, where the limit is the lower of the
setting and the point at which Codex compacts by itself: 90 percent of the window of its
model, while its record reports 95 percent of that window, so 784800 tokens for a reported
828400. A
session whose size is unknown is not held. A patch that names the Markdown among its files
counts as writing it. `AGENTIHOOKS_COMPACTION_GATE` switches this
gate off too.

## After a compaction

A compaction closes a gate on the session: every tool call is refused until the agent has
run `agentihooks compaction brief`, alone, with no pipe, redirect or chained command; where
the harness sets no session id in the environment, `--session` with the id of the session
itself. The command prints, within 24 thousand characters:

| Part | What |
|---|---|
| The Markdown | what the agent wrote, without its key map, up to 9 thousand characters, and a line when it still is the empty template, which it is while everything but the heading and the table of its key map is the template's |
| The key map | the one of the running code, so a Markdown laid by older code or written over without its key map still comes with the map of the JSON it is read with |
| The orders | every prompt the operator typed, word for word, newest kept when they pass 8 thousand characters; the older ones are named with their file, and one prompt longer than that is cut with a line that names the file |
| The state | the JSON without its orders and instruction list, with its last five rows under `compactions`. The first line names the last compaction that happened and how many prepared ones no compaction followed. When the print would pass its size, rows of the longest list are left out, the oldest of `tasks` and `background` first, and a line says how many of which key and names the file |
| The instruction files | In Claude Code, the files the harness loaded again after this compaction are only named. A `CLAUDE.md` or `AGENTS.md` it did not load again is printed, a rule bound to paths is named. Codex puts its start context back after a compaction, the `AGENTS.md` chain included, so there nothing is printed |

In Codex a brief call that caps its own output below what the brief holds does not open the
gate: it is refused with the number of tokens the brief needs, so an agent cannot open the
gate on a brief it cut to a few lines. A call with no cap, or with room for the whole
brief, opens it at once.

Reading, the inbox (`agentihooks msg`), a seat handoff and `agentihooks seat brief` pass the
closed gate. A seat reads its seat brief first, which its own gate asks for. A sub agent is
never held. When the gate opens, the last confirmed entry of `compactions` in the JSON takes
the number of calls refused, the time the gate opened and the context size after; a prepared
entry is never written on.

`AGENTIHOOKS_COMPACTION_GATE` (default true) switches the gate off; the command still
prints the brief.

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

`AGENTIHOOKS_AUTO_COMPACT_AT` holds the limit in thousands of tokens (default 600). It is
read when the settings are rendered, at install, and written for each harness:

| Harness | What is written | With the default |
|---|---|---|
| Claude Code | `autoCompactWindow` and `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, the limit plus 33 thousand, because Claude Code compacts 33 thousand tokens below its window | 633000 |
| Claude Code | `idleCompaction` false and `DISABLE_AUTO_COMPACT` 0: a session compacts at the limit and never while it sits idle | |
| Codex | `model_auto_compact_token_limit`, the limit itself. Codex lowers it to 90 percent of the window of its model | 600000 |

The setting wins over a profile or bundle layer: a layer can neither raise the window nor
turn idle compaction on. A changed value reaches a session with the next install and the
next start of that session.

## The pair

Every session that is not a sub agent keeps a compaction handoff, two files in its scratch
folder, so that what a compaction drops can be read again. The sessions of one swarm task
share the scratch folder of that task, so there each session keeps its pair in a folder of
its own below it, named `session-` and the first eight characters of its session id:

| File | Written by | Holds |
|---|---|---|
| `compaction-handoff.md` | the agent, from a template laid at session start and never written over | the intent of the session, the orders in force, pending work and the next step, automations, decisions, files that matter, and the key map of the JSON |
| `compaction-handoff.json` | the hooks alone | every prompt the operator typed, word for word with its time, and, written before each compaction, the session, its profile chain and overlays, the instruction files with the reason of their last load, the context size, the limit and every compaction |

In Claude Code the summary writer of a compaction is pointed at the pair and told to
summarise only what the two files do not hold. Codex takes no text before a compaction,
so there the pair is written and nothing is told.

A typed prompt is appended as one line to `compaction-handoff.orders.jsonl` beside the
pair, so a prompt never rewrites the JSON; the hooks copy every line into `orders` of the
JSON before each compaction. The JSON is read and written under a file lock, so two hook
processes of one session lose no update.

`AGENTIHOOKS_COMPACTION_HANDOFF` (default true) switches the pair off.

A session keeps the pair it started with: when it moves to another repository, its
prompts and compactions still go to the folder of its first use.

## Before the limit

`AGENTIHOOKS_COMPACTION_MARGIN` holds a margin in thousands of tokens (default 50). Once a
session holds the limit less the margin, 550 thousand tokens with the defaults, its tool
calls are refused until the agent has written its `compaction-handoff.md`: the refusal
names the file. Reading, writing that file, the inbox and a seat handoff pass. The gate
opens when the file is newer than the first refusal, and asks again only at the next
approach, after the context fell below the edge. A swarm or quick swarm seat is never
asked: it hands over earlier. The gate needs the context size the harness reports; a
session whose size is unknown is not held. `AGENTIHOOKS_COMPACTION_GATE` switches this
gate off too.

## After a compaction

A compaction closes a gate on the session: every tool call is refused until the agent has
run `agentihooks compaction brief`, alone, with no pipe, redirect or chained command; where
the harness sets no session id in the environment, `--session` with the id of the session
itself. The command prints, within 24 thousand characters:

| Part | What |
|---|---|
| The Markdown | whole, up to 9 thousand characters, and a line when it still is the empty template |
| The orders | every prompt the operator typed, word for word, newest kept when they pass 8 thousand characters; the older ones are named with their file |
| The state | the JSON without its orders and instruction list, with its last five compactions |
| The instruction files | In Claude Code, the files the harness loaded again after this compaction are only named. A `CLAUDE.md` or `AGENTS.md` it did not load again is printed, a rule bound to paths is named. Codex puts its start context back after a compaction, the `AGENTS.md` chain included, so there nothing is printed |

Reading, the inbox (`agentihooks msg`), a seat handoff and `agentihooks seat brief` pass the
closed gate. A seat reads its seat brief first, which its own gate asks for. A sub agent is
never held. When the gate opens, the last entry of `compactions` in the JSON takes the
number of calls refused, the time the gate opened and the context size after.

`AGENTIHOOKS_COMPACTION_GATE` (default true) switches the gate off; the command still
prints the brief.

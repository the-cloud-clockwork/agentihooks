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

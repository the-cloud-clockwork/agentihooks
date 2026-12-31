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

---
title: Doctrine budgets
parent: Reference
---

# Doctrine budgets

Text a session loads is paid for in every session, so each kind of doctrine text has a budget.
[Progressive disclosure](progressive-disclosure.md) describes how the texts reach a session.

## Budgets

Sizes are UTF-16 units, the way Claude Code counts characters. The limits live in `hooks/doctrine/budget.py`.

| Kind | Limit | Held to it at a write |
|---|---|---|
| `kernel` | 12,000 | `.claude/CLAUDE.md`, and the `CLAUDE.md` of a profile that is no role |
| `role` | 4,000 | The `CLAUDE.md` and each rule of a role: `profiles/package/roles/<role>`, or a bundle profile with the name of one |
| `section` | 8,000 | Any other file in `rules/`, each numbered section of a file in `manifestos/` and the text before its first one, each file under `templates/` |
| `skill_description` | 1,024 | The description of a `skills/<name>/SKILL.md` |
| `instructions` | 2,000 | `hooks/mcp/_instructions.md`, and the `instructions` of a `doctrine.yaml` |
| `instructions_head` | 512 | The first paragraph of those instructions |
| `digest` | 400 | Each digest of a `doctrine.yaml` |

A Write, Edit, MultiEdit or Codex patch that would leave a text over its limit is refused before it runs:

```text
BLOCKED: digest would be 401 chars > limit 400; see docs/reference/doctrine.md#budgets
```

- A text already over its limit may shrink, never grow.
- One file is judged alone. `agentihooks doctrine check` adds up what a home loads from all its files.
- The guard covers `profiles/` and `hooks/mcp/_instructions.md` of an agentihooks checkout, and the repositories that
  hold a registered bundle or a linked profile, worktrees included. A `doctrine.yaml` is held anywhere.
- An error inside the guard is logged and the write goes through.

To get past a refusal, say it shorter or move the rest into a document read on demand.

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

## The index

The start text of a compiled home names every section in one row for each document, in at most 2,500 characters:

```text
ci — CI Manifesto — before its tool or file: 2 3.1 4.1; on request: 2.1 7.5 8; told below: 3 4 5 → doctrine://ci/…
```

A name takes the place of the `…`, so section 3.1 is `doctrine://ci/3.1`, and `read resource` on that address answers
it. The label says when a section is told: `before its tool or file`, `on request`, `told below` in the role text or
`told above` in the kernel. A document that stands alone has its whole address and no names. The title of a section
and its exact tools, paths and content patterns stand in the `doctrine://index` resource and in the answers of
`doctrine://index?q=<words>`.

- A rule a layer writes as `rule/x` and as `rule.x` is one rule, `rule/x`. The level, tools, paths and roles come from the
  entry under `rules`, and both spellings can be read.
- Sections of a manifesto the profile excludes are not named.

## Kernel entries from a file

An entry under `kernel` holds its `text`, or names a `path` and a `heading` and takes that part of the file word for word.
With a `path` alone it takes the whole file. A profile `CLAUDE.md` selected this way is kept word for word in the kernel and omitted from role text; a heading or inline text leaves its role source in place. The doctrine check recognizes a request from that same file as already present in the kernel. A manifesto is refused here, since its text stays on demand. An `always`
section with the id of a kernel entry does not print its digest again.

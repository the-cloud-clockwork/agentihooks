---
title: Doctrine
parent: Reference
---

# Doctrine

Doctrine is the text that tells an agent its rules: shared directives, profiles, rules, manifestos and skills. This page
describes the file that declares it, the layers it is merged from, its budgets, its addresses and its commands.
[Progressive disclosure](progressive-disclosure.md) describes how the texts reach a session.

## Schema

A layer describes its doctrine in a `doctrine.yaml` beside its rules. The file is optional. An unknown key refuses the
render.

| Key | Holds |
|---|---|
| `version` | The form of the file. Only `1` is known |
| `instructions` | The greeting of the MCP server for a caller of the home |
| `documents` | Documents by id, each with `title`, `path`, `roles` and `cite`, the name a citation uses |
| `sections` | Sections by id, such as `dev.4.1`; the fields stand below |
| `kernel` | Entries of the text every session starts with: `text`, or `path` with an optional `heading`, and `level` and `roles` |
| `rules` | Rules by id, with the fields of a section |
| `templates` | Files to fill in, each with `path` and `kind` |
| `front_door` | The `kernel`, `rules`, `templates` and `skills` a compiled home starts with. A skill may be limited with `roles` |
| `skills` | The older place of the same list: `skills: {front_door: [...]}` |

`documents`, `sections`, `kernel`, `rules` and `templates` are a mapping by id, or a list whose entries each hold an `id`.

| Field of a section or rule | Meaning |
|---|---|
| `digest` | One line that says what the section asks. Every level but `request` needs one, except for a rule with a `path` |
| `level` | When the text is told; see below. `request` when left out |
| `roles` | The roles that receive it. Left out, those of its document |
| `document`, `title`, `heading` | The document it belongs to, its title and the heading it is cut from |
| `text`, `path` | The text itself, or the file that holds it |
| `triggers` | [Tool matchers](../hooks/conditions.md#matcher-grammar) as a list, or a mapping of `tools`, `paths` and `content` |
| `paths` | File patterns, added to those of `triggers` |
| `enforcements` | The guards, enforcement ids or conditions that hold it |
| `assets` | Files of the layer served beside it |
| `version` | A note on the version of the text: text, a number or a date |
| `supersedes` | Ids this section replaces, kept in the record of the home |
| `compiled_only` | `true` places the digest only in a [compiled home](progressive-disclosure.md#compiled-homes) |
| `file`, `disclosure`, `enforced_by` | Other names of `path`, `level` and `enforcements`. Both names with different values are refused |

| Level | When a session gets the section |
|---|---|
| `always` | At the start, as a digest in the kernel of a compiled home. A section with `paths` waits for a matching file instead |
| `role` | At the start, as a digest in the role text of a compiled home |
| `trigger` | As a digest with the first tool call that matches |
| `request` | Only when it is read |

## Layers

Each layer is a folder that may hold a `doctrine.yaml`. They are merged in this order, and a later one wins:

1. The package that ships with AgentiHooks.
2. The root bundle, then the shared bundle, then the user bundle.
3. Each profile of the chain, linked ones and overlays included.

- An entry with the same id replaces the earlier entry whole; fields are not mixed.
- The `front_door` lists are joined. A skill that one layer names without roles is open to every role.
- The last layer with `instructions` gives the greeting.
- A `path` or asset outside the folder of its layer, or one that is missing, refuses the render.

## Budgets

Text a session loads is paid for in every session, so each kind has a budget.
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

A name takes the place of the `…`, so section 3.1 is `doctrine://ci/3.1`, and `doctrine_read` answers it. The label says
when a section is told: `before its tool or file`, `on request`, `told below` in the role text or `told above` in the
kernel. A document that stands alone has its whole address and no names. The title of a section and its exact tools,
paths and content patterns stand in the `doctrine://index` resource and in the answers of `doctrine_lookup`.

- A rule a layer writes as `rule/x` and as `rule.x` is one rule, `rule/x`. The level, tools, paths and roles come from the
  entry under `rules`, and both spellings can be read.
- Sections of a manifesto the profile excludes are not named.

## Kernel entries from a file

An entry under `kernel` holds its `text`, or names a `path` and a `heading` and takes that part of the file word for word.
With a `path` alone it takes the whole file. A profile `CLAUDE.md` selected this way is kept word for word in the kernel and omitted from role text; a heading or inline text leaves its role source in place. The doctrine check recognizes a request from that same file as already present in the kernel. A manifesto is refused here, since its text stays on demand. An `always`
section with the id of a kernel entry does not print its digest again.

## Addresses

The [MCP server](mcp-server.md#disclosure) serves the doctrine of the caller's home by address. `agentihooks doctrine read`
takes the id alone.

| Address | Answers |
|---|---|
| `doctrine://index` | Every document and section as JSON |
| `doctrine://manifesto/{name}`, `doctrine://rule/{name}` | One manifesto or rule |
| `doctrine://{doc}/{section}{?format,depth}` | One numbered section, such as `doctrine://ci/3.1?depth=0` |
| `doctrine://docs/{id*}{?offset,limit,etag}` | A document, a group or a citation. A `#` in the id is written `%23` |
| `doctrine://assets/<document id>/<asset>` | A file the section names under `assets` |

## Commands

| Command | Does |
|---|---|
| `agentihooks doctrine index` | Lists what the home keeps on demand |
| `agentihooks doctrine read <id>` | Prints a document, a group or a cited section |
| `agentihooks doctrine lookup <words>` | Ranks the documents of the home for the words |
| `agentihooks doctrine check` | Exits 1 on a size over budget or on doctrine its sources do not hold |
| `agentihooks doctrine canary` | Plays live sessions in rendered homes and judges each |
| `agentihooks doctrine reload` | Renders every profile home again and tells running sessions what changed. `agentihooks refresh-rules` is its old name |

The [CLI reference](cli-commands.md#agentihooks-doctrine) lists their options.

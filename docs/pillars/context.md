---
title: "Pillar 3: Context Intelligence"
nav_order: 3
parent: The Four Pillars
permalink: /docs/pillars/context/
---

# Pillar 3: Context Intelligence
{: .no_toc }

AgentiHooks supports Claude Code and Codex; see the [Codex reference](../reference/CODEX-COMPAT.md) for hook context-delivery differences.

**Your agents never forget their instructions, even 200 turns deep.**

> "Your protection window stops being effective when Claude's context window pushes your rules toward the attention horizon. Context Intelligence keeps the highest-signal directives live in the recent window — without paying to re-emit what the harness already holds at position zero."

> **Note (2026-07-20):** The periodic re-injection of `rules/*.md` and `CLAUDE.md` every N turns was **removed**. Claude Code loads both at position zero for the whole session, so re-emitting them verbatim was duplicate token spend that also broke the prompt cache. This page describes the layers that remain — token compression, context audit — plus the enforcement one-liners and the one-shot `agentihooks doctrine reload` path that together cover live re-emphasis. Historical descriptions of the removed timer are kept below only where marked.

## Table of contents
{: .no_toc .text-delta }

1. TOC
{:toc}

---

## The Attention Decay Problem

Large language models read your rules once — at position zero in the context window. As a conversation grows past 50, 100, or 200 turns, that early content drifts toward the attention horizon. The model hasn't "forgotten" the bytes, but the transformer's attention heads weight recent tokens far more heavily than early ones. Instructions that felt ironclad at turn 1 become soft suggestions by turn 80.

This is the **number-one reliability killer for long agent sessions**:

- The agent starts ignoring clearance constraints
- Commit style drifts away from the operator's format
- Tool calling patterns revert to defaults
- Security rules erode silently

Context Intelligence is agentihooks' answer: a multi-layer system that keeps the highest-signal context live in the model's recent window — the compact, curated context (enforcement one-liners told once at start and after each compaction) rather than a verbatim re-dump of files the harness already loaded at position zero.

---

## The Four Layers

```
┌─────────────────────────────────────────────────────────────────────┐
│                     Context Intelligence Stack                      │
│                                                                     │
│  ┌──────────────┐  ┌─────────────────┐  ┌──────────────────────┐   │
│  │   Project    │  │   Enforcement   │  │   Token              │   │
│  │   memory     │  │                 │  │   Compression        │   │
│  │              │  │                 │  │                      │   │
│  │ arcs and     │  │ operator one-   │  │ 4 levels: off→aggr   │   │
│  │ lessons, told│  │ liners, once at │  │ 30–55% savings       │   │
│  │ when changed │  │ start + compact │  │ with mask safety     │   │
│  └──────────────┘  └─────────────────┘  └──────────────────────┘   │
│                                                                     │
│  ┌─────────────────┐                                                │
│  │    Context      │                                                │
│  │     Audit       │                                                │
│  │                 │                                                │
│  │ top consumers   │                                                │
│  │ on session stop │                                                │
│  └─────────────────┘                                                │
└─────────────────────────────────────────────────────────────────────┘
```

---

## Context Refresh — removed 2026-07-20

> The layer that once occupied this slot re-injected `rules/*.md` every 20 turns
> and `CLAUDE.md` every 40 turns, sorted by `priority:` frontmatter and trimmed
> to an 8,000-character budget. It was **removed** because Claude Code already
> loads `~/.claude/CLAUDE.md`, the project `CLAUDE.md`, and every
> `~/.claude/rules/*.md` at position zero for the entire session. Re-emitting
> those same bytes on a timer spent thousands of duplicate tokens per long
> session and broke the prompt-cache prefix on every refresh — paying full price
> to restate content the model already held.
>
> The `priority:` frontmatter budget-ordering it depended on went with it: there
> is no longer an injection budget to rank rule files against.

What covers live re-emphasis now, at a fraction of the token cost:

- **Enforcements** — operator-curated messages told once at SessionStart and
  once after each compaction (see [Guardrails](guardrails.md)); nothing repeats
  on a tool call count. The `cadence` field is kept for compatibility and
  ignored. An explicit `type: "rule"` entry instead reads its absolute `path` on
  delivery and injects the complete current rule file. A project can add its
  own entries at `<git-root>/.agentihooks/enforcements.json`; they apply only to
  sessions running inside that repository. An enforcement added later reaches
  each running session once, on its next tool call or user message. An entry
  with a `matcher` (`"matcher": "bash.kubectl"`) is told on its first matching
  tool call and once more on its first matching call after each compaction; see
  [Conditions](../hooks/conditions.md#matcher-grammar) for the grammar.
- **One-shot `agentihooks doctrine reload`** — when a rule file is *edited*
  mid-session, this tells already-running sessions exactly once: the ids and
  addresses of what changed, or the whole rules for a home without doctrine on
  demand, whose copy at position zero is now stale. It also re-renders every installed
  profile home from the bundle checkout, so merged bundle doctrine, once pulled
  into that checkout, reaches every profile with no operator `init`; see
  [`agentihooks doctrine reload`](../reference/cli-commands.md#agentihooks-doctrine-reload).

## Brain context through connectors

The brain supplies project memory, lessons, decisions and alerts through a context connector in its own package.
AgentiHooks hosts the `hooks.connectors.contract.Connector` protocol: it selects connectors for the caller's home,
delivers lifecycle events, saves per-session JSON state and bounds each answer. The brain owns its source access,
private settings and decisions about which context is new. See the [connector reference](../reference/connectors.md)
for discovery, profile activation, settings ownership and writing another project's connector.

At a session or helper start, resume or return from compaction, `start` supplies context. `prompt` can check for
alerts; `refresh` runs at the configured cadence or on an explicit request. `compact` lets the connector discard
delivery state before the conversation is shortened. The connector's cadence and profile settings decide whether
the next tool call forces a refresh. `every: 0` disables counted and forced post-compaction refreshes; a start and
an explicit refresh remain separate events. This does not restore periodic rule-file reinjection.

`connector_status(name="...")` diagnoses a selected connector; `connector_refresh(name="...")` asks it to read
again. The deprecated `brain_status` and `brain_refresh` aliases select `agentibrain` and forward the caller's
session and folder. Optional provider and proxy facets expose the brain's tools and resources through the shared
MCP server, under a connector namespace and only to callers whose home enables that connector. The proxy uses its
configured identity and does not forward the caller's incoming headers.

A failed context call leaves the other connectors running. The brain's cached feed records the last successful
source read, so a source outage makes that snapshot older rather than inventing a fresh reading. Swarm consultation
records distinguish delivered context, an already-told session with nothing new, and missing context without
storing the injected text.

The adapter migration is still incomplete: host paths and profiles using `brain` must be reconciled with the
`agentibrain` aliases; public brain settings compatibility, loader removal and adapter deletion remain unfinished.
Legacy context delivery and Stop-writer imports still exist. The generic MCP tools do not supply adapter fallback.
These are remaining connector-wiring dependencies, not completed removal.

## Token Compression Preprocessor

### The insight

LLMs predict over subword tokens, not characters. The BPE tokenizer splits `"authentication"` into 3 tokens (`auth`, `ent`, `ication`). Writing `"auth"` instead costs 1 token — and the model activates the same semantic representation. The surrounding context (`credentials`, `secrets`, `env vars`) provides enough signal for the attention mechanism to infer full meaning.

This means you can compress injected content by **30–55%** while fully preserving LLM comprehension — as long as you protect the tokens that carry critical operational semantics.

### Compression levels

| Level | Name | What it does | Token savings | Per 100-turn session |
|-------|------|-------------|--------------|----------------------|
| `0` | `off` | Passthrough — no modification | 0% | 0 tokens |
| `1` | `light` | Strip markdown formatting | ~5–10% | ~200–500 tokens |
| `2` | `standard` | Level 1 + filler word removal + abbreviation dict | ~10–20% | ~2,000–4,000 tokens |
| `3` | `aggressive` | Level 2 + internal vowel removal on long words | ~20–35% | ~4,000–8,000 tokens |

Default is `standard`. Most operators see 10–20% per injection and 2,000–4,000 tokens saved per 100-turn session with zero behavioral change.

### The compression pipeline

```mermaid
flowchart LR
    A[Raw rule text] --> B[Build protection mask]
    B --> C{Level >= 1?}
    C -- Yes --> D[Strip Mermaid blocks\nRemove markdown headers\nFlatten tables\nStrip bold/italic\nRemove horizontal rules]
    D --> E{Level >= 2?}
    C -- No --> Z[Output text]
    E -- Yes --> F[Remove filler words\na/an/the/is/are/was/were\nin/on/at/to/of/for/with...]
    F --> G[Apply abbreviation dict\nauthentication→auth\nkubernetes→k8s\nconfiguration→cfg\nproduction→prod...]
    G --> H{Level >= 3?}
    E -- No --> Z
    H -- Yes --> I[Remove internal vowels\nfrom long words only\nlength >= 7 chars]
    H -- No --> Z
    I --> Z
```

### The protection mask

Before any compression runs, a protection mask identifies spans that must **never be modified**. A single mistakenly compressed negation or action verb can flip behavioral meaning — the mask prevents that.

**Protected categories:**

| Category | Examples | Why |
|----------|---------|-----|
| Negation words | `never`, `don't`, `not`, `cannot`, `won't` | Meaning is in the negation |
| Assertion words | `always`, `must`, `required`, `mandatory`, `only`, `exactly` | Constraint strength lives here |
| Action verbs | `push`, `delete`, `commit`, `deploy`, `force`, `reset`, `purge` | Operational semantics — compressing `delete` is dangerous |
| ALL_CAPS identifiers | `CONTEXT_COMPRESSION_SCOPE`, `MY_API_KEY` | Env var names must be exact |
| Code blocks | `` `command` ``, ```` ```block``` ```` | Already minimal; compressing code breaks it |
| File paths | `~/.claude/rules`, `./hooks/context` | Identifiers must be exact |
| Numbers | `8000`, `20`, `40`, `100%` | Thresholds must survive intact |
| CLI subcommands | `kubectl apply`, `docker rm`, `git push` | Tool invocations must be preserved |

The mask uses character-level span tracking. When any compression transform matches a token range, it checks for overlap with the mask before substituting. Protected spans are skipped entirely.

### Abbreviation dictionary

The built-in dictionary covers 50+ common DevOps/infrastructure terms. All replacements are longest-match-first to avoid partial substitutions.

| Full term | Abbreviated | Full term | Abbreviated |
|-----------|------------|-----------|------------|
| `authentication` | `auth` | `kubernetes` | `k8s` |
| `authorization` | `authz` | `configuration` | `cfg` |
| `environment` | `env` | `deployment` | `deploy` |
| `infrastructure` | `infra` | `repository` | `repo` |
| `namespace` | `ns` | `application` | `app` |
| `production` | `prod` | `database` | `db` |
| `development` | `dev` | `service` | `svc` |
| `permissions` | `perms` | `certificate` | `cert` |
| `parameter` | `param` | `operation` | `op` |
| `specification` | `spec` | `automatically` | `auto` |

You can extend the dictionary with a user-supplied JSON file:

```bash
# ~/.agentihooks/.env
CONTEXT_REFRESH_ABBREV_FILE=~/.claude/my-abbreviations.json
```

```json
{
  "entries": {
    "microservice": "microsvc",
    "observability": "o11y",
    "authentication-token": "auth-token"
  }
}
```

### Compression scope

| `CONTEXT_COMPRESSION_SCOPE` | Applies to |
|----------------------------|-|
| `refresh` (default) | **Nothing** — this value once scoped compression to the removed context-refresh payload; post-removal it is effectively `off` |
| `all` | All `inject_context()` / `inject_banner()` calls + bash output filter `additionalContext` — session start banners, secrets warnings, circuit breaker messages, threshold warnings |

Compression only fires under `scope=all`; the default is inert. Set `all` to compound savings across every injection point in the hook system.

---

## Context Audit

### What it tracks

On every `PostToolUse`, agentihooks records the **byte size of the tool output** against the tool name in a per-session file. By session end, you have a complete picture of what ate your context budget.

At `Stop`, if context fill exceeds `CONTEXT_AUDIT_THRESHOLD_PCT` (default 70%), the audit report is emitted:

```
Context audit (fill: 78%, total tool output: 842K):
  Bash: 512K (61%)
  mcp__jira__search_issues: 183K (22%)
  Read: 97K (12%)
  mcp__github__list_prs: 31K (4%)
  Write: 19K (2%)
```

### Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `CONTEXT_AUDIT_ENABLED` | `true` | Enable per-tool byte tracking |
| `CONTEXT_AUDIT_THRESHOLD_PCT` | `70` | Fill % threshold for emitting the report at session end |

---

## Putting It Together

A 200-turn session with a 10-file rule profile might look like this:

| Turn | Context Intelligence activity |
|------|-------------------------------|
| 1 | Session start: rules + CLAUDE.md loaded at position zero by the harness; every enforcement told once |
| any | Rule file edited → `agentihooks doctrine reload` tells running sessions once what changed |
| 200 | Stop: context audit report emitted (78% fill), top consumers named |

An enforcement lands in the model's **recent** context window — not at position zero. Attention weights are high, and the tokens spent are curated reminders, not a verbatim re-dump of files the harness already holds.

That's Context Intelligence.

---

## Quick Reference

```bash
# Key env vars for ~/.agentihooks/.env
# Token compression for injected banners / tool output (periodic rules/CLAUDE.md
# re-injection was removed 2026-07-20 — the harness loads them at position zero).
CONTEXT_REFRESH_COMPRESSION=standard      # off | light | standard | aggressive
CONTEXT_COMPRESSION_SCOPE=refresh         # refresh | all

CONTEXT_AUDIT_ENABLED=true
CONTEXT_AUDIT_THRESHOLD_PCT=70
```

> **Note:** `priority:` frontmatter on rule files no longer affects anything.
> It ordered rules against the context-refresh injection budget, which was
> removed 2026-07-20. Rule files are now loaded in full at position zero by the
> harness; there is no budget to rank them against.

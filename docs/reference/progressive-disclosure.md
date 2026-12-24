---
title: Progressive disclosure
parent: Reference
---

# Progressive disclosure

Use `disclosure` in `profile.yml` to choose which instructions and skills a rendered profile loads at startup.
If no profile in the chain declares the key, the renderer keeps the existing persona and skill list unchanged.

```yaml
disclosure:
  start:
    - shared/security
    - CI-MANIFESTO#5
    - rule/credential-files
  skills: [swarm-engineer]
```

The renderer combines both lists across the chain and removes duplicates. It refuses unknown keys, invalid lists,
unrecognized document IDs and missing skills. Use `disclosure: {}` in a scratch bundle to discover the IDs before
choosing a start set. Remove the key throughout the chain to return to the inline layout.

## What loads at startup

The persona includes the identity, the documents named in `start`, the package and bundle role instructions and
rules, rules with `paths:` in their front matter, an index of the other documents, and the binding canary.
The index states the read command and home once at the top. Each row gives the ID and a short description from
the front matter or first heading. The persona lists slash commands separately when they are Claude-only:
Codex skips aliases without front matter and those that share a skill name.

The renderer links the skills named in `skills` and copies the remaining skill folders, including their scripts,
to `doctrine/skills/`. Each deferred skill keeps a folder `skills/<name>/` in the home that links every entry of
its copy except `SKILL.md`: a path through the home's skills folder, such as
`"${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/skills/<name>/scripts/...`, still resolves, and the harness, which lists a
skill by its `SKILL.md`, does not list it. A home rendered before these folders existed is rendered again.
The skills of an enabled plugin take no index row and no copy unless the front door names them: Claude lists
them through its plugin loader, and a disclosed Codex or Copilot home links them into its skills folder.
A skill text that names `~/.claude/skills/<name>` does not go through the rendered home: it resolves only
where that skill is also installed globally. Codex also keeps its slash command aliases. Codex and Copilot link to the Claude home's
`doctrine/` folder. Codex retains its master wait instructions and raises `project_doc_max_bytes` only when
the final `AGENTS.md` exceeds 32 KiB.

## Reading instructions

```bash
agentihooks doctrine index
agentihooks doctrine read ci#2.1
agentihooks doctrine read rule/credential-files --home "$CLAUDE_CONFIG_DIR"
```

`index` prints the full descriptions and a read command for each document on demand. `read` accepts a single ID
or a group such as `profile/team-base` for the whole file. An unknown ID returns nearby matches.

| Source | ID |
|---|---|
| Shared directives, split at `##` headings | `shared/<heading-slug>`; additional bundle layers use `shared-bundle/` or `user-bundle/` |
| Profile instructions | `profile/<profile-slug>/<heading-slug>` |
| Rule | `rule/<file-stem>` |
| Numbered manifesto section | `<manifesto-stem>#<number>`, such as `CI-MANIFESTO#2.1` |
| Skill instructions | `skill/<name>` |

An introduction before the first section has the suffix `/preamble` or `#preamble`. Headings inside code fences
do not split a document. The citation `CI Manifesto §2.1` and the alias `ci#2.1` select the same section.

Without `--home`, the CLI looks for `CLAUDE_CONFIG_DIR`, `CODEX_HOME` or `COPILOT_HOME`. The [MCP tools](../mcp-tools/index.md)
`doctrine_index(home)` and `doctrine_read(id, home)` read the home from the headers of the
caller's request. Pass `home` where the harness sends none, such as Copilot. The server never uses its own environment.

## Measuring the start load

`agentihooks profile measure --static engineer` renders a scratch Claude home without starting a harness. It reports
bytes and lines by source class, including the number of documents on demand. Each listed skill contributes
one line and its description bytes. Without a disclosure key, the report breaks down the inline shared directives,
profiles, rules, path rules and manifestos instead. These are file sizes, not first-turn token counts.

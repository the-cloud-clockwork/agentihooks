---
description: How an agent uses the agentihooks server; for what a gate or control means, use `read-docs`
---

# FastMCP — Four Components, One Way (HARD RULE)

The agentihooks MCP server is FastMCP. All it serves is one of four components. Use each the standard way; no custom tool and no shell command stands in for one.

- **Tools** act on live state: inbox, timers, conditions, enforcements. Call one only to act or to query what changes.
- **Resources** are texts at an address: doctrine, rules, skills, templates. Read one with read resource: `doctrine://ci/3.1`, `skill://handoff/SKILL.md`. `doctrine://index` lists every address; `doctrine://index?q=<words>` finds one.
- **Resource templates** are addresses with placeholders, such as `doctrine://{doc}/{section}`. Fill them in and read the result as a resource. List resources shows both, fifty to a page, by prefix.
- **Prompts** are prepared instructions for one job: release, audit, handoff, swarm. List prompts names them; get prompt returns one filled in.

Mandatory:

1. Before the first change a rule covers, read its address. One address at a time, only what the next step needs.
2. Use the resource and prompt reading of your harness; where it has none, the server's `list_resources`, `read_resource`, `list_prompts`, `get_prompt`.
3. A long text comes in pieces: read on from the offset it names.
4. An address is not found: ask the index. Never guess one.

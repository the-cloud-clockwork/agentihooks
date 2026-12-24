---
priority: 2
description: Serena through the agentihooks router — activate the worktree by absolute path, edit code by symbol
---

# Code Intelligence — Serena Through the Router

One router endpoint, one Serena per worktree: every `mcp__serena__*` call goes through it.

- Session start / worktree change → `activate_project <abs path>`; success = `Active project: <path> (worktree)`.
- Language-server code (`.serena/project.yml`) → `get_symbols_overview`/`find_symbol` (read), `replace_symbol_body`, `insert_after_symbol`/`insert_before_symbol`, `rename_symbol`, `replace_content` (edit). Else → built-in Read/Edit/Write.
- `read_file`/`search_for_pattern` → Codex only, via `/mcp?tools=read_file,search_for_pattern`, for text a symbol lookup names only.
- `No project is active` → re-activate (router may have restarted). `primary checkout: … refused` → `wt.sh new` (`worktree` skill), activate it.
- Edit result not ending `(applied in <root>)` matching your worktree → re-activate before the next edit.
- Python symbol-edited everywhere except direct base-branch work (operator-asked, `WT_BASE_BRANCH` default `dev`): built-in Read/Edit in the primary checkout; router refuses the primary checkout otherwise.
- Sub-agents: parent's worktree, parent's `activate_project`.
- `agentihooks serena status` lists backends; `wt.sh done` releases one. No hand-registered Serena, no manual `serena start-mcp-server`.
- `AGENTIHOOKS_SERENA=false` → off switch (session/machine): all edits pass, no directive.

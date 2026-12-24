---
priority: 2
description: Serena through the agentihooks router — activate the worktree by absolute path, edit code by symbol
---

# Code Intelligence — Serena Through the Router

One router, one Serena/worktree; every `mcp__serena__*`→it

- Switch/start→`activate_project <abs path>`=`Active project: <path> (worktree)`
- `.serena/project.yml` read=`get_symbols_overview`/`find_symbol`, edit=`replace_symbol_body`/`insert_after_symbol`/`insert_before_symbol`/`rename_symbol`/`replace_content`, else Read/Edit/Write; Codex `read_file`/`search_for_pattern`(`/mcp?tools=read_file,search_for_pattern`)=text
- Re-activate `No project is active`; `primary checkout: … refused`→`wt.sh new`(worktree skill)+activate; `(applied in <root>)`≠worktree
- Python symbol-edited except operator-asked direct `WT_BASE_BRANCH`(default dev): Read/Edit, primary checkout; else refused
- Sub-agents: parent worktree+`activate_project`, never own. `agentihooks serena status`=backends; `wt.sh done`=free one; no hand-registered/manual `serena start-mcp-server`. `AGENTIHOOKS_SERENA=false`=off: edits pass,no directive

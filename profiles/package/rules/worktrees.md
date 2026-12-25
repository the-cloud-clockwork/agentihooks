---
priority: 1
description: Every development cycle starts in its own worktree off the base branch, made and removed with the worktree skill
---

# Worktrees

- `wt.sh new`→`~/dev/worktrees/<repo>/<name>` off `origin/<base>` (`WT_BASE_BRANCH` default `dev`); name=`agentihooks name worktree|tmp`, typed name refused in agent session.
- Session+sub-agents share it; 2nd worktree only on overlap.
- No edit/commit `primary checkout` except operator's base-branch ask: pull/commit touched/push, no worktree.
- No `git stash` in a shared tree.
- agentihooks and agentihooks-bundle: prepush→rebase→`git push origin HEAD:dev` (no PR, no merge queue)→`wt.sh done <name> --pushed`. Any other repository keeps its own way in.
- Throwaway: `wt.sh tmp --from <ref>`→`wt.sh done "$T"`; never `git worktree add`.
- Below `WT_MIN_FREE_GB` (50) or `WT_MAX_PER_REPO` (60): `wt.sh new` evicts oldest-safe else refuses; limits never raised.

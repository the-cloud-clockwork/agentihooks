---
priority: 1
description: Every development cycle starts in its own worktree off the base branch, made and removed with the worktree skill
---

# Worktrees

- First act: `wt.sh new` (`worktree` skill) → `~/dev/worktrees/<repo>/<name>`, branch off `origin/<base>` (`WT_BASE_BRANCH`, default `dev`); named via `agentihooks name worktree|tmp`; a typed name is refused outside an agent session.
- Session and its sub-agents work in that worktree; a second one only if files overlap.
- Never edit/commit in the primary checkout, unless operator-asked to work the base branch directly (quick task): pull, commit touched files, push, no worktree.
- Never `git stash` in a shared tree.
- In agentihooks and agentihooks-bundle: prepush passed → rebase → `git push origin HEAD:dev` → `wt.sh done <name> --pushed`. Any other repository keeps its own way in.
- Throwaway (plant/proof, base trees, merge probes): `wt.sh tmp --from <ref>`, `wt.sh done "$T"`; never `git worktree add`.
- Below `WT_MIN_FREE_GB` (50) free or at `WT_MAX_PER_REPO` (60): `wt.sh new` evicts oldest safe worktrees, refuses only if none safe; never raise either limit.

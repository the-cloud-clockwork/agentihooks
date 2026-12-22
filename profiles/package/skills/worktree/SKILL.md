---
name: worktree
description: >
  Create, list and remove the git worktree an agentic session works in, the same
  way in every repo: ~/dev/worktrees/REPO/NAME, branch NAME cut from fresh
  origin/BASE, where BASE is the WT_BASE_BRANCH setting (default dev). Run it as the first act of any development cycle, before the first
  edit. Use when a session starts work in a repo, when the operator says
  "worktree", "new worktree", "wt new", "list worktrees", "clean up the worktree",
  or when overlapping sub-agent work needs its own isolated checkout.
argument-hint: "new [--from REF] | tmp [--from REF] | ls [--all] | done <name> [--force | --pushed]"
---

# Worktree — one per development cycle, always off the base branch

## Script Resolution

```bash
WT="$(dirname "$(readlink -f "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/skills/worktree/SKILL.md)")/scripts/wt.sh"
```

## Start a cycle

```bash
DEST="$("$WT" new --repo <repo-dir>)"
```

- The name comes from code, never typed: `agentihooks name worktree` builds it from the session (the plain swarm agent name, else `session-<id>`), then `-2`, `-3` for a further one; it is also the branch name. A name the session did not build is refused. Outside an agent session a typed name stands. `--repo` defaults to the repo containing the current directory; the primary checkout is resolved even from inside another worktree.
- Every edit, test, commit and push of this cycle happens under `$DEST`, by this session and by every sub-agent it launches. Brief each sub-agent with `$DEST` as its working directory and absolute paths inside it.
- A sub-agent gets its own worktree only when its files overlap another agent's. Create it with the same command, which takes the next built name; it is also cut from the base branch, and its branch ships to it on its own.
- A task stacked on an open dependency starts from that dependency's branch: `"$WT" new --repo <repo-dir> --from origin/<dependency-branch>` fetches it fresh and cuts the branch there. Names, refusals and limits are unchanged, and `done` still judges merged against `origin/<base>`.

Completion criterion: `$DEST` exists, `git -C "$DEST" rev-parse --abbrev-ref HEAD` prints `<name>`.

When free space (the smaller of the worktree filesystem and, on WSL, `/mnt/c`) is below `WT_MIN_FREE_GB` (50) or the repo already has `WT_MAX_PER_REPO` (60) worktrees, `new` first evicts the oldest safe worktrees (`agentihooks gc --make-room`): clean pushed ones are removed, unique work is pushed to `wip/` first, and anything a live owner, a process or a protected branch holds stays. It refuses only when nothing safe is left; answer that by finishing worktrees (`done`), never by raising the limit. `new` records the calling agent session as owner (`agentihooks lease`) when one is found among its parent processes, so the hourly lifecycle sweep never removes a worktree whose session is alive. Once every session recorded as its owner has ended, a clean worktree whose head is on a remote is removed by the next hourly sweep, without the 2 h idle wait; unpushed or uncommitted work is never removed that way. A worktree untouched `WT_STALE_DAYS` days (7) is removed whatever holds it, pushed to `wip/` first when it has unique work, unless its owner is alive or it is on a protected branch.

## Throwaway checkouts

```bash
T="$("$WT" tmp --repo <repo-dir> --from <ref>)"   # detached, under <repo>/_tmp/
# ... plant run, base-tree check, merge probe ...
"$WT" done "$T"
```

Every scratch checkout — plant runs, proof runs, base trees, merge probes — is a `tmp` worktree, never `git worktree add` into a scratch dir. `done` removes a `tmp` worktree even when dirty. One left behind is removed by the lifecycle sweep once its session is gone.

## Ship

Commit only the files this cycle touched and push `<name>`. Run the branch's checks there (the Proofs workflow where the repo has one: `gh workflow run proofs.yml --ref <name> -f proof=type-gate`, `semgrep` and `tests`; else the repo's own workflow). In agentihooks and agentihooks-bundle it lands on dev by direct push: on green, rebase on `origin/dev`, `git push origin HEAD:dev`, then `"$WT" done <name>`, which checks that your head is on `origin/dev`. No pull request, no merge queue, no merge commit, no force push. `main`, `master` and `v1` never take a direct push.

Any other repository keeps its own way in. Where that is a pull request into the base branch: open the PR with `--base` set to it and wait for green checks. On a base branch with a merge queue, a merge only queues the PR with a gh that knows merge queues; the installed gh predates them and merges past the queue, which the prod lockdown guard refuses. Queue it with `agentihooks swarm <slug> merge queue <pr url>` in a swarm, which uses the GitHub API and works with any `gh`, or the GraphQL `enqueuePullRequest` mutation outside one. On a base without a queue, submit the squash merge without `--delete-branch` (older `gh` then switches the worktree off its branch and `done` refuses). Confirm `gh pr view <pr> --json state --jq .state` reads `MERGED` before deleting the remote branch or running `done`. While queued or open, keep the branch and worktree. GitHub refuses a push to a branch whose PR sits in the queue. To fix a queued PR, dequeue it first (in a swarm, `agentihooks swarm <slug> merge dequeue <pr url>`), then push the fix, and once its checks pass queue it again the same way. A PR that leaves the queue without merging is fixed and queued the same way. After confirmed `MERGED`, run `done`, which deletes the remote branch itself. A repo that ships its own ceremony (`scripts/ship.sh`) uses it from inside `$DEST`.

## Inspect

```bash
"$WT" ls            # worktrees of the current repo
"$WT" ls --all      # every repo under the worktree root
```

## Finish

```bash
"$WT" done <name> --repo <repo-dir>
```

Whoever submits the merge owns it until the PR state reads `MERGED`, or reads closed and is dropped with `done --force`, then runs `done` for its worktree in that turn. Refuses a dirty worktree. Queued, open or unreadable PRs retain the remote branch and worktree, even with `--force`. A PR closed without merge is refused unless `--force`, which drops the worktree and local branch and keeps the remote branch. A confirmed merged PR permits remote branch deletion before teardown. A clean worktree with no PR counts as landed once a fresh fetch shows its head on `origin/<base>`; its remote branch goes too, unless that holds commits the base branch does not, as after a rebase. Then fetches the base branch and fast-forwards the primary checkout to `origin/<base>` when it is on a clean base branch, and names the blocker otherwise. Deletes the local branch when it is on the remote base branch or a PR into it merged at the branch's current head; otherwise keeps it and says so. `--force` overrides the dirty, closed without merge and local branch checks only. `--pushed` is for parked work: it skips the pull request checks, removes a clean worktree and its local branch once origin holds the worktree head, and keeps the remote branch; any other head is refused, and it does not combine with `--force`.

## Base-direct

When the operator explicitly asks to work on the base branch directly, skip this skill for that task: `git pull --ff-only` in the primary checkout, commit only touched files, push.

## Settings

`WT_BASE_BRANCH` names the base branch every worktree is cut from, compared against and synced back into; default `dev`. `WORKTREE_ROOT` overrides `~/dev/worktrees`; `"$WT" root` prints the active value.

With `AGENTIHOOKS_LAB_REMOTE` set to a CI lab URL whose repository name matches `origin`'s and whose owner, when named, matches `origin`'s owner, `new` and `tmp` give the primary checkout a `lab` remote at that URL and a credential helper that reads `AGENTIHOOKS_LAB_REMOTE_TOKEN`, so every worktree of the repository can push to the lab. Ownerless mirrors, local paths and `file://` URLs match on the repository name alone. A failure prints `wt: the lab remote was not set in <repo>` and the worktree is still created; see `docs/reference/ci-lab.md` ("Workspaces that carry the lab remote").

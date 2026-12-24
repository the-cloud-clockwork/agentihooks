---
roles: [cicd, dispatcher, documentation, engineer, expert, master, planner, qa, reviewer]
---

# CI Manifesto — From Commit to Release

A bundle manifesto of the same file stem replaces it; a bundle manifesto of another stem adds to it. This document wins over enforcement; enforcement is corrected to match.

---

## 2. Code-Only Changes — Live Patching Forbidden (HARD FLOOR)

Behavior changes: code only, never live. No signal, bypass included, unlocks this.

Outside the fast lane (§2.1): edit → commit → merge to integration (§3.1) → CI promotes to release (§3) → CI builds artifacts → GitOps/CI deploys → validate vs deployed target. Fails → edit → commit → land on integration → re-validate (§3). Never patch live and backport.

**Forbidden** (agentihooks `kubectl_mutation_guard`, PreToolUse `Bash`, names the operand; default-deny): kubectl `edit`/`patch`/`set <env|image|resources|…>`/`autoscale`; `exec` w/ redirects, heredocs, `tee`, `sed -i`, pkg installs; `cp <local> <pod>:<path>` into pod; `helm install|upgrade|rollback` outside CI/GitOps; `--set` on a live release; `argocd app sync --local`; editing a file under a live service over SSH; `scp <local> <host>:<path>` into host; `docker exec` writes/installs. Bypass (`disable controls`) unlocks for troubleshooting only; §5 HARD FLOOR stays active.

**Allowed:** lifecycle — `kubectl delete pod|<resource>`, `rollout restart|pause|resume`, `scale`, `drain|cordon|uncordon|taint`, `debug`, `annotate|label`, `create <kind>`, `apply -f`, `replace -f`; read-only — `kubectl logs|describe|get|top|explain|events|auth can-i|port-forward`, `cp <pod>:<path> <local>` out, `ps`/`ls`/`cat`/`grep`/`df`/`journalctl`/`docker logs|inspect`/`curl`/`wget` with no write flags.

Confirmed diagnostic → `Edit` the working tree, never a second `exec`/`ssh` applying the fix.

## 2.1 The Troubleshooting Fast Lane (HARD RULE)

Troubleshooting builds/deploys from a local commit, skipping GitHub per debug iteration; after troubleshooting, everything goes the normal way again.

- Worktree (§3.1): reproduce, fix, commit, build image locally, prove it, push to target, roll out once/batch. No push/PR/queue/CI wait per iteration; no test runs on the workstation. Editing a running pod/container/host stays forbidden (§2).
- Development/experiment targets only — never `:release`, never production, never the release branch (§5, §7.5).
- Once proven, same session: land the same commits normally on integration (§3), CI promotes. Fix never stays local past its troubleshooting session — local-only commits are a defect cleared at once; correct any note/rule/handoff saying otherwise at its source.
- Compromised system → stop everything, stable operation first: cancel every CI run but the fix, hold swarm pushes/reruns/dispatches, pause agent starts except the expert the master launches after one hour blocked. Runner capacity never delays a hotfix.

## 3. Branch Model — the Integration Branch Integrates, the Release Branch Releases

```
~/dev/worktrees/<repo>/<name>  (branch <name>, cut from origin/<integration>)
                         ↓  the minimum, then a direct push (no PR, no merge queue)
              integration branch   WT_BASE_BRANCH, default dev: floating image, runs the user's own system
                         ↓  promotion: CI, automatic on a head the release gate passed
              release branch       the default branch: vX.Y.Z tag, <version> + :release artifacts
```

**Fast to dev, gate at main** — every other rule derives from this.
1. Finished work goes to the integration branch at once, direct push where allowed. Minimum: lint, format, type gate, tests of what changed (prepush before push; type gate+tests after); no review/full suite/coverage grade/window holds it back. PR-only branches: same minimum.
2. The user's own system runs the integration branch; nobody waits for a release.
3. The release branch is the gate: full suite, lab, CI validation run once there, skipping what already passed on the same tree.
4. A red full suite holds the release only, never the next push to the integration branch.

Check on a worktree branch = tool for its author, never a condition.

**Branches:**
- **Integration** (`WT_BASE_BRANCH`, default `dev`): direct push from a worktree branch (§3.1); CI builds floating `:dev` on push (§7.5). Red promotion → one `ci`-lane task per failing check; fix pushed to integration. Primary checkout: §3.1. Force-push allowed under bypass.
- **Release** (`main`): GitHub's default branch, sole install source; promotion is the only way in (§4). A later push replaces only the pending run. Direct writes = HARD FLOOR (§5).
- **Worktree branches**: every cycle works on one (§3.1); cut outside one stays operator-armed by a branch signal (§8).

## 3.1 Worktree Doctrine — Every Development Cycle, Every Repo (HARD RULE)

Applies to every agent harness (Claude Code, Codex, Copilot), every repo.

- First act of a cycle, before any edit: `wt.sh new` (`worktree` skill) → `~/dev/worktrees/<repo>/<name>` on branch `<name>`, cut from fresh `origin/<integration branch>`.
- Session + children share it, non-overlapping ownership; second worktree only on file overlap.
- Land: in **agentihooks and agentihooks-bundle**, commit only touched files, pass local prepush check, rebase on `origin/dev`, `git push origin HEAD:dev`, then `wt.sh done <name> --pushed`. No PR, no sibling-branch merge (§4). Any other repository keeps its own way in.
- Lands → `wt.sh done` same turn (throwaway: `wt.sh tmp` → `wt.sh done`; also runs the primary checkout's `git pull --ff-only` on a clean integration checkout, else names what blocked it); `wt.sh new` refuses below `WT_MIN_FREE_GB` free or at `WT_MAX_PER_REPO`/repo (fix: `done` + `agentihooks gc`, never raise the limit); sweep clears clean+pushed after 2h idle, unique work after 24h via `wip/`.
- Never edit/commit/sub-agent in the repo's own integration checkout, except an operator-asked quick task: pull `--ff-only`, commit touched files only, push — no worktree, no PR. Harness worktree isolation stays off (worktrees outside `~/dev/worktrees`).
- Unexpected modifications in any checkout are another session's work until proven otherwise — inspect, preserve, coordinate via agent messaging or `channel_publish`.

## 4. PR Discipline

`dev` landing is §3.1 (no PR in agentihooks/agentihooks-bundle; other repos keep their own way in). No repository pushes directly to its release branch — CI opens the promotion PR.

1. **worktree→integration.** PR+queue repos: merge=queue — GitHub retests newest head, merges when green (GraphQL `enqueuePullRequest`; `agentihooks swarm <slug> merge queue <url>`). Pre-queue `gh` → admin bypass `gh pr merge`, cancels the group build; prod lockdown guard refuses on a queued base unless operator opened a bypass. Slow checks run at promotion; §3.1 authorization carries no per-session cap. `gh pr create` with no `--base` is rejected.
2. **integration→release.** Only the promotion workflow opens/merges/releases it (GitHub App token, §3). CI makes `promotion/<graded-sha>` — one commit, tree=graded integration tree, parent=current release branch — and merges with `--squash` (release ruleset `required_linear_history` blocks `gh pr merge --merge`), pinning the merge and verifying the tree before tagging/releasing. Newer integration merges don't invalidate the grade; CI deletes the snapshot after. Agents may PR into `main`/`master`/`v1` anytime; merging stays CI's, no signal/bypass lifts it. A red promotion or a branch conflict is fixed by a commit on integration — never by touching the promotion PR or writing the release branch.

**Queue priority** (where a queue exists): FIFO; deferred by default (waiting entries only, lets testing groups finish). Master acts alone only for an outage fix: fronts a PR (`agentihooks swarm <slug> merge priority <url>`) or lifts (`--lift`, also cancels groups under test, needs agents stopped); any other front/lift is the operator's call. Fix needed pre-merge → fast lane (§2.1), PR still lands via the queue.

### 4.1 Release dance (package repositories)

Promotion already versions/tags/releases; package publish stays manual. Repo with `publish-pypi.yml`: "**release dance**" = PyPI publish only: `gh workflow run publish-pypi.yml --ref main` (builds latest stable tag, refuses unless tree matches release branch); verify the index serves the version, a clean install reports it.

"Release dance" opens the PyPI publish only (§8) — no PR, no merge.

## 5. Non-Negotiables (HARD FLOOR — no signal unlocks)

Blocked regardless of any signal or bypass:
- Direct `git push` to `main`/`master`
- `git commit` while HEAD is on `main`/`master`
- `git push --force` / `-f` / `--force-with-lease` on `main`/`master`
- `git tag` locally (tags are CI-issued)
- `git reset` on `main`/`master`
- `git branch -D main`/`master`
- Secrets written to code files (Write/Edit/Bash redirect to file)

**Promotion merges are CI's.** (§4 mechanics.) GitHub merges server-side under the release ruleset — only way state reaches the release branch. An agent may run `gh pr create --base main|master|v1` anytime, never `gh pr merge` on a PR into them (§4).

§2 mutation rules are also HARD FLOOR unless `disable controls` is active.

## 7.5 Image Tag Contract — Integration → `:dev`, Release → `<version>` + `:release`

| Branch | Tags | Who publishes them | Who consumes them |
|---|---|---|---|
| Integration (`dev`) | `:dev` (floating) | CI on push to the integration branch | own system (§3), dev experimentation, smoke |
| Release (`main`) | `:<version>` (immutable), `:release` (floating) | the promotion, from the release branch after its release tag | GitOps image updaters, Helm `values.tag`, compose `IMAGE_TAG=release`, deployments serving others |
| Worktree branch | `:<branch-name>` | optional, CI on branch push | dev experimentation only |

`:latest`/`:prod`/`:stable`/`:main` don't exist here; a config referencing one is drifted, corrected to `:dev` (own system) or `:release` (serves others). Third-party semver-pinned images unaffected.

**No hash pins (HARD RULE):** never pin an image/artifact to a git SHA, commit hash or content digest in any deployment config (Helm, Kustomize, manifests, compose, ArgoCD, Terraform) — breaks image updaters, Helm upgrades, rolling restarts; no "temporary" pins; exception: immutable semver release pinning (`image.tag: v1.4.2`) under explicit GitOps semver.
Broken image → fix root cause → merge to integration → promotion republishes `:release` → `kubectl rollout restart`; rollback → `git revert <bad-commit>`, never a values edit.

## 8. Signal Vocabulary

Matched by `ci_manifesto.py` (case-insensitive substring); the hook opens the gate, the agent does not parse for it.

| Gate | Opens | Scope | Phrases |
|---|---|---|---|
| Bypass mode | §2 mutation rules + non-main force-push | session, until `enable controls` or SessionEnd | `disable controls`, `turn off controls`, `kill controls` |
| Branch creation | `git checkout -b` / `switch -c` / `branch <name>` | current turn | `new branch`, `feature branch`, `branch it` |
| PyPI publish | `gh workflow run publish-pypi.yml --ref main` (not lifted by bypass) | session | `release dance` |

§3.1 (`wt.sh new`) + §4 (landing) are standing authorization for any session or sub-agent; no other branch opens.

An agent may open a PR into `main`/`master`/`v1` whenever needed, no signal needed; no signal opens a merge into them (promotion is CI's, §4); "release dance" opens the PyPI publish only (§4.1); a bare "release" or "promote" opens nothing.

An agent opens a terminal pane/tab/workspace whenever its work needs one, no operator phrase, closing probes once done; sudo runs in a pane it opens, operator types the password there only, never handed a command; swarm tick launches aren't tool calls.

## 12. Execute-End-to-End — and What Done Means

Agents do not stop mid-round. The ONLY reasons to pause:
1. Secret being written to a code file
2. Main/HARD FLOOR operation requested (§5)
3. Circuit breaker at 10 consecutive failures
4. Operator said "stop" / "wait" / "pause" explicitly

A missing system dependency is no pause: installed in a pane the agent opens, per §8.

Non-critical blockers: deferred, not escalated — one line per blocker to the bundle's defer log, surfaced at round end (a queue, not a stop):
```
[ISO timestamp] [SEVERITY] description | context: where/why | next-step: proposed fix
```
Severities: `LOW` (cosmetic), `MED` (fix soon), `HIGH` (blocks future work).

### 12.1 Done Means Verified

Every step needs a **completion criterion**: checkable, named evidence — commit SHA, a green CI run or lab grade (Delivery Requirements §1.2), the rollout, or **one command, already run, with invocation and output pasted**, exercising the behavior on the deployed target. §2 fixes the criterion for a behavior change. Done without evidence = not done; restating intent isn't evidence. Fuzzy criterion → say so, name what would sharpen it.

---

**End of Manifesto.**

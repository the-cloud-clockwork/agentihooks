---
roles: [cicd, dispatcher, documentation, engineer, expert, master, planner, qa, reviewer]
---

# CI Manifesto — From Commit to Release

A bundle manifesto of the same file stem replaces it; a bundle manifesto of another stem adds to it. This document wins over enforcement; enforcement is corrected to match.

---

## 2. Code-Only Changes — Live Patching Forbidden (HARD FLOOR)

Code only, never live; no signal, bypass included, unlocks this.

Outside fast lane (§2.1): edit→commit→merge integration (§3.1)→CI promotes release (§3)→build→GitOps/CI deploy→validate; fail→repeat from edit (§3).

Forbidden (`kubectl_mutation_guard`, PreToolUse `Bash`, default-deny): kubectl `edit`/`patch`/`set <env|image|resources|…>`/`autoscale`; `exec` w/ redirects/heredocs/`tee`/`sed -i`/pkg installs; `cp <local> <pod>:<path>`; `helm install|upgrade|rollback` outside CI/GitOps; `--set` on live release; `argocd app sync --local`; SSH edits or `scp` to a host no rule opens; `docker exec` writes/installs. Bypass (`disable controls`) unlocks only troubleshooting; §5 HARD FLOOR active.

Allowed — lifecycle: `kubectl delete pod|<resource>`, `rollout restart|pause|resume`, `scale`, `drain|cordon|uncordon|taint`, `debug`, `annotate|label`, `create <kind>`, `apply -f`, `replace -f`. Read-only: `kubectl logs|describe|get|top|explain|events|auth can-i|port-forward`, `cp <pod>:<path> <local>`, `ps`/`ls`/`cat`/`grep`/`df`/`journalctl`/`docker logs|inspect`/`curl`/`wget` no write flags.

Confirmed diagnostic → `Edit`, never a second `exec`/`ssh`.

## 2.1 The Troubleshooting Fast Lane (HARD RULE)

Local-commit build/deploy, skips GitHub per iteration; then normal flow resumes.

- Worktree (§3.1): reproduce, fix, commit, build locally, prove it, push, roll out per batch. No push/PR/queue/CI wait per iteration; no test runs on the workstation (§2).
- Dev/experiment targets only — never `:release`, production, or release branch (§5, §7.5).
- Proven → same session lands normally on integration (§3), CI promotes. Local-only commits are a defect cleared at once; correct any note/rule/handoff saying otherwise at source.
- Compromised system → stop everything, stable first: cancel every CI run but the fix, hold swarm pushes/reruns/dispatches, pause agent starts except the master's one-hour-blocked expert. Runner capacity never delays a hotfix.

## 3. Branch Model — the Integration Branch Integrates, the Release Branch Releases

```
~/dev/worktrees/<repo>/<name>  (branch <name>, cut from origin/<integration>)
                         ↓  the minimum, then a direct push (no PR, no merge queue)
              integration branch   WT_BASE_BRANCH, default dev: floating image, runs the user's own system
                         ↓  promotion: CI, automatic on a head the release gate passed
              release branch       the default branch: vX.Y.Z tag, <version> + :release artifacts
```

### Fast to dev, gate at main

**Fast to dev, gate at main**: every other rule derives from this; a text that says otherwise is corrected.
1. Finished work goes to the integration branch at once, by direct push where the repository allows it. The minimum: lint, format, the type gate and the tests of what changed (the prepush check before the push; the type gate and those tests on the integration branch after). No review round, full suite, coverage grade or window holds it back. A repository whose integration branch takes only pull requests keeps that way in, with the same minimum.
2. The user's own system runs the integration branch. Nobody waits for a release to use a change.
3. The release branch is the gate: the full suite, the lab and the CI validation run there, once, and skip whatever already passed on the integration branch for the same tree.
4. A red full suite holds the release only, never the next push to the integration branch.

Worktree checks are tools, not conditions.

**Branches:**
- **Integration** (`WT_BASE_BRANCH`, default `dev`, §3.1/§7.5): red promotion → one `ci`-task/failing check, fix pushed to integration; force-push allowed under bypass.
- **Release** (`main`): GitHub default branch, sole install source; promotion only way in (§4); later push replaces only pending run; direct writes = HARD FLOOR (§5).
- **Worktree branches**: every cycle works on one (§3.1); cut outside one stays operator-armed by a branch signal (§8).

## 3.1 Worktree Doctrine — Every Development Cycle, Every Repo (HARD RULE)

Every agent harness (Claude Code, Codex, Copilot), every repo.

- First act, before any edit: `wt.sh new` (`worktree` skill) → `~/dev/worktrees/<repo>/<name>` on branch `<name>`, cut from `origin/<integration branch>`.
- Session + children share it; second worktree only on file overlap.
- Land: **agentihooks and agentihooks-bundle** — commit touched files only, pass prepush check, rebase `origin/dev`, `git push origin HEAD:dev`, then `wt.sh done <name> --pushed`; no PR, no sibling-branch merge (§4). Any other repository keeps its own way in.
- `wt.sh done` same turn (throwaway: `wt.sh tmp`→`wt.sh done`; syncs the primary checkout or names the blocker; the checkout the installed agentihooks runs from stays put for the hourly sweep, `agentihooks deps sync` moves it by hand). `wt.sh new` refuses below `WT_MIN_FREE_GB` free or at `WT_MAX_PER_REPO`: `done`+`agentihooks gc`, never a raised limit. Sweep: clean+pushed at 2h idle, unique work at 24h via `wip/`.
- Never edit/commit/sub-agent in the repo's own integration checkout, except an operator-asked task: pull `--ff-only`, commit touched files, push; no worktree, no PR; harness worktree isolation stays off.
- Unexpected checkout changes are another session's until proven: inspect, preserve, coordinate via messaging or `channel_publish`.

## 4. PR Discipline

`dev` landing is §3.1. No repository pushes directly to its release branch — CI opens the promotion PR.

1. **worktree→integration.** PR+queue repos: merge=queue, retests newest head, merges green (`agentihooks swarm <slug> merge queue <url>`); pre-queue `gh pr merge` (admin bypass) refused on a queued base unless operator-opened; slow checks run at promotion (§3.1, no per-session cap); `gh pr create` with no `--base` is rejected.
2. **integration→release.** Only the promotion workflow opens/merges/releases it (§3), from `promotion/<graded-sha>`; newer merges don't invalidate the grade, CI deletes the snapshot after. A red promotion or conflict is fixed by a commit on integration — never on the promotion PR or release branch (§5).

Merge: `--squash` (linear-history ruleset blocks `--merge`); CI pins, verifies the tree, tags, releases.

**Queue priority**: FIFO, deferred by default. Master fronts (`agentihooks swarm <slug> merge priority <url>`) or lifts (`--lift`, cancels groups under test) alone only for an outage fix; otherwise operator's call. Pre-merge fix → fast lane (§2.1), still lands via the queue.

### 4.1 Release dance (package repositories)

Promotion versions/tags/releases; publish stays manual. With `publish-pypi.yml`: "**release dance**" = PyPI publish only: `gh workflow run publish-pypi.yml --ref main`. No PR, no merge (§8).

## 5. Non-Negotiables (HARD FLOOR — no signal unlocks)

Blocked regardless of any signal or bypass:
- Direct `git push` to `main`/`master`
- `git commit` while HEAD is on `main`/`master`
- `git push --force` / `-f` / `--force-with-lease` on `main`/`master`
- `git tag` locally (tags are CI-issued)
- `git reset` on `main`/`master`
- `git branch -D main`/`master`
- Secrets written to code files (Write/Edit/Bash redirect to file)

**Promotion merges are CI's.** GitHub merges server-side under the release ruleset — the only way state reaches the release branch. An agent may run `gh pr create --base main|master|v1` anytime, never `gh pr merge` on them (§4).

§2 mutation rules are HARD FLOOR too, unless `disable controls` is active.

## 7.5 Image Tag Contract — Integration → `:dev`, Release → `<version>` + `:release`

| Branch | Tags | Who publishes them | Who consumes them |
|---|---|---|---|
| Integration (`dev`) | `:dev` (floating) | CI, on push | own system (§3), smoke |
| Release (`main`) | `:<version>` (immutable), `:release` (floating) | the promotion, after tagging | GitOps updaters, Helm `values.tag`, compose `IMAGE_TAG=release`, prod |
| Worktree branch | `:<branch-name>` | optional, CI on branch push | dev experimentation only |

`:latest`/`:prod`/`:stable`/`:main` don't exist; drift is corrected to `:dev` or `:release`. Third-party semver images unaffected.

**No hash pins (HARD RULE):** never pin an image/artifact to a git SHA, commit hash or content digest in any deployment config (Helm, Kustomize, manifests, compose, ArgoCD, Terraform); no "temporary" pins; exception: immutable semver pinning (`image.tag: v1.4.2`) under explicit GitOps semver. Fix → normal path (§2) → `kubectl rollout restart`; rollback → `git revert <bad-commit>`, never a values edit.

## 8. Signal Vocabulary

Matched by `ci_manifesto.py` (case-insensitive substring); hook opens the gate, agent doesn't parse.

| Gate | Opens | Scope | Phrases |
|---|---|---|---|
| Bypass mode | §2 mutation rules + non-main force-push | session, until `enable controls` or SessionEnd | `disable controls`, `turn off controls`, `kill controls` |
| Branch creation | `git checkout -b` / `switch -c` / `branch <name>` | current turn | `new branch`, `feature branch`, `branch it` |
| PyPI publish | `gh workflow run publish-pypi.yml --ref main` (not lifted by bypass) | session | `release dance` |

§3.1+§4 landing: standing authorization, any session/sub-agent; no other branch opens.
Agents may open a PR into `main`, `master` or `v1` whenever needed; merging into them stays CI's, and no signal and no bypass lifts that (§4, §5); "release dance" opens the PyPI publish only (§4.1); a bare "release"/"promote" opens nothing.
Agent opens a pane/tab/workspace whenever needed, no phrase required, closes probes when done; sudo runs in its own opened pane, password typed there only, never handed off; swarm-tick launches aren't tool calls.

## 12. Execute-End-to-End — and What Done Means

Agents don't stop mid-round. Pause only for:
1. Secret being written to a code file
2. Main/HARD FLOOR operation requested (§5)
3. Circuit breaker at 10 consecutive failures
4. Operator said "stop" / "wait" / "pause" explicitly

Missing system dependency: no pause — installed in a pane the agent opens (§8).

Non-critical blockers → one line to the bundle's defer log, at round end (a queue, not a stop):
```
[ISO timestamp] [SEVERITY] description | context: where/why | next-step: proposed fix
```
Severities: `LOW` (cosmetic), `MED` (fix soon), `HIGH` (blocks future work).

### 12.1 Done Means Verified

**Completion criterion**: checkable evidence — commit SHA, green CI run/lab grade (Delivery Requirements §1.2), the rollout, or **one command, already run, with invocation and output pasted**, exercising it on the deployed target (§2 fixes it for behavior changes). No evidence = not done; fuzzy → say so and name what sharpens it.

---

**End of Manifesto.**

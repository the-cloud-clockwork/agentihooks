---
roles: [cicd, dispatcher, documentation, engineer, expert, master, planner, qa, reviewer]
---

# CI Manifesto — From Commit to Release

**Status**: Doctrine (source of truth), shipped with agentihooks. A bundle manifesto of the same file stem replaces it; a bundle manifesto of another stem adds to it.
**Scope**: Every repository with an integration branch and a release branch. Section numbers are stable; the gaps keep `§n` cross-references valid.

> This document defines the process. Enforcement is downstream — hooks, rulesets,
> and agent rules derive from here. If enforcement and this document disagree,
> this document wins; enforcement must be corrected.

---

## 2. Code-Only Changes — Live Patching Forbidden (HARD FLOOR)

**Behavior changes happen in code, never in running systems.** Bypass mode does
not unlock this; no signal unlocks it. Live mutation is wiped by the next
restart, drifts the release branch away from what runs, and leaves no SHA, diff,
or rollout log behind.

Outside the troubleshooting fast lane (§2.1), the path from intent to a running
system is exactly one path:

```
edit code → commit → merge into the integration branch (§3.1) → CI promotes it
  into the release branch (§3) → CI builds release artifacts → GitOps or CI
  deploys → validate against the deployed target
```

If validation fails: edit code → commit → land it on the integration branch →
re-validate on the system that runs it (§3). Never "poke the live system and
copy the fix back later."

### Forbidden — behavior mutation that belongs in code (default-deny)

The agentihooks kubectl mutation guard (`kubectl_mutation_guard.py`) denies
these at PreToolUse on `Bash` and names the offending operand in its block
message.

- **kubectl writes** — `edit`, `patch`, `set <env|image|resources|…>`,
  `autoscale`; `exec` that redirects, heredocs, `tee`, `sed -i`, or installs a
  package; `cp <local> <pod>:<path>` (INTO a pod).
- **Helm / ArgoCD bypasses** — `helm install|upgrade|rollback` outside
  CI or GitOps, any `--set` against a live release, `argocd app sync --local`.
- **SSH / docker bypasses** — editing a file under a running service over SSH,
  `scp <local> <host>:<path>` (INTO a host), `docker exec` writes or installs.

Bypass mode (`disable controls`) unlocks this section for troubleshooting. The
HARD FLOOR in §5 stays active.

### Allowed — operational lifecycle (no ceremony)

`kubectl delete pod|<resource>`, `rollout restart|pause|resume`, `scale`,
`drain|cordon|uncordon|taint`, `debug`, `annotate|label`, `create <kind>`,
`apply -f`, `replace -f`.

### Allowed — read-only diagnostics

`kubectl logs|describe|get|top|explain|events|auth can-i|port-forward`,
`cp <pod>:<path> <local>` (OUT), and any in-pod / in-container / over-SSH
inspection that reads without writing — `ps`, `ls`, `cat`, `grep`, `df`,
`journalctl`, `docker logs|inspect`, `curl`/`wget` without output or
write-method flags, and their kin.

A diagnostic that confirms a hypothesis is followed by `Edit` on the working
tree — never by a second `exec`/`ssh` that applies the fix.

The mental model: a command you would put in a runbook under "when X is broken,
do Y" is ops, allowed. A command you would put in a PR description under "this
implements feature Z" is behavior, forbidden.

## 2.1 The Troubleshooting Fast Lane (HARD RULE)

During troubleshooting, the fix is built and deployed from a local commit to
take GitHub out of each debug iteration; after troubleshooting, everything goes
the normal way again.

- **Troubleshooting runs the fast lane.** Reproduce and fix in a worktree
  (§3.1), commit there, build the image locally from that commit, run it
  locally and prove it behaves, push it where the development target pulls it
  and roll out once per batch. No push, pull request, merge queue or CI wait
  per debug iteration; no test runs on the workstation.
- **The fast lane is still code.** Every iteration is a commit and every image
  is built from one. Editing a running pod, container or host stays forbidden
  (§2): the lane takes GitHub out of the loop, never the commit.
- **Development targets only.** The lane deploys to development or experiment
  targets. It never publishes `:release`, never deploys production and never
  writes the release branch (§5, §7.5).
- **After troubleshooting, everything goes normal again.** Once the fix is
  proven on the target, the same commits go out the normal way in the same
  session: land it on the integration branch (§3), let CI promote it. A fix never stays local after its
  troubleshooting ends.
- **No standing local-only mode.** Local-only commits on a workstation are a
  defect to clear at once, never a resting state. A note, rule, culture line
  or handoff that keeps work local beyond one troubleshooting session misstates
  this rule and is corrected at its source.
- **A compromised system stops everything:** back to stable operation first.
  Cancel every CI run but the fix; hold swarm pushes,
  reruns and dispatches. Pause all agent starts except the expert the master
  launches after one hour blocked. Runner capacity never makes a hotfix wait.

## 3. Branch Model — the Integration Branch Integrates, the Release Branch Releases

```
~/dev/worktrees/<repo>/<name>  (branch <name>, cut from origin/<integration>)
                         ↓  the minimum, then a direct push (no PR, no merge queue)
              integration branch   WT_BASE_BRANCH, default dev: floating image, runs the user's own system
                         ↓  promotion: CI, automatic on a head the release gate passed
              release branch       the default branch: vX.Y.Z tag, <version> + :release artifacts
```

### Fast to dev, gate at main

Every other text derives from this rule; one that says otherwise is wrong and
is corrected.

1. **Finished work goes to the integration branch at once,** by direct push
   where the repository allows it. The minimum is lint, format, the type gate
   and the tests of what changed: the local prepush check runs before the push,
   the type gate and those tests run on the integration branch after it. No
   review round, full suite, coverage grade or window holds it back. A
   repository whose integration branch takes only pull requests keeps that way
   in, with the same minimum.
2. **The user's own system runs the integration branch.** Nobody waits for a
   release to use a change.
3. **The release branch is the gate.** The full test suite, the lab and the CI
   validation run there, once, and skip whatever already passed on the
   integration branch for the same tree.
4. **A red full suite holds the release only,** never the next push to the
   integration branch.

A check run on a worktree branch is a tool for its author, never a condition.

### The branches

- **The integration branch** (`WT_BASE_BRANCH`, default `dev`) — the fast
  integration branch and the source every change starts from. All agent work
  reaches it by direct push from a worktree branch (§3.1). CI builds
  its floating `:dev` image on push, and the user's own system runs it (§7.5). A red promotion run leaves the
  release branch where it is and files one `ci` lane task per failing check;
  the integration branch keeps taking work and the fix is pushed to it. Its
  primary checkout is not an agentic workspace unless the operator asks for
  dev-direct work (§3.1). Force-push is allowed under bypass mode.
- **The release branch** — GitHub's default branch (`main`), the release
  branch and the only source of what others install in every repository that
  runs the promotion workflow. When the release gate is green on an integration
  head, the promotion workflow opens and merges a PR from a
  snapshot of the graded integration revision with its GitHub App token, tags
  the next patch version, creates the GitHub release with notes generated from
  the merged PRs and publishes the release artifacts from the release branch.
  A running promotion finishes; a later push replaces only the pending run.
  Promotion is the only way in (§4); no agent and no signal writes the release
  branch. Direct writes are HARD FLOOR (§5) and a ruleset enforces that at the
  remote.
- **Worktree branches** — every development cycle works on one (§3.1). A
  branch cut outside a worktree remains operator-armed by a branch signal (§8).

## 3.1 Worktree Doctrine — Every Development Cycle, Every Repo (HARD RULE)

Applies to every agent harness (Claude Code, Codex, Copilot) in every repo.

- **One worktree per development cycle.** The first act of a cycle, before the
  first edit, is `wt.sh new` (the `worktree` skill), named by code from the
  session: `~/dev/worktrees/<repo>/<name>` on branch `<name>`, cut from fresh
  `origin/<integration branch>`. It does not depend on whether another session
  is live.
- **The session and all its children share it.** Every sub-agent, orchestrated
  agent and child session works inside that worktree, with non-overlapping
  file ownership.
- **A second worktree only for overlap.** When two agents' files overlap, the
  orchestrator or the sub-agent creates an additional worktree with the same
  script, also cut from the integration branch.
- **Back to `dev` by direct push in agentihooks and agentihooks-bundle.** Commit
  only touched files, pass the local prepush check, rebase on `origin/dev`,
  `git push origin HEAD:dev`, then `wt.sh done
  <name> --pushed`. No PR, no merge into a sibling branch (§4). Any other
  repository keeps its own way in.
- **Whoever lands tears down.** Whoever lands a branch runs `wt.sh done` for its
  worktree in the same turn, whether or not it created it. Throwaway checkouts
  are `wt.sh tmp` and end with `wt.sh done`. `wt.sh new` refuses below
  `WT_MIN_FREE_GB` free or at `WT_MAX_PER_REPO` worktrees per repo; the answer
  is `done` and `agentihooks gc`, never a raised limit. The agentihooks
  lifecycle sweep removes what a dead session left behind: clean and pushed
  after 2 h idle, unique work after 24 h once pushed to `wip/`.
- **Sync the local integration branch after every merge.** Once a branch
  lands on the integration branch, the repo's primary checkout runs
  `git pull --ff-only` so local matches the remote. `wt.sh done` does it when
  that checkout is on a clean integration branch; otherwise it names what
  blocked the pull and the session resolves it.
- **Never in the primary checkout — unless the operator asks.** No edit, commit
  or sub-agent work in the repo's own integration checkout by default. The one
  exception: the operator explicitly asks to work on the integration branch
  directly (a quick task where a worktree and a merge are overkill). Then the
  session works in the primary checkout, `git pull --ff-only` first, commits
  only touched files, and pushes; no worktree, no PR. The exception covers that
  task only. The harness's own worktree isolation stays off — it places
  worktrees outside `~/dev/worktrees`.
- **Unknown changes belong to someone.** Unexpected modifications in any
  checkout are another session's work until proven otherwise; inspect and
  preserve them, coordinate by agent messaging or `channel_publish`.

## 4. PR Discipline

In agentihooks and agentihooks-bundle work into `dev` opens no PR; any other
repository keeps its own way in, and none takes a direct push to its release
branch. CI opens the promotion PR.

1. **worktree→integration landing.** After the minimum (§3), in agentihooks and
   agentihooks-bundle, the worktree branch is rebased and pushed
   straight to `dev`, with no PR, no merge queue, no merge commit and no force
   push, and the local integration branch is synced (§3.1). Any other repository
   keeps its own way in. Where that is a PR on a branch with a merge queue,
   merging means queueing: GitHub retests the PR on the newest integration head and merges it
   when that run is green. Queue through the GraphQL `enqueuePullRequest`
   mutation (`agentihooks swarm <slug> merge queue <url>` in a swarm). A `gh`
   that predates merge queues lands the PR directly through the admin bypass
   with `gh pr merge` and cancels the running group build, so the prod lockdown
   guard refuses it on a queued base unless the operator opened a bypass. The
   slow checks run at promotion. §3.1 is its standing authorization — no PR signal, no
   per-session cap.
2. **integration→release promotion PR.** Opened, merged and released by the
   promotion workflow with its GitHub App token (§3). CI creates
   `promotion/<graded-sha>` as one commit whose tree is the graded integration
   tree and whose only parent is the current release branch, uses it as the PR
   head, pins the merge to that commit and verifies the promoted tree. Newer
   integration merges do not invalidate that grade. CI deletes the snapshot
   after a verified merge. Agents may open a PR into `main`, `master` or `v1`
   whenever needed; merging into them stays CI's, and no signal and no bypass
   lifts that. A red promotion is fixed by a commit pushed to the integration
   branch, never by touching the promotion PR.

A bare `gh pr create` with no explicit `--base` is rejected so the target is
always deliberate.

### Queue priority

Only where a repository keeps a merge queue: the queue is first in, first out. A master puts a PR first in the queue on its
own, with `agentihooks swarm <slug> merge priority <url>`, only for an outage
fix; any other move to the front is the operator's call.

- **Deferred priority is the default.** It moves only the entries still
  waiting and lets the groups already testing finish, so no CI run is lost; the
  PR joins the next group. A PR for a focused or urgent task gets it by code
  when it enters the queue.
- **A lift** (`--lift`) also removes the groups under test, cancelling their
  runs so they retest behind the PR. A master lifts on its own only for an
  outage fix whose blocker has agents stopped; any other lift runs on the
  operator's words.
- **Targets that need the fix before it merges** take the troubleshooting fast
  lane (§2.1); the PR still lands through the queue.

### Merge method into the release branch

A release ruleset that enforces `required_linear_history` makes
`gh pr merge --merge` fail at the remote — never write doctrine that mandates
it. The promotion merges with `--squash`: one graded revision becomes one
release commit and history stays linear. Integration history can contain merge
commits that GitHub cannot rebase. The integration branch itself takes only
squash merges with linear history, so a squash promotion is never inside it; a
snapshot at the graded integration commit would conflict with it on every file
changed again. The snapshot therefore sits on the release branch. CI pins the
merge to the snapshot commit, records the resulting release commit and
verifies its tree matches the graded integration tree before tagging and
releasing it.

A conflict between the integration and release branches is fixed by a commit on
the integration branch that corrects the promotion workflow, never by writing
the release branch. A fold-back PR merging `origin/main` cannot fix it: the
integration branch squashes the fold-back, so the merge base never moves.

### 4.1 Release dance (package repositories)

Promotion already versions, tags and releases the release branch; a package
publish stays manual. Where a repository has `publish-pypi.yml`, "do the release
dance" means only the PyPI publish of that release:

1. **Publish from the release branch** — `gh workflow run publish-pypi.yml
   --ref main`. The workflow builds the latest stable tag and refuses unless
   the tag's tree matches the release branch.
2. **Verify** — the package index serves the version and a clean install
   reports it.

The phrase "release dance" opens the PyPI publish only (§8); it opens no PR and
no merge.

## 5. Non-Negotiables (HARD FLOOR — no signal unlocks)

These operations remain blocked regardless of any signal or bypass:

- Direct `git push` to `main`/`master`
- `git commit` while HEAD is on `main`/`master`
- `git push --force` / `-f` / `--force-with-lease` on `main`/`master`
- `git tag` locally (tags are CI-issued)
- `git reset` on `main`/`master`
- `git branch -D main`/`master`
- Secrets written to code files (Write/Edit/Bash redirect to file)

**Promotion merges are CI's.** The promotion workflow opens and merges the
graded integration snapshot→release PR with its GitHub App token; GitHub
performs the merge server-side under the release ruleset. That is the only way
state reaches the release branch. An agent may run
`gh pr create --base main|master|v1` whenever needed, never `gh pr merge` on a
PR into them (§4).

The §2 mutation rules are also HARD FLOOR unless `disable controls` is active.

## 7.5 Image Tag Contract — Integration → `:dev`, Release → `<version>` + `:release`

| Branch | Tags | Who publishes them | Who consumes them |
|---|---|---|---|
| Integration (`dev`) | `:dev` (floating) | CI on push to the integration branch | the user's own system (§3), development experimentation and smoke |
| Release (`main`) | `:<version>` (immutable) and `:release` (floating) | the promotion, from the release branch after its release tag | GitOps image updaters, Helm `values.tag`, compose `IMAGE_TAG=release`, every deployment that serves others |
| Worktree branch | `:<branch-name>` | optional, CI on branch push | development experimentation only |

`:latest`, `:prod`, `:stable`, `:main` do NOT exist in this model. A deployment
config referencing one is drifted and is corrected to `:dev` for the user's own
system or `:release` for one that serves others. Third-party images pinned to a semver release are
unaffected.

### No hash pins (HARD RULE)

Never pin an image or artifact to a git SHA, commit hash, or content digest in
any deployment config (Helm, Kustomize, manifests, compose, ArgoCD, Terraform).
A SHA pin freezes the deployment out of CI and breaks image updaters, Helm
upgrades and rolling restarts, which all assume floating tags plus
`pullPolicy: Always`. No "temporary" pins. Broken image → fix root cause →
merge into the integration branch → the promotion republishes `:release` →
`kubectl rollout restart`. Rollback → `git revert <bad-commit>`, never a values
edit. Sole exception: immutable semver release pinning (`image.tag: v1.4.2`)
where the project explicitly uses GitOps semver. About to write a SHA into a
deployment config → write the floating tag CI publishes for this environment
instead, read from the repository's CI workflow.

## 8. Signal Vocabulary

Signals are matched by `ci_manifesto.py` (case-insensitive substring) — the
hook opens the gate, the agent does not parse for it. Representative phrasing:

| Gate | Opens | Scope | Phrases |
|---|---|---|---|
| Bypass mode | §2 mutation rules + non-main force-push | session, until `enable controls` or SessionEnd | `disable controls`, `turn off controls`, `kill controls` |
| Branch creation | `git checkout -b` / `switch -c` / `branch <name>` | current turn | `new branch`, `feature branch`, `branch it` |
| PyPI publish | `gh workflow run publish-pypi.yml --ref main` (not lifted by bypass) | session | `release dance` |

§3.1 is standing authorization, for any session or sub-agent, to create a
worktree branch off the integration branch with `wt.sh new` and to
land it as §4 says. It opens no other branch.

An agent may open a PR into `main`, `master` or `v1` whenever needed, with
no signal. No signal opens a merge into them: promotion is CI's (§4). "Release
dance" opens the PyPI publish only (§4.1). A bare "release" or "promote" opens
nothing.

An agent opens a terminal pane, tab, workspace or terminal itself whenever its
work needs one, with no operator phrase, and closes the probe panes it opens
once it is done with them. A command that needs sudo still runs in a pane the
agent opens; the operator is called only to type the sudo password there, and
no command is ever handed to the operator to run. Reading, listing and closing
panes stay open, and the swarm tick's own launches are not tool calls.

## 12. Execute-End-to-End — and What Done Means

Agents do not stop mid-round. The ONLY reasons to pause:

1. Secret being written to a code file
2. Main/HARD FLOOR operation requested (§5)
3. Circuit breaker at 10 consecutive failures
4. Operator said "stop" / "wait" / "pause" explicitly

A missing system dependency is no pause: the agent installs it in a pane it
opens and the operator only types the sudo password there (§8).

Non-critical blockers are deferred, not escalated — one line per blocker to the
defer log the bundle names, surfaced at round end. The log is a queue, not a
stop:

```
[ISO timestamp] [SEVERITY] description | context: where/why | next-step: proposed fix
```

Severities: `LOW` (cosmetic), `MED` (fix soon), `HIGH` (blocks future work).

### 12.1 Done Means Verified

Persistence is a floor, not a licence to declare victory. Every step ends on a
**completion criterion** — the checkable condition separating done from
not-done. A criterion is checkable when the agent can name the evidence. For a
behavior change, §2 fixes the criterion and the evidence is concrete:

- The commit SHA carrying the change
- The CI run or lab grade (Delivery Requirements §1.2) that built it, green
- The rollout that picked it up
- **One command, already run, with invocation and output pasted**, that
  exercises the changed behavior against the deployed target

A step reported done without its evidence is not done. Restating the intent
("deployed the fix") is not evidence — the paste is. Where a criterion is
irreducibly fuzzy, say so and name what would sharpen it; confidence does not
substitute for verification.

The failure this defends against is **premature completion**: closing a step on
the intent to act rather than the evidence that it acted. It is the natural
failure mode of an execute-end-to-end doctrine, and a sharp completion
criterion is its only defence.

---

**End of Manifesto.**

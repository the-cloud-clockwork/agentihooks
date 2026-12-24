---
roles: [engineer, expert, master, planner, qa, reviewer]
---

# Development Manifesto — How Code Is Shaped and Changed

> Enforcement is downstream, corrected to match this document.


## 0. Deterministic First — A Small Room for AI (HARD RULE)

- One right answer → code (script/CLI/hook/gate), never agent reasoning.
- Agents decide only what code cannot: specs, reviews, design.
- Names/ids/paths/schedules/state/checks come from code, never invented by hand.
- Repeated step → a script agents call.
- Determinism audit skill splits a workflow into code steps and judgment.

## 1. Design — Single Responsibility First

- Plain functions over plain data; no hidden state.
- Class only when state+behaviour evolve together, impls share a contract, or it must grow; else a module.
- Seam = abstract base/interface: `abc.ABC`/`typing.Protocol` (Python), `trait` (Rust), `interface` (Go/TS), abstract class (C++); callers depend on the interface.
- One responsibility per unit; a god function/class/file is a defect whatever its coverage.
- Inherit only from an interface/abstract base; else compose.
- Settings as typed objects (dataclass/struct/record), never long parameter lists.

## 2. Size Limits (HARD RULE)

| Measure | Limit |
|---|---|
| Function or method length | ≤ 300 lines |
| File length | ≤ 3000 lines |
| Parameters per function | ≤ 7 |
| Cyclomatic complexity per function | ≤ 12 |
| Branches per function | ≤ 12 |

- New/changed code must meet every limit; a breach is red.
- Offenders → shrink-only allowlist, one entry/unit; clearing refactor removes the entry same landing.
- Limits never bent to pass a gate.
- Split by responsibility, not line count alone.
- Task-scoped only; closed refactors stay closed.

## 3. Comments and Types (HARD RULE)

- No comments: only a docstring (function/method/class) + one ≤20-line file header (module docstring in Python).
- Tool directives survive, no trailing prose: `noqa`, `type: ignore`, `pragma`, `pyright:`, `ruff:`, `fmt:`, `isort:`, `nosec`, `NOSONAR`, `nosemgrep`, `shellcheck`, `eslint-disable`, `@ts-`, shebang, encoding cookie.
- No multi-line prose outside docstring/header, incl. a bare string used as a comment.
- Needs a comment → better name/smaller unit.
- Why → commit message; must-hold rule → test/lint rule — neither lives as prose in code.
- Every function fully annotated (params except `self`/`cls`, `*args`/`**kwargs`, + return type); gates hold new/changed, sweeps the rest.
- Strict checker passes once a package's baseline is empty; till then error count shrinks only, new files start at zero.
- Gates grade changed lines first, then whole tree (§8); comment-free list only grows.

## 4. The Cycle — How a Change Is Made

### 4.1 Where the work happens

- **A plan runs as a swarm when the operator asks.** An accepted multi-task plan becomes a swarm (`init-swarm`) and is worked by an agentihooks swarm only on the operator's explicit command or request, or an operator-authored rule or condition; no session starts a swarm on its own. Swarms run development, operational, troubleshooting, tuning and research work. Each task has a kind (`code`, `ci`, `ops`, `troubleshoot`, `tune`, `research`, `plan`) and a proof contract (§4.5), and is sized for one agent, in the lane that owns it: `ci` for `ci` tasks, `plan` for `plan` tasks, `eng` for every other kind. A code task is one delivery in one worktree, pushed straight to `dev` with no PR, and related tasks share one delivery (below). One agent life works one task to its proof contract and ends with `done`, with `park` when a dependency it stacked on is still open, or with a pushed branch, a blocker note and `block` when it cannot finish; it never waits on the operator. Near its context limit it hands off into its seat and a successor continues the task.
- **The master orchestrates and never codes unless the operator grants emergency access.** Each swarm keeps one master: it talks to the operator, turns requests into tasks with full specs and steers the swarm. It troubleshoots with read only diagnostics, plans with the operator, and configures the swarm and the operator's environment with the operator through the agentihooks commands and tools. After one hour blocked, the master launches an expert at xhigh to fix it. Only the operator typing `allow-master-coding` in the master's own pane for an emergency permits the master to edit code or config files in a development worktree, commit and push its hotfix to `dev`. The master never claims a task.
- Planner lane (`plan`, beside `eng`/`ci`): master adds `plan` task when spec incomplete; planner slices the phase ≤ cap `AGENTIHOOKS_CODEREVIEW_FILELIMIT`; never edits, commits or merges. ≥40-word spec+proof+territory+seam (code) → skips it; else engineers claim at once.
- Related work ships as one delivery (HARD RULE): agentihooks and agentihooks-bundle go straight to `dev`, no PR, no merge queue; any other repository keeps its own way in. Doc item/phase seam/territory → one delivery ≤ cap `AGENTIHOOKS_CODEREVIEW_FILELIMIT` (never split); over cap → block, send the count to the master; the filer writes one task. The protection a fix carries is one regression test and its feature map entry; the gates at main stay (§6.1).
- Agent reads its plan via `agentihooks plan read`: chunk lines = scope exactly, margin = context only; planners mark anchors via `--plan-slice`.
- **Work starts on an open dependency.** A task is claimable once each dependency is done, or is claimed or in PR with a recorded branch. An engineer claiming such a task cuts its worktree from the dependency's branch, opens or reuses the issue, builds what it can, pushes, and parks with `swarm park <doc>`: a Handoff v2 naming the blocker, with the branch and the issue pointing at each other. A parked task waits, and a claim that ends in a park does not count as a claim life. When every task it parked on is done, the tick hands it to the next engineer, who restacks it onto `dev` and finishes it.
- Territory orders claims, never blocks: non-overlapping tasks claim first; overlapping tasks coordinate via inbox and rebase before landing.
- Seat = stable role+address (lane slot/master, `<seat>@<slug>`). Transfer = `handoff` skill's Handoff v2: headings Intent/Done/Stopped at/Decisions and promises/Next/Read first, in order, ending `<!-- handoff complete -->`; runtime writes the envelope, author the body; Done = evidence/hypothesis. Lesson → `learned` + `because`.
- At `AGENTIHOOKS_COMPACT_LIMIT`: runtime requests Handoff v2, 25-min deadline or hard gate (`AGENTIHOOKS_HANDOFF_MARGIN`k tokens above limit). Submit via `agentihooks swarm <slug> handoff <doc>`, stop.
- Continuity = successor confirmed first Next action via `confirm-handoff`; binding = live session on the seat. Failed resume → master/operator via `restore-decision`; crash handoff names unknowns. Every decision a handoff carries, the first Next action included, is a claim to verify against live evidence before you act on it, never an order to obey.
- Swarm = record: logs issue/commit/progress/blockers; overview carries project+phase intent, every task names both (§4.2 step 1), re-injected after compaction.
- Inbox only: handoff/question/chat = inbox item, closed `done`/`handoff <address>`/`blocked <what>`/`cancel [why]`; unread climbs master→operator.
- Outside a swarm: own worktree off `origin/dev`, per CI §3.1.
- `dev` directly only on operator's say: pull, commit touched files only, push `dev`; same minimum (CI §3).

### 4.2 Code changes

1. **Spec first.** A written spec names the behaviour, its **seams** (the public boundaries the tests observe) and, in a swarm, its parent: the project intent and the mission (phase) it serves. The spec is a GitHub issue where the repo has issues enabled; otherwise the swarm task is the spec, and outside a swarm the commit message carries it. A swarm change whose parent cannot be stated is not ready to start; a choice the spec leaves open is settled by that parent intent, not by the agent's preference.
2. **Red before green, once per delivery, in CI.** The failing tests for every seam of the delivery are committed together and seen red once in CI, in a run on the branch with no pull request. Then the least code that turns them all green; the landing does not wait for the green run, which is read on `dev`. No separate red and green run per seam.
3. **Gates by tier** (§6.1): the minimum as CI §3 says; every other gate holds the release, on the integration head. For gates in `lab.authoritative`, an identical unit's cached verdict counts as run. Promotion holds release only.
4. **Land, close the issue** (when there is one). In agentihooks and agentihooks-bundle rebase on `origin/dev` and `git push origin HEAD:dev` as soon as the local prepush check passes; any other repository keeps its own way in. Never a merge commit, a force push or `main`. Every claim in the report carries its run id, SHA or command output (CI §12.1); the cycle never waits on the operator.
5. Review the landed commit (§4.4), fix forward.

A refactor no slice keeps green: expand → migrate in batches → contract; proofs follow §5.

### 4.3 Which path a change takes

Classified by what consumes it, not file name.

- Code path (§4.2): any file a program parses/executes — code, config, data, schemas, workflows, Helm values, hooks, conditions; seam = consumer (test/`helm template`/schema check) + CI §12.1 deploy check.
- Non-code path: prose for a human/model — docs, doctrine, rules, skills; no red/green, spec only inside a plan; gate = the loader (`agentihooks init`, skill gate §8, docs build); review = a Standards reader (§4.4).
- A diff touching both → code path.

### 4.4 Review — Readers Critique, Authors Fix

- One reader (not the author) reads the landed commit once, never blocking the landing (CI §3); cites a rule/line per finding.
- **Reader launches per swarm task are capped in code** by `AGENTIHOOKS_REVIEW_READERS` (default 2) for an agent pinned to that task; a replacement for a gone reader counts against the cap.
- Reader never edits/codes; author fixes next push, no second round.
- Dispute settled by evidence, never argument.
- Recurring pattern → a rule: lint, Semgrep (`.semgrep-incidents`/`.semgrep/features`, red+clean fixtures), or test in the delivery — never a comment.
- **Review closes** after that one reading, once each finding is fixed or answered. An open Spec finding becomes a follow-up (an issue, or a swarm follow-up where the repo has none) that the master or operator turns into a task (§9); the spec stays open until it closes.

### 4.5 Operational, Troubleshooting, Tuning and Research Work

A non-code task ends on a proof contract, not a `dev` commit.

| Kind | Done when | Evidence |
|---|---|---|
| `code`, `ci` | commit is on `dev`, type gate + touched tests green there (§4.2) | run id, SHA |
| `ops` | system in verified target state | command + output on the task (CI §12.1) |
| `tune` | measured number moved, same method before/after | measuring command + output, before/after |
| `troubleshoot` | root cause shown by evidence, fixed or filed | root cause, evidence, fix or filed task |
| `research` | artifact exists, judged by a reader who didn't write it | artifact link + reader's verdict |
| `plan` | its phase holds the slice, ready to claim (§4.1) | tasks it added in its own phase |

Ops/troubleshooting behaviour change → code via §4.2 (CI §2); ops task records the commit.

- Ops/tune change only via code, config, or CI §2 lifecycle.
- An unverifiable contract is rewritten before claiming the task.
- Evidence is observed, never inferred; a hypothesis is labelled, never a root cause.
- Standards reader (§4.4) checks the proof vs contract; insufficient proof sends it back.
- A dependent finding is written durably (issue, merged doc, or swarm follow-up).

## 5. Changing Structure Safely — Refactors

- One kind per landing: 1) move/extract verbatim; 2) rename with a map; 3) comments+annotations only (§3 sweep); 4) simplify; only kind 4 changes shape.
- Equivalence proven, never argued: same inputs → same outputs byte-for-byte; CI compares base/head on recorded inputs.
- Refactor carries a sanity proof: a planted change in the moved code must fail equivalence, run id in the commit.
- Glue is gate-computed, never self-declared; fully tested and mutated.
- Tests keep assertions; a refactor changes call sites/imports only.
- Unused code is deleted in its own landing, with call-site evidence.

## 6. Gates

### 6.1 The gates

**Base gates** — every code repo runs them in its tier:

| Gate | Red when | Tier and scope |
|---|---|---|
| Lint and format | linter/formatter reports anything | Integration: before the push |
| Size and complexity | a unit breaks a §2 limit, or an allowlist entry grows | Integration: before the push |
| Touched tests | a selected test fails, or no test runner | Integration: after push, tests the change touches |
| Unit suite | a test fails, or no test runner | Promotion |

**Ratchet gates** — where the repo holds a test suite and tooling:

| Gate | Red when | Tier and scope |
|---|---|---|
| Coverage on changed lines | changed lines fall below the delivery level's threshold | Promotion |
| Mutation on changed lines | a changed-line mutant survives uncleared | Promotion |
| Coverage per module | a module loses covered lines | Promotion: modules against the stored baseline |
| Mutation per module | a scoped module has unsigned survivors or any no-tests mutant | Promotion: scheduled sweeps, reported, never holding promotion (Delivery Requirements §3) |
| Equivalence | base/head outputs differ on recorded inputs | Promotion |

- Tiers = Delivery Requirements §0; CI §3 sets what each holds; PR-only branches run it on the PR.
- CI/lab only (lint/format/size run locally); local test/mutation needs `AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true`.
- A branch run is a tool for the author, never a condition.
- A code-free repo runs only consumer gates (§4.3).

### 6.2 What makes a gate

- Not a gate till a planted fault turns it red: new/changed gates ship a both-ways proof (green/red on a named plant).
- Gates grade by walking the source tree; a hand-kept list lets moved code escape — uncovered = red.
- A gate reports its full count; a capped/sampled summary is false.
- A surviving mutant: killed by a test, or cleared by the Standards reader (no change).

### 6.3 Size and complexity by language

| Language | Size and complexity |
|---|---|
| Python | `ruff` C901, PLR0912, PLR0913, PLR0915, plus a function and file length check |
| Rust | `clippy::too_many_lines`, `too_many_arguments`, `cognitive_complexity` |
| Go | `golangci-lint`: `funlen`, `gocyclo`, `lll`, and a file length check |
| TypeScript / Node.js | ESLint `max-lines`, `max-lines-per-function`, `max-params`, `complexity` |
| C++ | `clang-tidy` `readability-function-size`, `lizard` for complexity and length |

Each repo's linter enforces the §2 limits; a line-count gate alone proves neither responsibility nor cohesion.

## 7. Code Intelligence

- Language-server code: by symbol; config/docs/data: by text; Python: by symbol in every worktree except dev-direct (§4.1).
- Symbol tool binds to the worktree (absolute path) before first edit; primary-checkout edits refused.
- Sub-agent never re-binds the parent's tool.

## 8. Enforcement Mapping

A tool swap edits this table and §6.3, never the rules.

| Rule | Enforced by |
|---|---|
| §2/§6.1 integration gates | prepush check (lint/format/size/complexity, §6.3); type gate + touched tests on push |
| §6.1 promotion gates | lab for `lab.authoritative` gates, else release gate: unit suite, test-count floor, coverage+mutation, equivalence; CI §3 governs it |
| §6.1 tests only in CI | PreToolUse guard, lifted by `AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true`; unset → prepush skips strict-types/tests |
| Lab authority and shadow | Delivery Requirements §7 |
| §4.1 swarm/lanes/master/handoff | `init-swarm` skill, `agentihooks swarm` |
| §4.1 related-work delivery | whoever files it; merge-queue: refuses an over-cap delivery w/o a master decision |
| §4.1 planner lane | master adds `plan` task: `agentihooks api --slug <slug> task add <id> "<title>" --lane plan --kind plan --phase <phase>` |
| §4.1 seats/Handoff v2/recaps/learned | `handoff` skill, runtime envelope + structural checker; `agentihooks swarm <slug> handoff <doc>`, derived recap, `learned`; recycle gate |
| §4.1 continuity/binding/recovery | transfer records, `confirm-handoff`, `restore-decision` |
| §4.1 inbox: delivery, wake, escalation, closure | `agentihooks msg`; tick's wake pass retries every `AGENTIHOOKS_INBOX_RETRY_WINDOW_S`, escalates master→operator |
| §4.1/4.2 parent-intent refocus | hook re-injects overview/phase/task on first prompt + each compaction |
| Task deps/territories | tick claims once deps done/claimed/in-PR; park holds till blockers clear, then hands off; territory only orders claims; set by planning seats, `swarm park` |
| §4.5 task kinds/proof | swarm tick; `swarm done` refuses a non-code task w/o its proof |
| §9 coordination-failure signals | `swarm <slug> status` shows health counts vs `AGENTIHOOKS_HEALTH_*`; rising kind → seated slave, else lead master (§9) |
| §9 gates | `scripts.gates`, run by a role-profile shim (`python -m scripts.gates NAME`) or at its choke point (task add/tick/injection); keyed on `identity`, modes operator-set; denies/lifts/fail-opens logged, read by `doctor rates`/`swarm status` |
| §3 no comments | `python -m scripts.no_comments` in PR lint: comment/prose on a changed line = red; grow-only comment-free list = 0; `--all` = whole tree; Python, shell, JS, stylesheets |
| §3 strict typing | §3 rule per new/changed function; basedpyright strict over typed packages — PR: changed files+importers; promotion: whole tree; error totals vs shrink-only baseline |
| Feature map | `scripts.feature_map`: each `feature-map.json` entry names behaviour/seam/tests; tests carry `@pytest.mark.feature`; a deleted/skipped/unmarked test is red |
| §7 symbol reads/edits/binding/refusal | Serena (mandatory for Python) via the agentihooks Serena router: one endpoint, one Serena per worktree |
| Secrets in tool input | PreToolUse scan: Write, Edit, every MCP call |
| Dev-env dependencies | `agentihooks deps ensure` before every launch, from bundle `deps.json` |
| Sessions current after dep change | drain, restart on Stop, for `agentihooks init-agent` launches |

## 9. Coordination Failures

Eight ways a crew of agents degrades. Each has a rule that prevents it, a check a critic runs to catch it, and, where one exists, a gate in code that refuses it (§8). Premature completion is CI §12.1; its gate is `swarm done`: the worker closes landed work itself with `agentihooks swarm <slug> done --commit <commit-url>`, a commit on dev whose message names the task or its issue. A repository whose dev takes only pull requests closes on the merged pull request, and a task marked as a fix also needs its registered fresh session check after the release.

| Failure | Prevention rule | Critic check | Gate |
|---|---|---|---|
| Ceremony amplification | A process step that produced no outcome over its window is removed, never stacked on. | Task transitions against merged or verified outcomes; counts alone never confirm. | None: the ceremony health finding counts a worker's talk writes since its last outcome. |
| Scope inflation | An agent never queues its own follow-on task; it proposes a follow-up and the master or operator decides. | A chain of self-queued tasks with falling measured gain. | The swarm takes task add only from planning seats; `trace-plan` and `build` hold edits and commits to traced pieces. |
| Context narrowing | After compaction and before closing, the agent re-reads its task's parent intent (swarm overview, phase). | Work that meets the task text but contradicts the phase intent. | `intent`: merge and done wait on the tick's intent verdict. |
| Recursive proof loops | Proof is bounded per task by its proof contract (§4.5); one reader reads the diff once (§4.4); a verdict never triggers an audit of itself. | Re-runs or review rounds past the cap. | `subagents` (launches, continuations and review readers per task, limits from `AGENTIHOOKS_SUBAGENT_LAUNCHES`, `AGENTIHOOKS_SUBAGENT_CONTINUATIONS` and `AGENTIHOOKS_REVIEW_READERS`; concurrency from the harness settings `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` and Codex `agents.max_concurrent_threads_per_session`), `reruns` (two per pull request head). |
| Inherited bad rules | A correction is made at the layer that supplied the rule, never by a local patch, and records where the rule came from. | The same mistake recurring after a correction. | Correction quarantine: a confirmed correction withholds its source at injection. |
| Hyper-monitoring | A watch names the condition that ends it and the action it triggers; one owner per signal. | Watch commands outnumbering actions taken. | `watch`: a watch call past the budget since the last action is refused. |
| Idle with claim | An agent waiting on its claimed task declares the wait: checks, a reply, a dependency. | Idle ticks on a claimed task with no named wait. | `claim-stop`: Stop passes only on a checked wait. |
| Stale claim | A claim holder's latest task update says what it is doing and what ends it. | A claimed task with no change past the stale window. | `quiet`: after 30 quiet minutes only swarm and msg commands run until `swarm progress`. |

Swarm health (§8) shows counts by kind for ceremony, scope inflation, proof loops, idle and stale claims and hyper-monitoring. `findings_pass` sends one inbox item to the lead master seat only when a kind's count rises. The inbox forwards the item to a seated slave. With no seated slave, the item stays with the master. The receiving seat acts on the rise using the critic check for that kind. Findings get no individual verdict and no batch verdict. The operator decides what changes. A threshold is never tuned to silence a finding.

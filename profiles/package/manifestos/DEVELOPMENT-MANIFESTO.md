---
roles: [engineer, expert, master, planner, qa, reviewer]
---

# Development Manifesto — How Code Is Shaped and Changed

**Status**: Doctrine (source of truth), shipped with agentihooks. A bundle manifesto of the same file stem replaces it.
**Scope**: Every change an agent makes, in any language and any harness.

> This manifesto shapes the code and runs the cycle that changes it. The CI
> manifesto carries the result to `dev`. Enforcement is downstream: linters,
> CI gates, hooks, rules. If enforcement and this document disagree, this
> document wins and the enforcement is corrected.

---

## 0. Deterministic First — A Small Room for AI (HARD RULE)

The top rule; every later section applies it. Make everything as deterministic
as possible and leave only a small room for agent judgment.

- **Every step that can be code is code.** A step with one right answer for a given input is a script, a CLI command, a hook or a gate, never an agent's reasoning.
- **Agents decide only what code cannot.** That is judgment, such as on specs, reviews and design.
- **Names, ids, paths, schedules, state changes and checks come from code.** An agent never invents a swarm slug, branch, worktree, workspace, pane or swarm name; never computes a time or a state transition by hand; never judges a check that a command can run.
- **A repeated agent step is extracted into a script** that later agents call.
- **The tool is a determinism audit skill,** where the linked bundle ships one. It audits a workflow, skill or command, separates the deterministic steps from the judgment and extracts them into scripts.

## 1. Design — Single Responsibility First

Single responsibility is the primary design rule. Line counts are upper bounds,
not design targets or evidence that a unit is well designed. A short function
that mixes unrelated responsibilities still needs separation; a long file of
clear, cohesive functions is acceptable within the file cap.

- **Functions first.** Plain functions over plain data are the default. A function takes what it needs and returns a result, with no hidden state.
- **A class only when it earns it.** Use one when state and the behaviour on it must evolve together, when several implementations share a contract, or when the unit has to be extended and maintained as it grows. A class that only groups functions is a module.
- **Abstraction through interfaces.** A seam between parts is an abstract base or interface:
  - Python: `abc.ABC` / `typing.Protocol`;
  - Rust: `trait`;
  - Go: `interface`;
  - C++: abstract class;
  - TypeScript: `interface`.
  Callers depend on the interface; each concrete behaviour is its own slim implementation.
- **One logical responsibility per unit.** Every class, module and function has one reason to change. A god function, god class or god file (a body that does the whole job) is a defect, whatever its test coverage.
- **Composition over inheritance.** Inherit only from an interface or abstract base. Share behaviour by composing units, never through deep inheritance chains.
- **Grouped configuration.** Settings travel as typed objects (dataclass, struct, record), never as long parameter lists.

## 2. Size Limits (HARD RULE)

| Measure | Limit |
|---|---|
| Function or method length | ≤ 300 lines |
| File length | ≤ 3000 lines |
| Parameters per function | ≤ 7 |
| Cyclomatic complexity per function | ≤ 12 |
| Branches per function | ≤ 12 |

- **New and changed code must meet every limit.** A PR that adds or grows a unit past a limit is red.
- **Existing offenders go on an allowlist that only shrinks.** Each entry names the unit. Touching an entry must not make it bigger. A refactor that clears an entry removes it in the same PR.
- **Limits are not bent to pass a gate.** Splitting a function into arbitrary halves, or packing arguments into an untyped bag to dodge the parameter count, is the same defect in a new form.
- **Split by responsibility, not line count alone.** Keep related functions together; do not fragment a cohesive file below the cap merely to make it shorter. A function below 300 lines must still do one clear job.
- **Apply within the task's scope.** These limits do not authorize repository-wide cleanup or require an empty allowlist. Completed and closed refactors stay closed; a policy change alone never reopens, recombines or reworks them.

## 3. Comments and Types (HARD RULE)

- **Code carries no comments.** The only prose allowed in code is a docstring on a function, method or class, and one file header of at most 20 lines saying what the file is (the module docstring in Python).
- **Tool directives survive with no prose after them**: `noqa`, `type: ignore`, `pragma`, `pyright:`, `ruff:`, `fmt:`, `isort:`, `nosec`, `NOSONAR`, `nosemgrep`, `shellcheck`, `eslint-disable`, `@ts-`, a shebang and an encoding cookie.
- **Multi-line prose anywhere but a docstring or the file header is banned,** including a bare string statement used as a comment.
- **A name says what code does.** Code that needs a comment to be understood gets a better name or a smaller unit.
- **Why a change was made lives in the commit message and pull request body.** History, incident stories, dates and ticket numbers never enter code.
- **A rule that must hold lives in a test or a lint rule,** never in prose beside the code.
- **Every function and method is fully annotated:** every parameter except `self` and `cls`, `*args` and `**kwargs` included, and its return type. Gates hold new and changed functions to it; sweep tasks bring the rest.
- **The strict type checker passes on the repository's typed packages once their type baseline is empty.** Until then a file's error count only shrinks and a new file starts at zero.
- **Gates grade changed lines first, then the whole tree.** A file free of comments joins a list that only grows; sweep tasks extend that list and empty the type baseline (§8).

## 4. The Cycle — How a Change Is Made

### 4.1 Where the work happens

- **A plan runs as a swarm when the operator asks.** An accepted multi-task plan becomes a swarm (`init-swarm`) and is worked by an agentihooks swarm only on the operator's explicit command or request, or an operator-authored rule or condition; no session starts a swarm on its own. Swarms run development, operational, troubleshooting, tuning and research work. Each task has a kind (`code`, `ci`, `ops`, `troubleshoot`, `tune`, `research`, `plan`) and a proof contract (§4.5), and is sized for one agent, in the lane that owns it: `ci` for `ci` tasks, `plan` for `plan` tasks, `eng` for every other kind. A code task is one PR in one worktree, and related tasks share one PR (below). One agent life works one task to its proof contract and ends with `done`, with `park` when a dependency it stacked on is still open, or with a draft PR or blocker note and `block` when it cannot finish; it never waits on the operator. Near its context limit it hands off into its seat and a successor continues the task.
- **The master orchestrates and never codes unless the operator grants emergency access.** Each swarm keeps one master: it talks to the operator, turns requests into tasks with full specs and steers the swarm. It troubleshoots with read only diagnostics, plans with the operator, and configures the swarm and the operator's environment with the operator through the agentihooks commands and tools. After one hour blocked, the master launches an expert at xhigh to fix it. Only the operator typing `allow-master-coding` in the master's own pane for an emergency permits the master to edit code or config files in a development worktree, commit, push and merge its hotfix through the normal checks into `dev`. The master never claims a task.
- **Planners slice phases and never edit.** The `plan` lane sits beside `eng` and `ci`. When a phase whose planning is automatic opens, the tick queues one `plan` task; a planner agent slices that phase into tasks that each fill one PR up to the changed file cap `AGENTIHOOKS_CODEREVIEW_FILELIMIT` sets, folding every seam that shares a doc item, phase seam or territory into one task, with their dependencies and territories, and never edits code, commits or merges. A review approves a planner's slice before engineers claim its tasks: the operator at `manual` and `assist` autonomy, the master at `delegate` and `full`. A task with a full spec (a description of 40 words or more, a stated proof, a territory and, for code, a named seam) skips the planner, the plan pass and the slice check and goes straight to build. A send back returns the plan task to the planner with the reviewer's note.
- **Related work ships as one pull request (HARD RULE).** Tasks that share a doc item, a phase seam or a territory ship together in one pull request, up to the changed file cap `AGENTIHOOKS_CODEREVIEW_FILELIMIT` sets, so the cost each pull request carries (recon, red and green CI, mutation, two readers, a queue group, a release proof) is paid once, not once per task. A pull request under the changed file cap `AGENTIHOOKS_CODEREVIEW_FILELIMIT` sets ships alone only when no open or in flight task shares its doc item, seam or territory, or when it is an outage hotfix. A delivery is one pull request up to the changed file cap `AGENTIHOOKS_CODEREVIEW_FILELIMIT` sets, never split into several pull requests. An agent blocks a delivery that exceeds the changed file cap and sends its measured changed file count to the master through the inbox for a decision. No claim waits for its siblings to fold; a sibling already in flight folds onto the lead pull request, its author handing over commits instead of opening its own. Every folded seam still carries its own protections: regression test, feature map entry, Semgrep rule and mutation (§4.2).
- **Read only the assigned plan chunk.** An agent implementing a task reads its plan only through `agentihooks plan read`. The chunk's lines are its scope, no less and no more: deliver every requested item and add no scope outside it. The command's ten lines of margin on each side provide context, never additional scope. Planners mark task sections with unique slice anchors and use `--plan-slice` when adding tasks; code computes the line ranges.
- **Work starts on an open dependency.** A task is claimable once each dependency is done, or is claimed or in PR with a recorded branch. An engineer claiming such a task cuts its worktree from the dependency's branch, opens or reuses the issue, builds what it can, pushes, and parks with `swarm park <doc>`: a Handoff v2 naming the blocker, with the branch and the issue pointing at each other. A parked task waits, and a claim that ends in a park does not count as a claim life. When every task it parked on is done, the tick hands it to the next engineer, who restacks it onto `dev` and finishes it.
- **Territory orders claims, never blocks them.** Tasks whose territory overlaps no running task are claimed first; overlapping tasks then fill the remaining slots, and a broad territory never stops a claim. The spawn prompt names each running task that shares an area, its claimant and the shared areas; the two agents coordinate through the inbox, and each merges `dev` only on a real conflict or when GitHub refuses the queue.
- **Seats outlive agents.** A seat is a stable role and address (a lane slot or the master, `<seat>@<slug>`) whose inbox, handoff, recap and learned notes survive any one agent. Every transfer uses the `handoff` skill's Handoff v2: short Markdown under Intent, Done, Stopped at, Decisions and promises, Next and Read first, once each in that order, ending with `<!-- handoff complete -->`. The runtime writes the envelope with identity, reason, task and resources; the author writes only the body. Done carries evidence or a hypothesis label, empty sections say None, unknowns name gaps, and Read first addresses resolve. Checks certify structure, never meaning. The seat recap is derived from Done, Stopped at and Next of the same document. The successor reads the envelope and ranked Read first list before older recaps, with the swarm culture, latest recap and learned notes supplied and missing pieces named. A lesson for every later occupant goes to the seat with `learned` and a `because` clause explaining its reason.
- **Prepare before the hard gate.** At `AGENTIHOOKS_COMPACT_LIMIT`, the runtime asks for the Handoff v2 document with a twenty five minute deadline or the hard gate, whichever comes first. The hard gate sits `AGENTIHOOKS_HANDOFF_MARGIN` thousand tokens above the limit and remains the backstop. Submit the document with `agentihooks swarm <slug> handoff <doc>` and stop after acceptance; no separate recap is authored.
- **Transfer outcomes stay separate.** Continuity records that the successor read the handoff and confirmed the first Next action exactly with `confirm-handoff`; binding records a live session occupying the seat. Every decision a handoff carries, the first Next action included, is a claim to verify against live evidence before you act on it, never an order to obey. A failed reboot resume leaves the seat awaiting decision until the master or operator explicitly chooses resume or fresh through `restore-decision`. After a crash the runtime writes a recovery handoff with its unknowns named; a fresh start is never a silent fallback.
- **The swarm is the record.** Agents in a swarm record the issue, the PR, progress, follow-ups and blockers on their task as the work lands, and act on every operator line. The swarm overview carries the project intent and each phase its mission intent; every task names both (§4.2 step 1), and the swarm re-injects them after compaction.
- **Agents talk through the inbox.** Work handed to another session, a question to it and every swarm chat line addressed to an agent is an inbox item, never a pane paste or a side channel. The receiver closes each item it takes with where the work went: `done`, `handoff <address>`, `blocked <what>` or `cancel [why]`. An unread item climbs to the master, then to the operator; an agent never leaves one open at the end of its life.
- **Worktree for a single change.** A change outside a swarm is made in its own worktree off `origin/dev` and returns by PR (CI §3.1).
- **`dev` directly when the operator says so.** For a simple task the operator may say to work on `dev`: pull, commit only touched files, push `dev`. Dev-direct skips the worktree and the PR only: lint, format, size, the comment and annotation checks and one Standards reader before the push; the tests are read in CI on the pushed commit, so a red commit can reach `dev` and its image; it is fixed forward at once.

### 4.2 Code changes

1. **Spec first.** A written spec names the behaviour, its **seams** (the public boundaries the tests observe) and, in a swarm, its parent: the project intent and the mission (phase) it serves. The spec is a GitHub issue where the repo has issues enabled; otherwise the swarm task is the spec, and outside a swarm the PR body carries it. A swarm change whose parent cannot be stated is not ready to start; a choice the spec leaves open is settled by that parent intent, not by the agent's preference.
2. **Red before green, once per pull request, in CI.** The failing tests for every seam of the pull request land together in its first push and are seen red once in CI (lab or Actions) on a draft PR into `dev` opened at that push, in every repo. Then the least code that turns them all green, seen green in CI. No separate red and green run per seam.
3. **Gates green in CI by tier** (§6.1): pull request gates on the current head before readiness; the unit suite on one Python version on the merge group before integration; promotion gates on the integration head before release. For gates in `lab.authoritative`, an identical unit's cached verdict counts as run, queue included. Promotion holds release only. Once the draft PR is open, its own mutation checks gate the merge.
4. **Review after the commit** (§4.4).
5. **Mark the PR ready, merge, close the issue** (when there is one). Every claim in the PR body carries its run id, SHA or command output (CI §12.1). Merge as soon as checks pass and review closes; the cycle never waits on the operator.

A wide refactor that no slice keeps green runs expand → migrate in batches → contract; its proofs follow §5.

### 4.3 Which path a change takes

A change is classified by what consumes it, never by file name or extension.

- **Code path (§4.2):** any file a program parses or executes — code, config, data, schemas, workflows, Helm values, hooks, conditions. Its seam is the consumer: a test, `helm template` or schema validation, and the deployed check CI §12.1 demands.
- **Non-code path:** prose read by a human or a model — docs, doctrine, rules, skills. No red/green step; the request is the spec, and a spec (§4.2) is written only when the change belongs to a plan. The gate is the loader that installs the prose (`agentihooks init` for doctrine, the skill gate (§8) in CI for skills, the docs build), and its output is the evidence. Review is one Standards reader (§4.4).
- A diff touching both takes the code path.

### 4.4 Review — Readers Critique, Authors Fix

- **After the commit,** against `git merge-base HEAD origin/dev`, by readers that did not write the change: **Standards** (the repo's rules and this manifesto, each finding cites its rule) and **Spec** (the spec of §4.2, each finding quotes its line).
- **Reader launches per swarm task are capped in code** by `AGENTIHOOKS_REVIEW_READERS` (default 2) for an agent pinned to that task; a replacement for a gone reader counts against the cap.
- **A reader never edits or codes.** It sends every finding to the author, who fixes, commits and resubmits.
- **The same reader re-reviews,** scoped to its open findings and the new diff; a fresh one only when it is gone.
- **A dispute is settled by evidence** (a test, a command and its output), never by argument. A finding held after the author's evidence goes to the other reader, or a second one when only one ran, shown only the finding and the evidence; its ruling closes it.
- **A recurring pattern closes as a rule.** An upheld finding naming one closes with a lint rule, Semgrep rule (`.semgrep-incidents` or `.semgrep/features`, red and clean fixtures), or test in the same PR, or a follow-up marked as a rule; never a code comment.
- **Review closes** when no finding is open, or after two rounds once every open finding is ruled on; the merge proceeds. An upheld Spec finding does not block the merge: it becomes a follow-up linked from the PR (an issue, or a swarm follow-up where the repo has none) that the master or operator turns into a task (§9); the spec stays open until it closes.

### 4.5 Operational, Troubleshooting, Tuning and Research Work

A task outside code ends on a proof contract instead of a merged PR. The contract states what must be true, how it is checked, and who judges it.

| Kind | Done when | Evidence |
|---|---|---|
| `code`, `ci` | the PR is merged (§4.2) | run id, SHA |
| `ops` | the system is in the verified target state | the command and its output on the task (CI §12.1) |
| `tune` | the measured number moved, measured the same way before and after | the measuring command and its output, before and after |
| `troubleshoot` | the root cause is shown by evidence, and fixed or filed | the root cause, the evidence, and the fix or the filed task |
| `research` | the artifact exists and a reader that did not write it judged it | the artifact link and the reader's verdict |
| `plan` | its phase holds the slice, ready for review (§4.1) | the tasks it added in its own phase |

A behaviour change found during ops or troubleshooting is made in code through §4.2 (CI §2); the ops task records the PR it produced.

- Ops and tune change behaviour only through code, config in git, or the operational lifecycle CI §2 allows.
- A contract that cannot be checked is rewritten before the task is claimed.
- Evidence is observed, never inferred: the output of a command already run or a source already read. A hypothesis is labelled as one and is never a root cause.
- For `ops`, `tune` and `troubleshoot`, the Standards reader (§4.4) checks the proof against the contract; a proof that does not show what must be true sends the task back.
- A finding a later change depends on is written where it outlives the session: an issue comment, a merged document or a swarm follow-up.

## 5. Changing Structure Safely — Refactors

- **One kind of change per PR:**
  1. move/extract verbatim;
  2. rename, with a declared rename map;
  3. comment removal and annotations only (a sweep under §3);
  4. simplify.
  Only kind 4 may change code shape beyond what the move needs.
- **Behaviour equivalence is proven, never argued.** The same inputs must give the same outputs, byte for byte, before and after. A CI job runs the base and the head on identical recorded inputs and compares every result.
- **Every refactor PR carries its own sanity proof.** A deliberate small change planted inside the code it moved must make the equivalence check fail, with the run id in the PR body. That shows the recorded inputs really exercise the moved code.
- **Glue is graded.** The new statements a move needs to connect pieces are computed by the gate, never self-declared. They are fully tested and mutated.
- **Tests keep their assertions.** A refactor may change a test's call sites and imports, never what it checks.
- **Unused code is deleted in its own PR,** with the call-site evidence and the Standards reader's confirmation.

## 6. Gates

### 6.1 The gates

**Base gates** — every repo that holds code runs them in their assigned tier:

| Gate | Red when | Tier and scope |
|---|---|---|
| Lint and format | the repo's linter or formatter reports anything | Pull request: current head |
| Size and complexity | a new or changed unit breaks a §2 limit, or an allowlist entry grows | Pull request: current head |
| Touched tests | any selected test fails, or the repo has no test runner | Pull request: tests the change touches, on the current head |
| Unit suite | any test fails, or the repo has no test runner | Queue: unit suite on one Python version on the merge group head; the other versions at promotion |

**Ratchet gates** — run where the repo holds a test suite and the tooling:

| Gate | Red when | Tier and scope |
|---|---|---|
| Coverage on changed lines | new or changed lines fall below the delivery level's threshold | Pull request: changed lines on the current head |
| Mutation on changed lines | a mutant on a changed line survives without the Standards reader clearing it | Pull request: changed lines on the current head |
| Coverage per module | a module loses covered lines | Promotion: modules against the stored baseline |
| Mutation per module | a scoped module has unsigned survivors or any no-tests mutant | Promotion: scheduled whole-module sweeps, reported without holding promotion (Delivery Requirements §3) |
| Equivalence | base and head outputs differ on the recorded inputs | Pull request: refactor head (§5) |

- Pull request checks run once per unit content; the lab grades the merge group from its cache, the whole suite only under the interaction rule. A repo without a merge queue runs the queue tier on the pull request head (Delivery Requirements §0).
- Promotion runs on each integration push; a running run finishes and the newest head replaces only the pending run. A red promotion holds release while integration keeps merging (CI manifesto §3).
- **Tests run in CI or the lab.** No test suite, test step or mutation run on the shared machine; lint, format and size checks may run locally. A local test or mutation run happens only when the user set `AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN` to `true`; troubleshooting does not open it.
- Where CI does not run on the PR, the author dispatches the repo's pull request tier on the branch, adding a `workflow_dispatch` trigger where it has none, and pastes its run id (CI §12.1). Queue and promotion checks remain in their assigned tiers.
- A repo without code runs only the gates its consumers provide (§4.3).

### 6.2 What makes a gate

- **A gate is not a gate until a planted fault has turned it red.** Every new or changed gate ships with a both-ways proof: green on correct code, red on a named planted fault.
- **Gates discover what they grade.** A gate that reads a hand-kept list of files or modules lets moved code escape silently. Gates walk the source tree, and a unit no gate covers is red.
- **A gate reports its full count.** A summary built from printed examples, or capped at a display limit, is a false report.
- **A surviving mutant** is killed by a test, or cleared by the Standards reader showing it changes no output.

### 6.3 Size and complexity by language

| Language | Size and complexity |
|---|---|
| Python | `ruff` C901, PLR0912, PLR0913, PLR0915, plus a function and file length check |
| Rust | `clippy::too_many_lines`, `too_many_arguments`, `cognitive_complexity` |
| Go | `golangci-lint`: `funlen`, `gocyclo`, `lll`, and a file length check |
| TypeScript / Node.js | ESLint `max-lines`, `max-lines-per-function`, `max-params`, `complexity` |
| C++ | `clang-tidy` `readability-function-size`, `lizard` for complexity and length |

Each repo configures its linter to the §2 limits. Tooling added for a language
not listed enforces the same limits. Reviews check responsibility and cohesion;
passing a line-count gate establishes neither.

## 7. Code Intelligence

- Code a language server covers is read and edited by symbol; config, docs and data by text. Python is read and edited by symbol in every worktree; dev-direct work (§4.1) is the one exception.
- The symbol tool is bound to the session's worktree, by absolute path, before the first edit. Edits on a primary checkout are refused; dev-direct work (§4.1) edits with the built-in tools.
- A sub-agent works in its parent's worktree and never re-binds the parent's tool.

## 8. Enforcement Mapping

A tool swap edits this table and §6.3, never the rules.

| Rule | Enforced by |
|---|---|
| §2 limits, §6.1 pull request gates | the lab for gates in `lab.authoritative`, else each repo's pull request workflow on the current head: lint, format, size and complexity (§6.3), touched tests, test count floor, changed-line coverage and mutation, refactor equivalence |
| §6.1 queue gates | the lab cache for those gates, else each repo's merge group workflow: unit suite on one Python version and test count floor; queue tier runs on the pull request head where there is no merge queue |
| §6.1 promotion gates | each repo's integration push workflow: module coverage ratchet and promotion-owned scheduled module mutation reports; running run finishes, newest head replaces only the pending run; CI manifesto §3 governs release promotion |
| §6.1 tests only in CI | agentihooks PreToolUse local test guard, lifted only by `AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true`; the pre push gate skips its strict types and tests steps unless it is set |
| Lab authority and shadow | Delivery Requirements §7 |
| §4.1 swarm, lanes, master, handoff | `init-swarm` skill, `agentihooks swarm` |
| §4.1 related work in one pull request | the fold step folds a sibling onto the lead pull request when in flight and never holds a claim; the ledger task admission gate must refuse taking work off a claimed or in flight delivery and name the task to fold into; the swarm merge queue command must refuse a pull request under the changed file cap `AGENTIHOOKS_CODEREVIEW_FILELIMIT` sets that has an open or in flight sibling and name it; until those gates ship, masters and dispatchers fold by hand and agents check the ledger before opening a pull request under that changed file cap |
| §4.1 planner lane, slice review | the swarm tick queues the `plan` task when a phase opens; `agentihooks swarm <slug> plan approve\|send-back` |
| §4.1 seats, Handoff v2, recaps, learned notes | `handoff` skill, agentihooks runtime envelope and structural checker; `agentihooks swarm <slug> handoff <doc>`, derived recap and `learned`; preparation directive and PreToolUse recycle gate |
| §4.1 continuity, binding, recovery decision | agentihooks transfer records, `confirm-handoff` and `restore-decision` |
| §4.1 inbox: delivery, wake, escalation, closure | `agentihooks msg` over the inbox; delivery at the receiver's next tool call; the swarm tick's wake pass, retried every `AGENTIHOOKS_INBOX_RETRY_WINDOW_S`, then escalation to the master and the operator |
| §4.1, §4.2 parent intent refocus after compaction | agentihooks hook that re-injects the swarm overview, phase and task once on the first prompt and once after each compaction |
| Task dependencies and territories | the swarm tick claims a task when every task it depends on is done, or is claimed or in PR with a recorded branch, and gives the claimant those branches as its worktree base; it holds a parked task until every task it parked on is done, then hands it to the next engineer with its handoff; territory only orders claims, tasks overlapping no running task first; task dependencies and territories set by the planning seats, `swarm park` |
| §4.5 task kinds, proof contracts | agentihooks swarm tick; `swarm done` refuses a non-code task without the proof its kind needs |
| §9 coordination-failure signals | `agentihooks swarm <slug> status` shows health counts by kind against `AGENTIHOOKS_HEALTH_*` thresholds. One inbox item per rising kind goes to the seated slave or, if none is seated, to the lead master (§9). |
| §9 gates | agentihooks `scripts.gates`, each run by a role-profile condition shim (`python -m scripts.gates NAME`) or at its choke point: the swarm write path (task add), the tick (intent and quiet verdicts, the done re-check), injection (correction quarantine). Role gates key on the pinned identity (`identity`). Modes per gate from the swarm config, set by the operator; denies, would-be denies, lifts and fail-opens in the swarm gate log, read by `doctor rates` and `swarm status` |
| §3 no comments | each repo's pull request lint job runs `python -m scripts.no_comments` from the protected grader copy: a comment or prose string on a changed line is red, a file on the repository's comment free list (grow only) stays at zero, `--all` grades the whole tree; Python, shell, front end JavaScript and style sheets |
| §3 strict typing | the §3 annotation rule, in each repo's design rules gate, on every new or changed function and method; basedpyright, pinned, strict over the repository's typed packages, in its own pull request job over the changed files and their direct importers and in a promotion job over the whole tree, error totals per file against the repository's type baseline, registered shrink only |
| Feature map | `python -m scripts.feature_map` in the pull request workflow: every `feature-map.json` entry names its behaviour, seam and tests, each test carries `@pytest.mark.feature`, and a mapped test that is deleted, skipped or unmarked is red |
| §7 symbol reads and edits, binding, primary-checkout refusal | Serena (mandatory for Python) through the agentihooks Serena router: one endpoint, one Serena per worktree |
| Secrets in any tool input | agentihooks PreToolUse secret scan: Write, Edit and every MCP call |
| Dev-environment dependencies | `agentihooks deps ensure` before every launch, from the bundle's `deps.json` |
| Sessions current after a dependency change | drain then restart on Stop, for `agentihooks init-agent` launches |

## 9. Coordination Failures

Eight ways a crew of agents degrades. Each has a rule that prevents it, a check a critic runs to catch it, and, where one exists, a gate in code that refuses it (§8). Premature completion is CI §12.1; its gate is `swarm done`, which closes a code task only on a merged pull request.

| Failure | Prevention rule | Critic check | Gate |
|---|---|---|---|
| Ceremony amplification | A process step that produced no outcome over its window is removed, never stacked on. | Task transitions against merged or verified outcomes; counts alone never confirm. | None: the ceremony health finding counts a worker's talk writes since its last outcome. |
| Scope inflation | An agent never queues its own follow-on task; it proposes a follow-up and the master or operator decides. | A chain of self-queued tasks with falling measured gain. | The swarm takes task add only from planning seats; `trace-plan` and `build` hold edits and commits to traced pieces. |
| Context narrowing | After compaction and before closing, the agent re-reads its task's parent intent (swarm overview, phase). | Work that meets the task text but contradicts the phase intent. | `intent`: merge and done wait on the tick's intent verdict. |
| Recursive proof loops | Proof is bounded per task by its proof contract (§4.5); review closes after two rounds (§4.4); a verdict never triggers an audit of itself. | Re-runs or review rounds past the cap. | `subagents` (launches, continuations and review readers per task, limits from `AGENTIHOOKS_SUBAGENT_LAUNCHES`, `AGENTIHOOKS_SUBAGENT_CONTINUATIONS` and `AGENTIHOOKS_REVIEW_READERS`; concurrency from the harness settings `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` and Codex `agents.max_concurrent_threads_per_session`), `reruns` (two per pull request head). |
| Inherited bad rules | A correction is made at the layer that supplied the rule, never by a local patch, and records where the rule came from. | The same mistake recurring after a correction. | Correction quarantine: a confirmed correction withholds its source at injection. |
| Hyper-monitoring | A watch names the condition that ends it and the action it triggers; one owner per signal. | Watch commands outnumbering actions taken. | `watch`: a watch call past the budget since the last action is refused. |
| Idle with claim | An agent waiting on its claimed task declares the wait: checks, a reply, a dependency. | Idle ticks on a claimed task with no named wait. | `claim-stop`: Stop passes only on a checked wait. |
| Stale claim | A claim holder's latest task update says what it is doing and what ends it. | A claimed task with no change past the stale window. | `quiet`: after 30 quiet minutes only swarm and msg commands run until `swarm progress`. |

Swarm health (§8) shows counts by kind for ceremony, scope inflation, proof loops, idle and stale claims and hyper-monitoring. `findings_pass` sends one inbox item to the lead master seat only when a kind's count rises. The inbox forwards the item to a seated slave. With no seated slave, the item stays with the master. The receiving seat acts on the rise using the critic check for that kind. Findings get no individual verdict and no batch verdict. The operator decides what changes. A threshold is never tuned to silence a finding.

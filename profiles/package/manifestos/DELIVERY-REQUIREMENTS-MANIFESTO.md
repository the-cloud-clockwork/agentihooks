---
roles: [cicd, master]
---

# Delivery Requirements — CI/CD Guarding Levels

**Status**: Doctrine (source of truth for delivery guards), shipped with agentihooks. A bundle manifesto of the same file stem replaces it.
**Scope**: Every project, in any language, on any harness. A bundle adds its own platform setup (rulesets, runners, scanners, dashboards) and the lessons behind these rules.

> This document defines what a project must prove before code reaches its
> integration branch and before it is promoted to its release branch, in four
> cumulative levels and three tiers. A project declares its level;
> agents and CI derive the configuration from this file. If a project's gates
> and this document disagree, this document wins and the gates are corrected.

---

## 0. How to Use This Document

1. **Declare the level.** Every repo carries `delivery.yaml` at its root (§7). No
   file means Level 1.
2. **Audit.** An agent entering the repo compares the controls the level demands
   (§3) against what CI actually runs, and lists every missing or unproven
   control.
3. **Arm.** Each missing control is added as its own landing, with its both-ways proof
   (§1.3).
4. **Certify.** The level holds when every control of the level and all lower
   levels is wired as a required check and has a recorded proof (§6).
5. **Promote.** Raise the level only after the current level certifies. Never
   lower a level silently: a demotion is an operator decision recorded in
   `delivery.yaml` with its reason.

Levels are cumulative. Level N includes every control of levels 1 to N-1.

| Level | Name | Use for |
|---|---|---|
| 1 | Baseline | Every repo from its first commit: sandboxes, tools, docs sites, prototypes |
| 2 | Standard | Anything deployed or consumed by others: services, libraries, CLIs, infra charts |
| 3 | Hardened | Shared platform code, security boundaries, anything handling money, credentials or customer data |
| 4 | Assured | Code whose wrong answer causes direct loss: trading and pricing engines, financial math, billing, safety logic |

Every control has one home tier; a level row names any other tier where it
also runs. The integration branch (`dev`) takes
merges fast; the release branch (`main`) moves only by promotion and is the only
deploy and release source.

| Tier | Runs on | Holds | Runs |
|---|---|---|---|
| Pull request (also the tier of a pushed branch) | Each pushed branch or pull request head, graded by the lab from content addressed units with cached verdicts, before it lands or enters a queue; never rerun in the queue | The landing | Branch rules, lint, format, size, static analysis, the tests the change touches, the test count floor, changed-line ratchets |
| Queue | The merge queue's merge group (the combined head), once per group, from the lab's verdict cache: only the units the merge invalidates run, the whole suite under the interaction rule; a lost worker retries once, a failed test never | The merge | The unit suite on one Python version (property and oracle tests included) and the test count floor, nothing else; the other Python versions run at promotion |
| Promotion | Each push to the integration branch; a running run finishes and the newest head replaces only the pending run | The release branch, never the queue | The unit suite on the other Python versions, whole-module ratchets, images and their smoke, cluster install, service and load smokes, delivery checks, durations and baseline refresh, time budget reports, an uncached full suite audit of the dev head compared with the cached verdicts; on green, the promotion app merges the head into the release branch through a PR, tags a version and publishes release artifacts |

A repo without a merge queue runs the queue tier on the integration push. Work
into the integration branch opens no pull request: its branch is graded, then
pushed.

---

## 1. Rules of the Gates (all levels)

These rules apply from Level 1. They are what makes a check a gate.

### 1.1 Merge rules

- **Red never merges.** A red pull request or queue group does not merge: no
  bypass except the queue jump the platform setup allows, no human approval in
  place of a check, no `--admin`, no "merge and fix later". The queue jump
  skips only the queue; the integration branch's unbypassable history ruleset
  still requires a green aggregator check (M1). Promotion checks hold only the release branch, so a
  regression they catch (a module coverage drop, a broken image) reaches the
  integration branch and is fixed forward.
- **The grader judges from the protected branch.** Gate logic, thresholds and
  floors are read from the base branch. A PR may not grade itself: privileged
  jobs (`pull_request_target` or equivalent) read the PR head as data and never
  execute it. PR code runs only in unprivileged jobs.
- **Merge at the head the checks ran on**: the pull request head, or in the
  queue the merge group head, using the repo's approved method (squash into the
  integration branch).
- **Read the failing step before routing a fix.** The fix targets the step that
  failed, not the job name.
- **A red integration branch keeps merging; promotion waits.** A red promotion
  run leaves the release branch where it is. Each failing check files one fixer
  task in the CI lane, ranked urgent, titled by the check and carrying the run id
  and SHA, one open task per check, and raises a swarm alert. The fix lands
  forward by its own direct push once its branch checks are green; the next green
  promotion run promotes the head.
- **The release branch moves only by promotion.** The promotion app opens and
  merges the integration-to-release PR for a green head; no agent or human
  opens or merges a PR into it.
- **A merge into the integration branch voids open exception proofs.** Re-run
  them on the new head before merging.
- **Gate and exception changes are proven in parallel on their own heads, then
  landed back to back.**

### 1.2 Integrity rules

- **Proof comes from CI or the lab.** A local run is never evidence. A claim in a
  commit message or PR body carries a run id, a lab grade url (the `lab/<gate>` check run of the
  graded head, read with `agentihooks ci lab show <sha> --objects <root>`), SHA
  or pasted command output.
- **Floors and baselines are never typed by hand.** They are computed by a
  script, and a PR keeps the base branch's floor unless the gate itself raised it.
- **Ratchets only tighten.** Coverage, test counts, allowlists and scanner floors
  move one way. An allowlist only shrinks; when two changes conflict on one, keep
  every removal from both sides.
- **Agents cannot edit enforcement.** Rulesets, branch protection and frozen gate
  files are locked against agent writes, at the remote (ruleset) and on the agent
  host (guard condition).
- **A gate change that alters what a gate test expects ships as two landings when
  the base branch's copy of the gate grades the change** (§1.1): first a tests-first
  one that accepts both the old and the new state, then the gate itself, which
  grades from the next change on. A gate whose code and tests both run from the
  graded head ships as one landing.

### 1.3 What makes a gate

- **A gate is not a gate until a planted fault has turned it red.** Every new or
  changed gate ships with a both-ways proof: green on correct code, red on a named
  planted fault, both run ids recorded.
- **Gates discover what they grade by walking the tree.** A gate that reads a
  hand-kept list of files passes by omission. A unit no gate covers is red.
- **A gate reports its full count.** A summary built from printed examples or
  capped at a display limit is a false report.
- **A gate that cannot run is red.** `cmd || true`, `continue-on-error`, skipped
  steps and "no files matched" are failures, not passes. A tool that did not
  complete a clean baseline run grades nothing.
- **A lost runner retry is not a gate bypass.** In the queue, a unit shard whose
  runner died (lost connection, evicted pod, no result) is rerun once, inside the
  same run, on the same head, by the same gate. A test failure is never retried
  and ejects the entry at once; a second loss on the same shard is red. At
  promotion, and for every other gate, a gate that cannot run is red.
- **Gates read PR metadata from the event payload**, not from a second API call
  that can race the push.
- **Bot-generated records do not restart suites.** Refreshed durations,
  baselines and floors are batched into one commit per landing, not one push each.
- **A slow gate is a defect.** Its tier's wall time budget (§4) is part of the
  gate's contract; a check over budget gets a fix PR, never an exemption. Moving
  a control to another tier is a change to its level table in this document.

---

## 2. Control Catalog

Every control has an id. Levels (§3) reference ids. The reference column names
a reference tool; any tool that meets the "red when" column satisfies the
control.

### 2.1 Governance (G)

| Id | Control | Red when | Reference |
|---|---|---|---|
| G1 | Protected integration and release branches | Direct push, force push, deletion or non-linear history is possible | GitHub org rulesets, as JSON in git |
| G2 | PR-only path with required checks | A merge is possible with a required check missing, pending or red | Ruleset `required_status_checks` pointing at one aggregator check (M1) |
| G3 | No bypass actors | Any role can bypass the ruleset or merge with `--admin`, outside the one queue jump the platform setup allows | Ruleset with empty bypass list; the platform setup names any queue jump or recovery actor |
| G4 | Secrets never in git | A credential pattern appears in any commit | gitleaks in CI, push protection, agent-side secret guard |
| G5 | Gate files owned | A PR touching workflows, gate scripts, rule files or manifests lacks owner review | `CODEOWNERS` on gate paths |
| G6 | Frozen gate files | A PR modifies a frozen file (gate checker, gate workflow, locked rule set) outside the gate-change protocol (§1.2) | Hash or path check in the gate itself |
| G7 | Enforcement locked against agents | An agent session can write a ruleset or branch protection | Lock ruleset plus agent host guard condition |

### 2.2 Build and test (T)

| Id | Control | Red when | Reference |
|---|---|---|---|
| T1 | Lint and format | The linter or formatter reports anything | ruff, eslint, golangci-lint, clippy, clang-tidy |
| T2 | Unit tests | Any test fails, or the repo has no test runner | pytest, vitest, go test, cargo test |
| T3 | Sharded suite in budget | The queue suite exceeds the queue tier's budget (§4) | Shards by stored durations; one job per shard |
| T4 | Test count floor | The number of collected tests drops below the base branch floor | Registry file with computed floor per suite |
| T5 | Coverage ratchet per module | A module loses covered lines or branches against the stored baseline | Per-module baseline file plus ratchet script; artifact lists every missed line and branch |
| T6 | Coverage on new code | New or changed lines fall below the level threshold (§4) | SonarQube quality gate `new_coverage` |
| T7 | Property-based tests on invariants | A critical calculation (money, rounding, sizing, ordering, parsing) lacks a property test | Hypothesis, fast-check, proptest |
| T8 | Hand-built oracle tests | A domain rule's expected value is taken from the code under test instead of worked out from the rule's text | Rule tests with hand-derived expectations, replay fixtures |
| T9 | Mutation testing on changed lines | A mutant on a changed line survives without reader sign-off, or the mutation tool cannot run the suite clean | mutmut, Stryker, cargo-mutants, go-mutesting; scope is the changed lines of every changed function, all else excluded; only killed, survived, timeout and no-tests results count; tests come from the module's registered test root |
| T10 | Mutation sweep per module | A scoped module has unsigned survivors or any "no tests" mutant | Scheduled full-module run, one module per job, survivor record |
| T11 | Locked tests | An enforced test is deleted, skipped, xfailed or weakened | Locked manifest plus checker; a test locks once its rule closes at 100 % |
| T12 | Rule catalog | A domain rule has no catalog entry, or its entry names no locked test function id | Catalog YAML plus catalog gate |
| T13 | Differential equivalence | Base and head disagree on any recorded input on a refactor PR | Run base and head on identical recorded inputs, compare every result exactly |
| T14 | Independent audit | An output sample disagrees with an independent recompute | Audit card: recompute, full trade or record audit, random sample with zero disagreements, reproducible, read twice |
| T15 | Feature map | A user visible behaviour has no feature map entry, or a mapped test is deleted, skipped or carries no feature marker | Feature map file plus validator; each entry has a T12 catalog entry naming its locked tests |

### 2.3 Static analysis (S)

| Id | Control | Red when | Reference |
|---|---|---|---|
| S1 | SonarQube scan on every PR and integration push (the push scan runs at promotion) | The scan did not run, did not finish, or its quality gate failed | Scanner inside the PR test workflow after the shards; one automatic re-run on server task failure |
| S2 | Sonar issue discipline | An open issue is neither fixed nor marked false positive by two readers | Transitions through the Sonar API tool, never by hand in the UI |
| S3 | Generic security rules | A Semgrep registry finding (secrets, injection, CI misuse) is new | Semgrep `p/ci`, `p/secrets`, `p/<language>` |
| S4 | Domain rules as code | A domain invariant rule finds a match, or a rule's red fixture passes | Repo Semgrep rule file; each rule has a fixture that must go red; floors per rule; findings imported to Sonar |
| S5 | Size and complexity | A new or changed unit breaks a limit (§4), or a shrink-only allowlist grows | Linter rules per language plus a length gate |
| S6 | Unused code | Dead code is merged, or deleted without call-site evidence and a second reader | vulture, knip, deadcode, plus a reader; deletion in its own landing |
| S7 | Silent failures | A swallowed exception, empty catch or ignored error return is new | Custom check or Semgrep rule |
| S8 | Dependency vulnerabilities | A dependency with a known high or critical vulnerability is new | pip-audit, npm audit, govulncheck, Trivy fs; Renovate or Dependabot for updates |
| S9 | Image vulnerabilities | A built image carries a fixable high or critical CVE | Trivy image scan |
| S10 | Supply chain provenance | An image ships without SBOM and signature | Syft SBOM, cosign signing, verified at deploy |
| S11 | No comments | A comment, a tool directive with prose after it, or a prose string other than a docstring or the file header is on a changed line, or a file on the comment free list gains one | Comment gate on changed lines plus a grow-only comment free list; the rule has a T12 catalog entry naming its locked tests |
| S12 | Strict typing | A new or changed function lacks a full annotation; or a file's strict checker error count grows against its shrink-only baseline, graded among the changed files and their direct importers on a pull request and in every file of the tree at promotion | Annotation rule on every new or changed function; basedpyright strict with a per-file baseline, run over the changed files and their direct importers on a pull request and over the whole tree at promotion; the rule has a T12 catalog entry naming its locked tests |

### 2.4 Meta-gates (M) — gates that guard the gates

| Id | Control | Red when | Reference |
|---|---|---|---|
| M1 | Single required aggregator | Any gate job is not a dependency of the one required check | `Gate — Required` job that fans in every gate |
| M2 | Gate wiring | A gate workflow is not wired into the aggregator, or a trigger path filter excludes files the gate grades | Wiring check, trigger-path check |
| M3 | Thresholds pinned | A threshold or floor in a gate config is lowered | Threshold check against the base branch |
| M4 | Plant proof | A new or changed gate lacks a recorded red run on a planted fault | Plant branch `diffcheck/<name>`; the run must fail with the expected message |
| M5 | Artifact smoke | The built artifact cannot install, import or start | Image smoke job, root-package import job |

### 2.5 Delivery (D)

| Id | Control | Red when | Reference |
|---|---|---|---|
| D1 | Deploy from the release branch only | An artifact deploys from any source other than a promoted release | Promotion builds from `main`, tags `<version>` and floating `:release`; `:dev` images serve development only |
| D2 | GitOps deploy | A running system differs from git, or was mutated live | ArgoCD plus image updater; no live patches |
| D3 | Post-deploy smoke | The deployed target fails one command that exercises the changed behaviour | Smoke job against the deployed pod |
| D4 | Rollback by revert | Rollback happens by editing values or pinning a digest | `git revert` of the bad commit |

### 2.6 Observability (O)

| Id | Control | Red when | Reference |
|---|---|---|---|
| O1 | CI health dashboard | Check duration, queue time, red rate and flake rate per check are not visible | Grafana dashboard fed by a GitHub Actions exporter |
| O2 | CI alerts | A check over its tier's budget, a red promotion older than one hour, or a runner pool at capacity raises no alert | Grafana alert rules to the team's notification channel |
| O3 | Quality trend | Coverage, issues, duplication and mutation score have no history | Sonar measures history plus mutation records into Grafana |
| O4 | Delivery metrics | Deploy frequency, lead time, change failure rate and restore time are not measured | DORA panels from GitHub and ArgoCD events |

---

## 3. Levels

Every level table names each control's tier (§0): `pull request`, `queue` or
`promotion`. A control runs in its tier and holds only what that tier holds.

### Level 1 — Baseline

**Goal**: nothing reaches the integration branch without passing tests, and no
secret ever enters git.

| Area | Control | Tier |
|---|---|---|
| Governance | G1 | pull request |
| Governance | G2 | pull request |
| Governance | G3 | pull request |
| Governance | G4 | pull request |
| Build and test | T1 | pull request |
| Build and test | T2 (the tests the change touches on the pull request; the unit suite on one Python version in the queue; the other versions at promotion) | queue |
| Static analysis | S1 (scan runs on every PR, report only; the default gate; the push scan runs at promotion) | pull request |
| Meta | M1 (the same aggregator judges each tier's own jobs) | pull request |
| Delivery | D1 | promotion |
| Delivery | D2 (when deployed) | promotion |

**Certified when**: the ruleset is in git and applied; one aggregator check is
required; a planted failing test turned it red; a planted fake credential was
blocked; the Sonar project exists and receives PR analyses.

**Budgets** (§4): pull request 10 minutes, queue 10 minutes.

### Level 2 — Standard

**Goal**: quality cannot regress, and every merge is measured.

| Area | Adds | Tier |
|---|---|---|
| Governance | G5 | pull request |
| Build and test | T3 | queue |
| Build and test | T4 (also on the pull request head) | queue |
| Build and test | T5 | promotion |
| Build and test | T6 (threshold §4) | pull request |
| Static analysis | S1 enforcing its quality gate | pull request |
| Static analysis | S2 | pull request |
| Static analysis | S3 | pull request |
| Static analysis | S5 | pull request |
| Static analysis | S8 | pull request |
| Static analysis | S9 (when an image is built) | promotion |
| Meta | M2 | pull request |
| Delivery | D3 | promotion |
| Delivery | D4 | promotion |
| Observability | O1 (outside the merge path; holds nothing) | promotion |
| Observability | O2 (outside the merge path; holds nothing) | promotion |

**Certified when**: each added gate has a both-ways proof; coverage baseline and
test floor files exist and were generated by script; the Sonar gate blocks on a
planted bug; the CI dashboard shows the repo.

**Budgets** (§4): pull request 15 minutes, queue 15 minutes.

### Level 3 — Hardened

**Goal**: tests are proven to detect faults, and gates cannot be weakened
quietly.

| Area | Adds | Tier |
|---|---|---|
| Governance | G6 | pull request |
| Governance | G7 | pull request |
| Build and test | T6 at 100 % | pull request |
| Build and test | T7 | queue |
| Build and test | T8 | queue |
| Build and test | T9 | pull request |
| Static analysis | S4 | pull request |
| Static analysis | S6 | pull request |
| Static analysis | S7 | pull request |
| Static analysis | S10 | promotion |
| Static analysis | S11 | pull request |
| Static analysis | S12 | pull request for the changed files and their direct importers, promotion for the whole tree |
| Meta | M3 | pull request |
| Meta | M4 | pull request |
| Meta | M5 | promotion |
| Observability | O3 (outside the merge path; holds nothing) | promotion |

**Certified when**: mutation on changed lines runs on every PR and was turned red
by a planted weak test; every domain rule in S4 has a red fixture; gate files are
frozen and a planted edit to one went red; images are signed and verified at
deploy.

**Budgets** (§4): pull request 15 minutes, queue 15 minutes.

### Level 4 — Assured

**Goal**: every domain rule is traceable to a frozen test, every refactor is
proven equivalent, and outputs are audited independently.

| Area | Adds | Tier |
|---|---|---|
| Build and test | T10 (on schedule; never holds promotion) | promotion |
| Build and test | T11 | pull request |
| Build and test | T12 | pull request |
| Build and test | T13 (refactor PRs) | pull request |
| Build and test | T14 (on schedule; never holds promotion) | promotion |
| Build and test | T15 | pull request |
| Observability | O4 (outside the merge path; holds nothing) | promotion |
| Process | §5.3 in full | pull request |

**Certified when**: every scoped module is mutation-clean (all survivors signed,
zero "no tests" mutants); the rule catalog covers every domain rule with a locked
test; a planted one-unit change in a core file failed the differential gate; the
audit card closes every group at its confidence target.

**Budgets** (§4): pull request 15 minutes, queue 15 minutes. Full-module mutation
sweeps, audit cards and long replays run on schedule, never on the pull request
or queue path.

---

## 4. Thresholds by Level

| Measure | L1 | L2 | L3 | L4 |
|---|---|---|---|---|
| Coverage on new code (Sonar) | reported | ≥ 80 % | 100 % | 100 % |
| New bugs, vulnerabilities, code smells | reported | 0 | 0 | 0 |
| Duplication on new code | reported | ≤ 3 % | ≤ 3 % | ≤ 3 % |
| Per-module coverage ratchet | — | lines | lines and branches | lines and branches |
| Test count floor | — | per suite | per suite | per suite and per module |
| Mutation, changed lines | — | — | every survivor killed or signed | every survivor killed or signed |
| Mutation, whole module | — | — | — | clean: survivors signed, "no tests" = 0 |
| Function length | — | ≤ 300 lines | ≤ 300 | ≤ 300 |
| File length | — | ≤ 3000 lines | ≤ 3000 | ≤ 3000 |
| Parameters per function | — | ≤ 7 | ≤ 7 | ≤ 7 |
| Cyclomatic complexity, branches | — | ≤ 12 | ≤ 12 | ≤ 12 |
| Refactor glue per PR | — | — | — | ≤ ~50 statements, each killed by a test |
| Audit card confidence | — | — | — | every group closed at 99 %: mutant-backed code test, independent recompute, full audit with 0 hard-rule breaks, random sample with 0 disagreements, reproducible and read twice |
| Dependency and image CVEs | — | no new high or critical | no new high or critical | no new medium or above |
| Pull request tier wall time | 10 min | 15 min | 15 min | 15 min |
| Queue tier wall time, per merge group | 10 min | 15 min | 15 min | 15 min |
| Promotion tier wall time | reported | reported | reported | reported |

Existing offenders on size limits go on a shrink-only allowlist; new and changed
code meets every limit.

Wall time runs from the first job queued to the aggregator's result, runner wait
included. The queue's check timeout in the ruleset is a hard stop above
the budget; a group over budget is a slow gate (§1.3) and alerts through O2.
Promotion has no budget: a running run finishes, the newest head replaces only the pending run, and the time
budget reports it runs feed O1 and O2 without holding anything.

---

## 5. Process Requirements

### 5.1 All levels

- In agentihooks and agentihooks-bundle a change lands on `dev` by direct push
  from its own branch, with no PR, once that branch's checks are green. Any other
  repository keeps its own way in.
- One logical change per landing.
- A red integration branch keeps merging; promotion waits for a green run, and
  each failing promotion check has one fixer task until it is green (§1.1).

### 5.2 Level 2 and above

- A change starts from a spec naming its seams: a GitHub issue, the ledger task or the commit message.
- Red before green: one failing test seen red per seam, then the least code that
  turns it green.
- Review after the commit by a reader that did not write the change.

### 5.3 Level 3 and above

- **Mutation survivors** are cleared only by an adversarial second reader, never
  by the author. Each clearance is recorded with its verdict file and the mutant
  identity.
- **False positives** (Sonar, Semgrep) need two readers.
- **Dead code** is deleted, not tested: call-site evidence, a second reader, its
  own landing. Deleting a class member needs an instance-attribute scan.
- **Refactors** declare their kind: move or extract verbatim, rename with a
  declared rename map, comment removal and annotations only, or simplify. One
  kind per landing. Tests keep their assertions.
- **Refactors (Level 4)** carry a plant run: a one-unit change planted in a
  moved file, pushed to a `diffcheck/<name>` branch, must make the differential
  gate fail. The plant branch is never opened as a PR; PR-opened plants run the
  full suite for nothing.

---

## 6. Evidence and Certification

A level is certified per repo and recorded in `delivery.yaml`:

```yaml
certification:
  level: 3
  head: <sha the certification ran on>
  proofs:
    T9: {green: <run id>, red: <run id>, plant: "weakened assertion in test_x"}
    S4: {green: <run id>, red: <run id>, plant: "fixture rule-guarded-bar"}
```

- Every control in the level has a green run and a red run on a named plant.
- A certification is void once a gate file changes; the changed gate re-proves.
- An agent reporting "Level N reached" pastes the proof table, not the intent.

---

## 7. Repo Declaration — `delivery.yaml`

```yaml
delivery:
  level: 2                      # 1..4
  integration_branch: dev
  release_branch: main
  languages: [python]
  sonar_project: <project key>
  sonar_gate: <gate name>       # derived from level unless overridden
  runner_labels: [<pool label>]
  pr_budget_minutes: 15
  queue_budget_minutes: 15      # promotion is reported, not budgeted
  modules: tests/registry/MODULES.json   # Level 3+: module → test root map
  exceptions: []                # each: {control, reason, owner, expires}
lab:                            # read from the base branch
  authoritative: []             # gates the lab grades in place of Actions
  mutation:
    run_on: every_push          # every_push | ready
    mutants_per_changed_line: all
    arid: []
  check_prefix: lab             # check runs are lab/<gate>
  retry: {lost: 1, failed: 0}   # optional, defaults shown: a lost worker retries once, a failed test never
  queue:                        # optional
    full_suite_entries: 5       # default; a larger merge group runs the whole suite
```

- **Exceptions expire.** Each names its control, reason, owner and expiry date.
  An expired exception is red.
- **Lab authority.** The `lab-verdict` job reads `lab.authoritative` from the
  base branch, and `scripts.ci_wiring` checks it. A gate joins the list only in a
  change whose commit message pastes a `python -m scripts.ci_lab shadow report` meeting the
  acceptance rule. The repository variable `AGENTIHOOKS_LAB_OFF=true` empties it
  at once; that is the operator's rollback.
- **Module registry (Level 3+).** Mutation and coverage gates select each
  module's registered test root. Kill tests outside the registered root read as
  survivors.

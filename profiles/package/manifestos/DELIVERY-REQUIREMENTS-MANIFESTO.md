---
roles: [cicd, master]
---

# Delivery Requirements — CI/CD Guarding Levels

CI manifesto §3 ("Fast to dev, gate at main") decides what each tier may hold; a gate vs. this document → this document wins, corrected.

## 0. How to Use This Document

1. **Declare.** `delivery.yaml` at repo root (§7); no file → Level 1.
2. **Audit.** Level's controls (§3) vs what CI runs; list missing/unproven.
3. **Arm.** Missing control → own landing, both-ways proof (§1.3).
4. **Certify.** Every control of it+lower levels is a required check w/ recorded proof (§6).
5. **Promote.** Only after certifying; never lower silently — demotion is an operator call in `delivery.yaml` w/ reason.

Levels cumulative: Level N includes levels 1 to N-1.

| Level | Name | Use for |
|---|---|---|
| 1 | Baseline | Every repo from its first commit: sandboxes, tools, docs sites, prototypes |
| 2 | Standard | Anything deployed or consumed by others: services, libraries, CLIs, infra charts |
| 3 | Hardened | Shared platform code, security boundaries, anything handling money, credentials or customer data |
| 4 | Assured | Code whose wrong answer causes direct loss: trading and pricing engines, financial math, billing, safety logic |

Every control has one home tier; a level row names other tiers it runs in. `dev` runs at once; `main` moves only by promotion.

| Tier | Runs on | Holds | Runs |
|---|---|---|---|
| Integration (PR, only where the integration branch takes PR-only) | Local prepush check, then the integration push | Nothing: author fixes red forward; the merge, where PR is the only way in | Minimum: lint, format, size, type gate, tests the change touches |
| Queue, where one exists | Merge-group (combined head), once per group; lost worker retries once, failed test never | The merge | Same minimum on combined head, nothing else |
| Promotion | Newest integration head; running run finishes, newer head replaces only the pending run; already-passed-for-tree skipped | Release branch only | Full unit suite (every Python version), test count floor, static analysis, changed-line+whole-module ratchets, images+smoke, cluster install, service/load smokes, delivery checks, duration/baseline refresh, time budget reports; green → promotion app merges head into release via PR, tags a version, publishes release artifacts |

## 1. Rules of the Gates (all levels)

What makes a check a gate, from Level 1.

### 1.1 Merge rules

- PR-only merge: no bypass but queue jump; no approval-for-check, `--admin`, or "fix later" (M1 required).
- Grader reads thresholds/floors from base, never PR; `pull_request_target`+ jobs see PR head as data only.
- Merge at the head checked (PR or merge-group head), via squash-into-integration.
- Fix targets the failing step, not the job name.
- Integration keeps merging; promotion waits. Failing check → urgent CI-lane fixer task (check, run id+SHA) + swarm alert; fixed forward by push.
- Release moves only by promotion: app opens+merges integration→release PR on green; no agent/human merges one.
- Integration landing voids exception proofs — re-run before release.
- Gate/exception changes: prove in parallel on own heads, land back to back.

### 1.2 Integrity rules

- Proof from CI/lab only: run id, lab grade url (`lab/<gate>` via `agentihooks ci lab show <sha> --objects <root>`), SHA, or pasted output.
- Floors/baselines: script-computed, never typed; PR keeps base's floor unless the gate raised it.
- Ratchets tighten only (coverage, test counts, allowlists, scanner floors); allowlist shrinks only.
- Rulesets, branch protection, frozen gate files: locked vs agent writes.
- Test-expectation gate changes → two landings: tests-first, then the gate itself (§1.1).

### 1.3 What makes a gate

- Not a gate till a planted fault reds it: both-ways proof, run ids recorded.
- Gates grade by walking the tree, never a hand-kept list.
- Full count only; capped/sampled summaries are false.
- Cannot-run is red: `cmd || true`, `continue-on-error`, skipped steps, "no files matched."
- Lost runner ≠ bypass: one rerun/queue shard, same run/head/gate; test failure never retried.
- PR metadata from event payload, never a 2nd API call.
- Bot records batch one commit/landing, never one push each.
- Slow gate is a defect: wall-time budget (§4) is contractual, never waived.

## 2. Control Catalog

Each control has an id referenced by levels (§3); Reference is any tool meeting "Red when".

### 2.1 Governance (G)

| Id | Control | Red when | Reference |
|---|---|---|---|
| G1 | Protected integration/release branches | Direct push to release; force-push/delete/non-linear history either | GitHub org rulesets (JSON in git) |
| G2 | Checked path into release | Promotion/PR-only merge w/ required check missing/pending/red | Ruleset `required_status_checks`→aggregator (M1) |
| G3 | No bypass actors | Role bypasses ruleset/merges `--admin` outside platform's queue jump | Empty bypass list; setup names queue-jump/recovery actor |
| G4 | Secrets never in git | Credential pattern in any commit | gitleaks in CI, push protection, agent secret guard |
| G5 | Gate files owned | PR touching workflows/gate scripts/rules/manifests lacks owner review | `CODEOWNERS` on gate paths |
| G6 | Frozen gate files | PR modifies frozen file outside gate-change protocol (§1.2) | Hash/path check in gate |
| G7 | Enforcement locked vs agents | Agent session can write ruleset/branch protection | Lock ruleset + agent host guard |

### 2.2 Build and test (T)

| Id | Control | Red when | Reference |
|---|---|---|---|
| T1 | Lint/format | Linter/formatter reports anything | ruff, eslint, golangci-lint, clippy, clang-tidy |
| T2 | Unit tests | Any test fails/no runner | pytest, vitest, go test, cargo test |
| T3 | Sharded suite in budget | Suite exceeds time budget | Shards by stored durations; one job/shard |
| T4 | Test count floor | Count drops below base floor | Registry file, computed floor/suite |
| T5 | Coverage ratchet/module | Module loses covered lines/branches vs baseline | Per-module baseline+ratchet script; lists missed lines/branches |
| T6 | Coverage on new code | New/changed lines below level threshold (§4) | Sonar gate `new_coverage` |
| T7 | Property tests on invariants | Critical calc (money/rounding/sizing/ordering/parsing) lacks property test | Hypothesis, fast-check, proptest |
| T8 | Hand-built oracle tests | Expected value from code under test, not rule text | Rule tests w/ hand-derived expectations, replay fixtures |
| T9 | Mutation on changed lines | Mutant on changed line survives w/o sign-off, or tool can't run suite clean | mutmut/Stryker/cargo-mutants/go-mutesting; scope=changed lines/changed fn only; counts killed/survived/timeout/no-tests; tests from module's registered test root. A repo whose `delivery.yaml` demotes T9 to `report` (§7) names survivors and files not graded; they hold nothing |
| T10 | Mutation sweep/module | Scoped module has unsigned survivors or "no tests" mutant | Scheduled full-module run, one module/job, survivor record |
| T11 | Locked tests | Enforced test deleted/skipped/xfailed/weakened | Locked manifest+checker; locks at rule's 100% |
| T12 | Rule catalog | Domain rule has no catalog entry, or entry names no locked test fn id | Catalog YAML + catalog gate |
| T13 | Differential equivalence | Base/head disagree on recorded input, refactor PR | Run base+head on identical inputs, compare exactly |
| T14 | Independent audit | Output sample disagrees w/ independent recompute | Audit card: recompute, full audit, zero-disagreement sample, reproducible, read twice |
| T15 | Feature map | User-visible behaviour has no entry, or mapped test deleted/skipped/unmarked | Feature map file+validator; entry has T12 catalog entry naming locked tests |

### 2.3 Static analysis (S)

| Id | Control | Red when | Reference |
|---|---|---|---|
| S1 | Sonar scan every PR+integration push (push scan at promotion) | Scan didn't run/finish, or gate failed | Scanner in PR workflow after shards; one auto re-run on server failure |
| S2 | Sonar issue discipline | Open issue not fixed/FP-marked by two readers | Transitions via Sonar API tool, never UI |
| S3 | Generic security rules | New Semgrep registry finding (secrets/injection/CI misuse) | Semgrep `p/ci`, `p/secrets`, `p/<language>` |
| S4 | Domain rules as code | Domain invariant rule matches, or red fixture passes | Repo Semgrep file; each has red fixture; floors/rule; findings→Sonar |
| S5 | Size/complexity | New/changed unit breaks limit (§4), or allowlist grows | Linter rules/language + length gate |
| S6 | Unused code | Dead code merged, or deleted w/o call-site evidence | vulture, knip, deadcode; deletion own landing |
| S7 | Silent failures | New swallowed exception/empty catch/ignored error return | Custom check or Semgrep rule |
| S8 | Dependency vulns | New dependency w/ known high/critical vuln | pip-audit, npm audit, govulncheck, Trivy fs; Renovate/Dependabot |
| S9 | Image vulns | Built image carries fixable high/critical CVE | Trivy image scan |
| S10 | Supply chain provenance | Image ships w/o SBOM+signature | Syft SBOM, cosign signing, verified at deploy |
| S11 | No comments | Comment/directive+prose, or prose string (not docstring/header) on changed line or anywhere in comment-free-list file; operator order ok | Comment gate on changed lines + grow-only list; T12 entry names locked tests |
| S12 | Strict typing | New/changed fn lacks full annotation; or file's error count grows vs shrink-only baseline, graded on changed files+importers at integration, whole tree at promotion | Annotation rule + basedpyright strict, per-file baseline; T12 entry names locked tests |

### 2.4 Meta-gates (M)

| Id | Control | Red when | Reference |
|---|---|---|---|
| M1 | Single required aggregator | Gate job not a dependency of the one required check | `Gate — Required` fans in every gate |
| M2 | Gate wiring | Workflow not wired into aggregator, or path filter excludes graded files | Wiring check, trigger-path check |
| M3 | Thresholds pinned | Threshold/floor in gate config lowered | Threshold check vs base |
| M4 | Plant proof | New/changed gate lacks recorded red run on planted fault | Plant branch `diffcheck/<name>`; must fail w/ expected message |
| M5 | Artifact smoke | Built artifact can't install/import/start | Image smoke job, root-package import job |

### 2.5 Delivery (D)

| Id | Control | Red when | Reference |
|---|---|---|---|
| D1 | Deploy to others from release only | Artifact serving others deploys from non-promoted source | Promotion builds `main`, tags `<version>`+`:release`; `:dev` serves own system |
| D2 | GitOps deploy | Running system differs from git, or mutated live | ArgoCD+image updater; no live patches |
| D3 | Post-deploy smoke | Deployed target fails command exercising changed behaviour | Smoke job vs deployed pod |
| D4 | Rollback by revert | Rollback by editing values/pinning digest | `git revert` of bad commit |

### 2.6 Observability (O)

O1-O4 hold nothing: report/dashboard only, never blocking.

| Id | Control | Red when | Reference |
|---|---|---|---|
| O1 | CI health dashboard | Duration/queue time/red rate/flake rate per check not visible | Grafana dashboard fed by GitHub Actions exporter |
| O2 | CI alerts | Check over budget, red promotion >1h, or runner pool at capacity raises no alert | Grafana alert rules to team channel |
| O3 | Quality trend | Coverage/issues/duplication/mutation score have no history | Sonar measures history + mutation records→Grafana |
| O4 | Delivery metrics | Deploy frequency/lead time/change failure rate/restore time not measured | DORA panels from GitHub+ArgoCD events |

## 3. Levels

Each level table names each control's tier (§0: integration/queue/promotion), holding only what that tier holds; wall-time budgets are in §4.

### Level 1 — Baseline

Goal: tests mandatory, no secrets in git; certified: ruleset applied+required, test+credential plants caught red, Sonar on PRs.

| Tier | Controls |
|---|---|
| integration | G1, G2, G3, G4, T1, M1 (same aggregator judges each tier's own jobs) |
| promotion | T2 (change-touched tests at integration; unit suite at promotion), S1 (report only; default gate), D1, D2 (when deployed) |

### Level 2 — Standard

Goal: no quality regression, every merge measured; certified: gates both-ways proven, coverage/test-floor baselines (scripted), Sonar blocks a planted bug, CI dashboard live.

| Tier | Adds |
|---|---|
| integration | G5, S5, M2 |
| promotion | T3, T4, T5, T6 (threshold §4), S1 enforcing its quality gate, S2, S3, S8, S9 (when an image is built), D3, D4, O1, O2 |

### Level 3 — Hardened

Goal: tests fault-detecting, gates tamper-proof; certified: changed-line mutation red-tested/release gate (planted weak test), every S4 rule has a red fixture, gate files frozen+plant-tested, images signed+verified.

| Tier | Adds |
|---|---|
| integration | G6, G7, S11, S12 (changed files + direct importers only), M3, M4 |
| promotion | T6 at 100%, T7, T8, T9, S4, S6, S7, S10, S12 (whole tree), M5, O3 |

### Level 4 — Assured

Goal: domain rules frozen-test-traceable, refactors equivalent, outputs audited; certified: scoped modules mutation-clean, catalog complete, a planted change failed the differential gate, audit card at target; sweeps/cards/replays scheduled only, never pre-integration.

| Tier | Adds |
|---|---|
| integration | T15, §5.3 in full (process) |
| promotion | T10 (scheduled; never holds promotion), T11, T12, T13 (refactors), T14 (scheduled; never holds promotion), O4 |

## 4. Thresholds by Level

| Measure | L1 | L2 | L3 | L4 |
|---|---|---|---|---|
| Coverage on new code (Sonar) | reported | ≥ 80% | 100% | 100% |
| New bugs, vulnerabilities, code smells | reported | 0 | 0 | 0 |
| Duplication on new code | reported | ≤ 3% | ≤ 3% | ≤ 3% |
| Per-module coverage ratchet | — | lines | lines and branches | lines and branches |
| Test count floor | — | per suite | per suite | per suite and per module |
| Mutation, changed lines | — | — | every survivor killed or signed | every survivor killed or signed |
| Mutation, whole module | — | — | — | clean: survivors signed, "no tests" = 0 |
| Function length | — | ≤ 300 lines | ≤ 300 | ≤ 300 |
| File length | — | ≤ 3000 lines | ≤ 3000 | ≤ 3000 |
| Parameters per function | — | ≤ 7 | ≤ 7 | ≤ 7 |
| Cyclomatic complexity, branches | — | ≤ 12 | ≤ 12 | ≤ 12 |
| Refactor glue per PR | — | — | — | ≤ ~50 statements, each killed by a test |
| Audit card confidence | — | — | — | every group closed at 99%: mutant-backed code test, independent recompute, full audit with 0 hard-rule breaks, random sample with 0 disagreements, reproducible and read twice |
| Dependency and image CVEs | — | no new high or critical | no new high or critical | no new medium or above |
| Integration tier wall time | 10 min | 15 min | 15 min | 15 min |
| Queue tier wall time, per merge group | 10 min | 15 min | 15 min | 15 min |
| Promotion tier wall time | reported | reported | reported | reported |

- Size-limit offenders → shrink-only allowlist; new/changed code meets every limit.
- Wall time: job queued → aggregator result, runner wait included; queue's ruleset timeout hard-stops above budget (over = slow gate, §1.3, alerts O2); promotion has no budget (§0); reports feed O1/O2 only.

## 5. Process Requirements

### 5.1 All levels

- **agentihooks and agentihooks-bundle**: lands on `dev` by direct push, no PR (CI §3 minimum); any other repository keeps its own way in.
- One logical change per landing.
- Integration keeps merging; promotion waits for green (§1.1).

### 5.2 Level 2 and above

- Change starts from a spec naming its seams (GitHub issue, ledger task, or commit message).
- Red before green, once/delivery: every seam's failing tests red together, then least code to pass.
- One reader who didn't write it reads the landed commit; never blocks it.

### 5.3 Level 3 and above

- Mutation survivors cleared only by a second, adversarial reader, never the author; recorded w/ verdict file + mutant id.
- False positives (Sonar, Semgrep) need two readers.
- Dead code deleted, not tested (call-site evidence, own landing); deleting a class member needs an instance-attribute scan.
- Refactors declare one kind/landing: move/extract verbatim, rename (rename map), comment+annotations only, or simplify; tests keep assertions.
- Level-4 refactors carry a plant run: a one-unit change in a moved file on `diffcheck/<name>` must fail the differential gate; never opened as a PR.

## 6. Evidence and Certification

Certified per repo, recorded in `delivery.yaml`:

```yaml
certification:
  level: 3
  head: <sha the certification ran on>
  proofs:
    T9: {green: <run id>, red: <run id>, plant: "weakened assertion in test_x"}
    S4: {green: <run id>, red: <run id>, plant: "fixture rule-guarded-bar"}
```

- Every control has a green + red run on a named plant.
- Void once a gate file changes; the changed gate re-proves.
- "Level N reached" pastes the proof table, not the intent.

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
  demotions: []                 # operator only, each: {control, to: report, by: operator, decided, words, reason}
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

- Exceptions expire (control, reason, owner, expiry date); an expired one is red.
- A demotion carries the operator's words and date; the control still runs, keeps its red and is named in the release summary. Its level holds for every other repo.
- Lab authority: `lab-verdict` reads `lab.authoritative` from base (checked by `scripts.ci_wiring`); joins only via a commit w/ passing `python -m scripts.ci_lab shadow report`; `AGENTIHOOKS_LAB_OFF=true` empties it (operator rollback).
- Module registry (Level 3+): mutation/coverage gates use each module's test root; kills outside it read as survivors.

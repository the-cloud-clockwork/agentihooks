# Recon: what stands between test.yml and the protected executor (item 13, t2941)

Marks: P = proven tonight, R = my reading of code or documents, not run.

## Verdict on the shape

- P: the Tests family cannot move through today's executor. GitHub refuses to start a run with 36, 44, 52 or 66 calls to
  `protected-execution.yml@main` ("Maximum object size exceeded"); 26, 28 and 29 calls start. Runs 50969286699,
  50969904952 (refused), 50969721989 (29, started). Every call loads the whole executor again, skipped or not.
- P: the family has 65 home lab jobs, 44 in test.yml and 21 in twelve called workflows; `feature-suite` is called twice,
  so 66 calls. A move of all of them is a startup failure: no job runs, no gate reports, every pull request and release stops.
- R: GitHub's published parser caps the loaded tree at 10 MB. By its formula one call costs about 368 KB; the runs above
  put it between 291 and 361 KB. The family itself takes up to 1.4 MB of the cap today.
- Alternative that keeps the design, the workflow path and the ref: drop the eleven recipe jobs of the executor no
  caller uses (P: only the executor's own proof calls them). One call falls to about 140 KB, 65 calls to about 8.9 MB
  by the formula, and a moved job lists 7 rows, not 18. Without the agenticore carrier too: 7.7 MB. One small executor
  file per secret set goes to about 4 MB, but adds workflow identities for antoncore 2649.

## Ordered list

| # | What | Where | What breaks | Stops releases | Size | Mark |
|---|---|---|---|---|---|---|
| 1 | Executor too large for the family | scripts/ci_executor, protected-execution.yml and its fixture | Tests does not start | yes, and every pull request | medium, must reach main first | P |
| 2 | Secret guard refuses 21 of the 44 test.yml jobs | the composites' input declarations | the files cannot be written | the move, not releases | operator's decision | P by its own pattern on generated files |
| 3 | `Gate — Required` must stay the exact name of a direct job | test.yml gate-required, queue-fail-fast | dev's required check in the merge queue never reports; a commit status covers pull requests only | merge queue | 2 jobs, stay direct on a GitHub runner | R |
| 4 | Protected grade freezes jobs | scripts/gate_protected.py: gate-required, reuse, lab-verdict, lab-authority, the durations producer, test-summary, refresh forms | `Gate — Protected` refuses the pull request that moves them | pull requests | medium, land first; ubuntu-latest is already accepted for gate-required and test-summary | R |
| 5 | Hotfix route read from a step | .github/scripts/promote.cjs:98 | a launch hotfix is not recognised | hotfix releases only | small; keep launch-hotfix direct on a GitHub runner | R |
| 6 | Baseline source read from job names and two steps, no fold | test.yml:792, test.yml:4107 | no coverage or durations base is found | pull requests and queue; push reads the cache first | small; both steps are unconditional, so the folded job's success says the same | R |
| 7 | Split waits on the collect job by name and step | test.yml:1540 | split loops to its 25 minute limit | full pull request runs and queue | small; read through scripts.ci_budget.jobs, which folds | R |
| 8 | Mutation narrowing misses edits to a moved job's steps | scripts/ci_mutation/plan.py:177 (scripts/dep_manifest.py:26 already counts all of .github) | the mutation gate keeps its narrowed tests after the unit steps change | no, pull requests | small; count .github/jobs/test as an input | R |
| 9 | Dependents read from steps in test.yml | scripts/ci_queue_retry.py:57, scripts/ci_lost_runner.py, scripts/swarm/lost_runner.py | a lost runner is not requeued or rerun | queue, delay | small; read the job's composite | R |
| 10 | CI lab builds its gates from steps in test.yml | scripts/ci_lab/static_gates.py:351 | discovery raises on a job without steps in a called form | no, the lab is off (AGENTIHOOKS_LAB_OFF true) | medium | R |
| 11 | Mutation base graded by a step and raw names | scripts/ci_mutation/scope.py:19 | a graded base is not recognised, more lines mutate | no, slower | small | R |
| 12 | Test start read from steps | scripts/ci_branch_plan.py:72 | already refuses a moved leg and plans in full | no, slower | small; use the uploaded bundle | R |
| 13 | Causes, lost runner and failing tests from steps | scripts/swarm/promotion_watch.py:140,175,177,209,232 | tasks filed with less detail | reports | medium; annotations and log still exist | R |
| 14 | Collected budget from a step | scripts/ci_budget/__init__.py:106 | stage shown over budget; exit code stays 0 | reports | small | P exit code, R rest |
| 15 | Feature check by step name | scripts/feature_checks/semgrep-feature-tests.sh:10 | check finds no job | reports | small; read the job's result | R |
| 16 | Tests of the workflow | 80 test files that name test.yml and read steps, of 209 that name it | unit suite red | yes, until rewritten | large, the bulk of the work | P count, upper bound |
| 17 | flake-budget reads MinIO | test.yml flake-budget | needs an exporter outside the runner namespace, as t2941 says | the move of that job | medium | R |

Jobs the guard refuses, message "BLOCKED: Secret(s) detected in Write content (generic_secret). Never write credential
values to files. Use environment variables instead.": collect, coverage-ratchet, lab-verdict, launch-hotfix, lint-actions,
mutation-plan, mutation-stats-seed, queue-fail-fast, queue-order, reuse, select, shard-check, sonar, sonar-after-unit,
sonar-prepare, split, stage-budget, test-count, unit, unit-lost, unit-rerun. It matches the name of a declared input that
ends in PRIVATE_KEY or SECRET followed by `required:`, not a value. The other 44 jobs pass it. I ran its pattern over
generated files outside the repository; I wrote none of them into a worktree.

## Platform limits

- Nesting: test.yml, writer-lock.yml, events-smoke.yml, executor is 4 levels; the documented limit is 10. P depth, R rest.
- Unique called workflows: 14 with the executor; the documented limit is 50. P.
- Matrix: 256 jobs is per matrix, and a call inside a matrix counts once per leg; the largest here is 20. R.
- Outputs: every output of the 65 jobs is one the executor declares; the converter stops otherwise and did not. P.
- needs, if, always() and cancelled() stay on the calling job in test.yml. A skipped caller keeps one row and its plain
  name (P). The result a caller reports for a failed, cancelled or timed out inner job is not yet proven; part 3 plants it.
- Concurrency: no job of the family has a group, only the run; it is unchanged. P.
- Step time limits: a composite step cannot carry timeout-minutes. 16 jobs have some; run steps can use `timeout`, action
  steps cannot. P count, R rest.
- Cancel steps in test.yml (select, unit, lint, queue-fail-fast) cancel by GITHUB_RUN_ID, which stays the caller's run. R.
- `$GITHUB_JOB` becomes execute_job; one use, unit-selected's elapsed.json. R.

## Added time and load

- P: 31 admissions on finished runs: 13 s from creation to end at the median, 16 s at the 90th percentile, 32 s worst; no
  gap before the real job is created.
- Computed from nine real runs, by adding it before each home lab job along the needs chain. Median, then worst:
  dev push 91 s, 224 s on 25 to 27 minutes; merge queue 78 s, 192 s on 18 to 19 minutes; pull request 52 to 78 s,
  128 to 192 s on 8.5 to 14 minutes. Jobs that wait by polling may absorb part of it.
- GitHub runners: one admission per moved job, 62 to 64 a dev push. Last night's 79 runs would have asked for 58 at once
  at 02:04 UTC; the Team plan runs 60 for the whole organisation, other workflows included. P count, R effect.
- Rows: a dev push goes from 94 to about 1150, or about 470 with the smaller executor. scripts.ci_budget.jobs reads 10
  rows a request, so a poll goes from 10 requests to 115, or 47.

## Comparison: one called file, against one executor call per job

Idea: test.yml keeps the triggers and calls one file, tests-jobs.yml, that holds the jobs unchanged, with one admission
job at its top. Every job takes its runner from that job's output.

| Question | One called file | Executor per job |
|---|---|---|
| Parsed size | today's, once (P: starts, run 50975063728) | refused from somewhere between 30 and 36 calls (P) |
| GitHub hosted admissions, dev push | 1, or about 14 with one in each called file | 62 to 64 |
| Added time | 13 s at the top; a pull request about 13 s more to choose the file (R) | 91 s dev, 52 to 78 s pull request |
| Rows, dev push | 95 (R) | about 1150, or 470 trimmed |
| Steps in the jobs API, step time limits, job ids | kept (P) | lost |
| Secret guard | 0 files refused: secrets are used in place and inherited (P for the prototype) | 21 jobs refused |
| Names | `tests / <job>` | `<job> / execute_job` |
| Tests to rewrite | the path of the file, plus names | steps too: moving docs alone broke 7 tests in 4 files |

What GitHub names (P, run 50974538390): a job's workflow is the file that defines it, at the branch it was called by. A
file it calls by a local path keeps its own path and the same branch. So the runner group needs one entry per file that
defines home lab jobs: tests-jobs.yml and the 12 files it calls, or one entry if they are merged (441 KB of a 500 KB
limit). A called file cannot trust an admission passed as an input, since anyone can call it, so each needs its own.

How an edit is graded before it lands:
- At a fixed ref a pull request's edits to the jobs do not run. All 56 commits to test.yml in 30 days edit jobs; 49 edit
  steps.
- Calling the branch's own copy works: admission refuses it, so its jobs run on GitHub runners (P: prototype, 16005).
  A small job must choose between the two by the changed paths (R).
- The ref must be dev, not main. 35 of the 56 commits also change code outside the test files, which the steps may run.
  With main, dev would run old steps on new code; if that is red, the new file never reaches main (R). With dev, a landed
  edit acts at once. The runner group then trusts dev, where only organization writers push; that is a policy decision.

What could still sink it: whether a dev push always gets the file of its own commit when two pushes are close (not
measured); the early `Gate — Required` of the merge queue moves inside the called file and reports only at its end (the
queue has had no run since 14 December); caller permissions must hold the most any job asks, actions: write.

Recommendation: one called file at dev for the Tests family, the executor for everything else. Gate — Required stays a
direct job in test.yml on a GitHub runner.

Outsiders, called file: a fork may edit test.yml, but the called file and its admission come from dev. GitHub gives a
fork's run no secrets, so admission has no App token and refuses, and every job that reads it runs on a GitHub runner (P
for the refusal, prototype; R for a fork, none was tried). The 12 files called in turn keep today's expressions, which
send a fork to a GitHub runner; to use admission each needs its own.

Secrets, called file: `secrets: inherit` gives the called jobs what test.yml's jobs can already name. The files called
in turn get none, as today (R).

Who can write: main takes only the promotion pull request. The committed dev ruleset asks for a pull request and the
queue, yet agents push to dev directly with the operator's account; the live rules were not read (P for the pushes).

Names, called file: fe7bdda4ed's rule folds only admission and execute entries, so it covers none of the `tests / `
names. One more case in scripts/ci_jobs.py and its JavaScript twin covers every reader that uses them. Left: the inline
readers in test.yml, scripts/ci_mutation/scope.py, the CI lab and the readers of GraphQL check lists. promote,
promotion-ready and gate-required stay in test.yml and keep their names.

First to main: nothing for the called file at dev. The runner group entry comes with antoncore 2649.

## Prototype 16005, results (closed to free runners; reopen or replace it when step 4 needs its proof)

- Run 50975063728: a pull request's own copy of all Tests jobs in one called file starts. Admission refused it, and every
  job that reads admission ran on a GitHub runner. docs, type-gate, lint-actions, select, mutation-plan and
  sonar-prepare passed there. collect and test-count failed because tests read test.yml when they load; lint failed on
  the runner class table and the gate names; semgrep / scan and seven unit legs failed, causes not read.
- The called file's gate failed and the direct Gate — Required in test.yml failed with it, as it should.
- Run 50974538390: GitHub names a job's defining file at the ref its chain was called by. Run 50978240401: the
  job_workflow_ref claim says the same, and two calls of the jobs file load in one run.
- Run 50978706773: a called file can return `toJSON(jobs)`. Not used in the build.
- Run 50990385632: a call that names a secret the called file does not declare is a startup failure.

## Build of the one called file (decided, runner group may trust dev)

1. Two close pushes (P, runs 50976459477, 50976495926, 50976504154): GitHub binds the called file when it creates the
   run, about two seconds after the push, not when the run starts. Two pushes 3.7 s apart, one of them pending behind
   another run, each kept their own commit's file. A mismatch needs a second push inside those two seconds, or a rerun
   of all jobs later, which takes dev's newest file (R, GitHub's documents). Neither can end green: the run record names
   the commit of the loaded file, `choose` compares every called file with the graded commit's and runs the commit's own
   copy on a difference, and the admission inside dev's copy repeats the check and fails.
2. `choose` compares the jobs file and every file it calls in turn, by blob. Gate — Required in test.yml passes only on
   the gate of the copy `choose` named, with the other copy skipped. scripts/ci_tests_trigger.yml pins those jobs.
3. lab-admission.yml, called by the jobs file and by each of the 12 files it calls. No input names a runner.
4. The jobs file called at dev keeps today's jobs. scripts/ci_tests_file.py `view` reads the two files as one, and that
   view equals today's workflows but for three runner expressions (P, compared by hand on the build branch).
5. The merge queue's early Gate — Required becomes `tests / Gate — Required`, so the required check comes only at the
   end of the run. The queue is off; noted, not solved.

Changes since this section was first written: `choose` compares with dev's tip through git and holds no token. The
admission is one job inside each of the 13 files, not a file of its own, and needs no secret or token: the called files
keep today's actor and repository rule. test.yml hands its secrets on by `secrets: inherit`, pinned by file and job.
The fetch of dev is unauthenticated, which works because the repository is public. If it ever becomes private, the
fetch fails, `choose` fails, and Gate — Required is red: it fails closed, and every Tests run stops until it is fixed.

13 entries, not one file: the family grew from 394 KB to 441 KB in 30 days, so one file would pass GitHub's 500 KB
limit in about five weeks. Also proofs.yml calls five of the files, and ten of them can be started by hand.

For antoncore 2649, all at refs/heads/dev, under the-cloud-clockwork/agentihooks/.github/workflows/: tests-jobs.yml,
swarm-node-smoke.yml, swarm-smoke.yml, semgrep.yml, brain-smoke.yml, writer-lock.yml, ledger-load.yml,
hierarchy-cpu.yml, helm-kind.yml, feature-suite.yml, events-smoke.yml, tick-equivalence.yml, hive-join.yml. Beside them
protected-execution.yml at refs/heads/main. lab-admission.yml has no home lab job and needs none.

Order of landing: announce the frozen graders; graders, readers and lab-admission.yml (16010); tests-jobs.yml alone,
unused, because a call to a file dev does not hold stops the run from starting; then test.yml and the 12 files.

Consequences to settle: proofs.yml and manual runs call these files at a branch, so they move to GitHub runners.
`secrets: inherit` reaches the 12 files, which get no secret today, because their admission needs the App token.

## The earlier list, item13-1649-report-0242.md section 3

| Its point | State |
|---|---|
| Trim the recipes nobody calls | open, agreed, on hold. Checked in both repositories: agentihooks dev and main call `job` (18), and `command` and `state` only from the executor's own proof; kernel dev calls `job` (2) and `command` (2), kernel main none |
| Read past 100 jobs | done in fe7bdda4ed |
| 3, one rule for names | done in fe7bdda4ed for promote.cjs, gate_required_status, ci_launch_hotfix, queue_exit, the queue and reuse readers and most reports; open for ci_mutation/scope and the lab. gate_protected reads the workflow file, not job names of a run, so it needs its own change |
| 4, step names | open; tests/shard_budget.py added to my item 16 |
| 5, secret guard | open, the operator's |
| 6, Gate Required last or hosted | hosted, see below |

Recipes: the trim must keep `job` and `command`, and the `state` calls of the proof go with it.

Secret guard, Tests family: 21 of 65 jobs, all in test.yml. None was tried with Write; all 21 are inferred by running
the guard's own pattern over the generated files. The 21 jobs in the other twelve files are not matched, since none
declares a secret. item13-1650 tried five files outside the family and all were refused.

Gate Required: on a GitHub runner, in test.yml, in either shape. Its check keeps the exact name, the merge queue and
dev's rule read that name, gate_protected already accepts ubuntu-latest for it, and it only reads results. Moving it last
would still rename it.

## Left to the change that moves coverage-baseline and collect

- A carried coverage-baseline lists neither "Compute the coverage baseline" nor "Publish the passed dev coverage
  baseline". Its success proves them only while both run without a condition, so a hollow step would pass.
- A test that holds this must be selected when the composite changes, which was not shown.
- The caller's name is not bound to the job it carries.
- A carried collect does not list "Upload the early collection"; the wait would have only the job's result.
- scripts/ci_mutation/plan.py must count .github/jobs/test. The mutation gate failed with that change in it: a nested
  mutation test failed in part 1 of its statistics. The cause is not proven.

## The rule on dev does not tie a name to the job it carries

scripts/ci_jobs.py folds an executor call into its caller's name without checking which job it carries. Left as it is:
whoever can edit the workflow to misuse this can already give any plain job that name, so the check would add nothing.

## Order proposed for the executor shape

1. Main decides: may I trim the executor (1), and what happens with the 21 refused jobs (2).
2. Land the readers that behave the same today: 6, 7, 8, 9, 11, 12, 15, then 13 and 14.
3. Trimmed executor on dev, then on main by a release.
4. gate-required, queue-fail-fast and launch-hotfix on GitHub runners, names and steps unchanged.
5. The 44 jobs the guard passes, less flake-budget, in groups of at most 20 until the trimmed executor is on main.
6. The 21 refused jobs, after the operator's decision.

## Code areas touched in part 2

scripts/ci_mutation/plan.py, scripts/ci_mutation/scope.py, scripts/ci_queue_retry.py,
scripts/ci_lost_runner.py, scripts/ci_branch_plan.py, scripts/feature_checks/semgrep-feature-tests.sh, test.yml:792, :1540
and :4107, and their tests.

## What might break

Test reuse, requeue after a lost runner, and the search for the coverage baseline. Each keeps its answer for a plain job.

## Regression tests

The existing suite of each reader, plus one case per reader with the folded form and one with a lookalike.

## Resources needed

No runner, service or image change in part 2.

## Protection plan

Focused tests, Semgrep, type gate and lint on the exact head, one reader on promotion and the required gate.

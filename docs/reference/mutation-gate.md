---
title: Pull request mutation gate
parent: Reference
nav_order: 13
---

# Pull request mutation gate

Ordinary observation records the highest sampled sum of a worker and its observed descendants as `memory.resident_tree_bytes`, even while `RESIDENT_BYTES` is unset. It travels beside mutant verdicts and in each uploaded clean statistics result; retries and combined slices retain their maximum. Kept verdicts retain this field in the same record. An older row without it remains valid and counts as unmeasured, as can an execution that ends before a positive sample. This sampled tree sum differs from the process-only `memory.resident_bytes` high water mark.

The mutation run is the `mutation-gate` choice of the Proofs workflow and goes beside the Tests gate. It discovers changed Python files in `hooks` and `scripts` from the merge base with its base. Each file runs in an isolated copy with pinned mutmut 3.6.0. Pytest runs serially; matching, importing and recorded covering tests provide mutmut's function coverage stats and per mutant test selection.

Each executed mutant that returns from its tests records `memory.virtual_bytes` and `memory.resident_bytes` beside its verdict in the report. These are Linux `VmPeak` and `VmHWM` in bytes for that process, not the combined memory of its children. The largest measurement of repeated executions is kept. Clean statistics retain the same two fields under `memory` in each result of the existing uploaded statistics part. They need no separate artifact or measurement file. Mutant reports read `mutation-memory.jsonl` independently of captured test output and progress rendering. Reused verdicts and processes ended before returning may have no measurement. Ordinary gates establish the allowance without a separate measurement gate. A reused verdict contributes a tree measurement only when its kept row carries a positive `resident_tree_bytes`; otherwise count that file as unmeasured.

The resident boundary uses a parent watcher and Linux process descriptors. `RESIDENT_BYTES` is 1024 MiB for each mutant tree. The same allowance applies to initial mutants, retry forks and clean statistics buckets. Changing the policy invalidates earlier unlimited clean statistics because their cache context includes the collector source; shared statistics come from the same bounded collection. The parent samples every 200 milliseconds and waits on child exit events between samples, so a short mutant does not wait a full interval. No watcher process or thread is added, and the CPU retry limit is unchanged. The watcher sums resident pages for the mutant and its observed descendants, terminates that tree and returns exit 38 when the sum exceeds the allowance. The report names this verdict `memory limit` and prints the mutant name and sampled tree peak, or explicitly says the peak is unknown. It stays incomplete, takes precedence over another slice's killed result and cannot enter the kept results. Clean exhaustion fails statistics collection instead of accepting a baseline. A process disappearing during task discovery or resident reads counts as ended rather than crashing its shard.

The sizing ruling uses ordinary gates [53175024307](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/53175024307) and [53188394924](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/53188394924). The largest retained honest tree is the surviving `hooks.context.brain_writer_hook.x_write_markers__mutmut_28`, at 556003328 bytes, about 530 MiB. The judge's sizing population had 71 of 77 graded files with a tree peak and six never run; it is not complete coverage. The next peaks were about 438 and 354 MiB. A 1024 MiB allowance leaves about 494 MiB above the observed maximum; three concurrent thresholds occupy 3 GiB of the existing 4 GiB runner, leaving 1 GiB for orchestration before sampling overshoot. The judge authorized activation before the requested third gate because three ordinary runners had exhausted memory. Every limited mutant remains visible for regrading. If an honest mutant reaches the limit twice, raise the figure and record the reason.

This is a sampled resident threshold, not a kernel memory cap. A burst between samples can overshoot and still exhaust the runner. The two observed greedy mutants grew at about 115 MiB per second, corresponding to about 23 MiB per mutant between 200 millisecond samples; that rate does not bound another allocation burst. Shared resident pages are counted once per process, so the sum is conservative. The watcher discovers children through every thread and retains stable descriptors for observed children after they detach; a child that detaches and loses its parent entirely between samples can escape discovery. Already observed descendants are also terminated when their mutant ends. An allocation failure visible inside a mutant retains the dedicated memory verdict even when wrapped in another exception. These guarantees do not require writable cgroups or a runner setup change.

[Focused proof 53100034279](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/53100034279) passed 466 tests, including a real four-mutant shard whose two greedy mutants ended with the memory verdict while both neighbors retained their killed results. Five batches of three short children had median elapsed times of 33.271 milliseconds without observation, 33.915 with observation and 33.745 with enforcement. This short-work comparison measures elapsed time, not processor use or a full gate's overhead. [Strict proof 53100044157](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/53100044157) passed with no new own-rule or dead-code finding. The registered fresh check `mutant-tree-limit` exercises a small greedy child and healthy neighbor with the actual watcher and requires the dedicated verdict and named peak.

[Activation proof 53198046371](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/53198046371) passed 414 tests, including four-mutant shards with greedy roots and descendants under the production 1024 MiB allowance, both neighboring results retained, procfs exit races and unlimited clean-cache invalidation. [Fresh, naming and gate-client proof 53198046007](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/53198046007) passed 1107 cases. [Strict activation proof 53198045981](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/53198045981) passed with no new own-rule or dead-code finding.

Work into `dev` opens no pull request: push the branch and dispatch its focused mutation proof with `gh workflow run proofs.yml --ref BRANCH -f proof=mutation`. A push or a pull request alone runs no mutation. Tests and mutation runs execute in CI only.

To refresh a stored clearance outside the lines a branch changes, name the code in the `tests` input as files, directories or dotted modules, separated by spaces:

```bash
gh workflow run proofs.yml --ref dev -f proof=mutation -f tests="scripts.ci_mutation.identity hooks/context/sample.py"
gh run download RUN_ID -n mutation-survivors -D EVIDENCE_DIR
python -m scripts.ci_mutation.clearances write EVIDENCE_DIR/report.json MUTANT_NAME --reader READER --reason "REASON"
```

A named run mutates every line of that code. It passes when every file was graded, survivors included, and the `mutation-survivors` artifact holds each survivor's hunk. It fails when a file was not graded within the budget of 1080 seconds or a mutant did not finish, so name a small set. With no name the run grades the lines changed against `base` and fails on an uncleared survivor. Set `browser` to true when the tests of the named code drive a page.

When the base branch's `delivery.yaml` names `mutation` under `lab.authoritative`, the `lab-verdict` job of Tests waits for the lab's mutation check run ([Lab authority and back pressure](delivery-tiers.md#lab-authority-and-back-pressure)).

The lab builds mutation units for pull request, hotfix, plant pull request, promotion and backfill heads: one unit per function the head changes on the lines this gate grades, and one stats unit per test file that runs such a function ([CI lab mutation units](ci-lab.md#mutation-units)). A plant pull request, a push under `diffcheck/lab-plant-`, grades its mutation units beside its test units.

## Beside the release

Surviving mutants are worked off beside a release and hold none. The operator decided it on 24 December 2026, and `delivery.yaml` records it as a demotion of control T9 to `report`. A gate on dev starts them in [a run of its own](#in-a-run-of-its-own), where they keep their own colour: a survivor, a killed shard or a file left over is red in that run. The status the promotion posts on `main` says that mutation is not graded there, so a missing or cut mutation run never reads as green.

`Gate — Required` neither needs nor reads the mutation jobs: `mutation-plan`, `mutation-stats` and `mutation` are not among its needs, and its summing step sets `MUTATION` to `false` and has no `INLINE` input. The Tests workflow holds none of these jobs, so `.github/gate-wiring.json` has no `not_gates` entry for them; its `lab/mutation` entry names `proofs.yml/gate-mutation`. It is the grade of the release again: `Promotion ready` and `promote` need it, and `.github/scripts/promote.cjs` reads it. The `EXEMPT` list of that script names `mutation-start` and `test-summary`; every other job holds a release by its name, a new and unknown one too.

Two releases at most could go out beside a red `Gate — Required`, by the operator's answer of 24 December 2026, while the mutation jobs were still among its needs. The step of `Promotion ready` that counted them went with those needs, and the exception with it: a red `Gate — Required` holds every release.

The change could land only after a release whose `scripts/gate_protected.py` accepts a `Gate — Required` without the mutation jobs, because the `lint` job of a full gate runs the protected grader of the last release on dev. No pull request starts Tests any more, so none can pass this gate with a surviving mutant.

A red gate starts no mutation run. In the run itself the stages wait only on each other. With no shard run, the closing `gate-mutation` job still saves the test statistics the parts measured and ends red.

The summary of the `gate-mutation` job names each survivor by file and mutant, up to 4,000 rows, and each file not graded; when the only shard ran inline in the plan job on dev, the summary of `mutation-plan` holds the same table. The text comes from `scripts/ci_mutation/beside.py`.

A run whose only red jobs are mutation jobs still concludes `failure` in GitHub. `scripts/swarm/dev_red.py` and `scripts/swarm/promotion_watch.py` count it as passed, file no task for it and keep no task blocked by it. A red `Gate — Required` counts as red there.

## Self plant

The `lint-actions` job of a full gate proves the mutation gate on a small sample: with the real test every mutant must be killed, with a weakened test the gate must fail. The three steps run at the end of the job, only when `scripts/ci_mutation` or another input of the gate changed since the base of the run, and `tests/mutation_self_plant/plant.py` of the protected grader grades them. A failed plant or an error in the step fails `lint-actions`, and with it `Gate — Required` and `Promotion ready`. The install stops after 180 seconds and each plant after 120. The install leaves out `basedpyright`, whose Node package was the last and largest download of the plant and which the plant does not use. In the first two gate runs, with that download, the install took 70 seconds and more than 90, the plants 4 seconds, and the job without them took up to 247 of its 600 seconds.

## In a run of its own

`gh workflow run proofs.yml --ref dev -f proof=mutation-gate -f base=<sha> -f head=<sha>` runs the eight mutation jobs for everything `head` changes since `base`, at most eight shards at a time. The run belongs to its own concurrency group, so it never holds the place of a gate, and it is named `Mutation of <head> since <base>`. The next plan reads its kept results like those of a gate, only when it ran on `dev`. A statistics part that does not end green costs only [the files its tests are selected for](#a-lost-statistics-part). With every part lost no shard runs, and the closing `gate-mutation` job fails with `Not graded`.

`python -m scripts.ci_gate_dispatch start-mutation --before <sha> --head <sha>` starts it on `dev`. It starts none while one is unfinished; the next run then also takes the commits no run covered. When the last run was cut, left files for the next gate, lost a shard or has no readable report, the next one starts from the base of that run, so its files stay in range until a run grades them; survivors alone do not hold the base. `graded_all` in `scripts/ci_gate_dispatch.py` reads that from the `mutation-report` artifact. The `mutation-start` job of the Tests workflow calls it on `dev` once `Gate — Required` is green and the promotion ended, so the next gate starts while mutation goes on. A red gate starts none; the next green one covers its commits. The Tests workflow holds no copy of the eight jobs. `scripts/ci_lost_runner.py` watches these runs beside the gates and starts a cut one again once.

On a branch start it by hand, with a full commit or `origin/dev` as the base:

```bash
gh workflow run proofs.yml --ref BRANCH -f proof=mutation-gate -f base=origin/dev
```

A run on a branch reads and saves no kept results and skips the seed job. When its only shard ran inline, the survivors are in the log of `mutation-plan` and in the artifact `mutation-report-0`.

Until 26 December 2026 the Tests workflow held a second copy of these jobs, and until 25 December pull requests ran it. The sections below keep the names and the runs of that time. Two jobs have another name in Proofs, because its focused proofs use the old one:

| In Tests, until 26 December 2026 | In Proofs |
|---|---|
| `mutation-stats` | `gate-mutation-stats` |
| `mutation` | `gate-mutation` |
| `mutation-stats-seed`, `mutation-plan`, `mutation-refine`, `mutation-probe`, `mutation-replan`, `mutation-shard` | the same name |

The fresh session check `one-mutation-run` (`scripts/feature_checks/one_mutation_run.py`) fails when a mutation job appears in Tests again or one is missing in Proofs.

## Required gate proof

No mutation job is a need of
`Gate — Required` in Tests ([Beside the release](#beside-the-release)). The dev
rules require no status check (`.github/rulesets/dev-history.json`,
`dev-no-delete.json`). The proof below ran while they were its needs.

A full Tests dispatch starts only with `gate_plant=true` and serves a gate plant proof; no landing waits for one.

The both-ways proof is two full Tests dispatches with `gate_plant=true` on the
plant branches `diffcheck/ci-323133-2650-t9-green` and
`diffcheck/ci-323133-2650-t9-red`. Both plant branches add `bright()` to
`scripts/term_colors.py`; they differ only in the assertion of
`test_bright_shifts_a_colour_to_its_bright_code`:

| Run | Assertion | Mutation result | Gate — Required |
|---|---|---|---|
| [Green 40460927967](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40460927967), head `461504b` | `colors.bright("31") == "91"` | 4 killed | success |
| [Red 40460931731](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40460931731), head `a4a1bb2` | `colors.bright("31")` (truthiness only) | 3 survived, 1 killed on the changed line | failure, `mutation-stats` the only red need |

On the lab the same proof is two plant pushes on one dev commit, one carrying
the green plant's commits and one the red plant's, each to its own branch under
`diffcheck/lab-plant-`. The lab grades each push as a plant pull request on its
merge base with dev and builds the mutation units of `bright()` beside the
plant's test units ([CI lab mutation units](ci-lab.md#mutation-units)). The
green plant's `mutation` check must succeed with every mutant killed, and the
red plant's must fail on its surviving mutants, which also fails its required
check. Their mutation checks post under `lab-shadow/` until
`lab.authoritative` lists `mutation`. The lab grades only a push from a login on
`.github/workflows/trusted-actors.json`; it records any other push without
grading it.

## Red rate in pull request runs

70 completed, non cancelled Tests pull request runs between
2026-10-26 15:22Z and 23:03Z carried 17 red mutation jobs:

| Cause | Runs | Kind |
|---|---|---|
| Surviving mutants on changed lines | 8 | Real: the gate doing its job |
| Selected tests failing on the unmutated head | 2 | Real: the pull request broke a test |
| Dependabot pull requests: no Dependabot secrets, so `Mint the tcc main ci App token` gets an empty client id | 6 | Tool: every token minting job in those runs fails, not only mutation |
| Shard ran the full 1080 second budget on eight large swarm files | 1 | Tool: budget; files print `not mutated, over budget` and the shard exits 1, so the gate goes red |

The audit's 38% (15 of 40) predates mutation moving into Tests. Excluding
Dependabot runs, one of 64 runs (1.6%) was a mutation tool failure. Cancelled
runs are outside the count. Separately, after the counted window, mutation
planning was killed for memory (exit 137, Tests run 40424698293) between
2026-10-26 23:45Z and 2026-10-27 00:22Z.

The tool failures are routed as swarm follow ups: Dependabot secrets for the
App token, the shard budget for large swarm files, and planner memory.

## Covering tests through production helpers

Mutation planning supplements matching and importing test modules with recorded
dev coverage. A test can reach a changed function through production helpers
without importing the mutated module itself. The planner maps graded lines to
their containing functions or methods, then adds existing `test_*.py` files
whose recorded test contexts executed those units. Coverage of another function
in the same module alone does not qualify.

For example, a Doctor test imports `scripts.doctor.loop`, which calls
`VerdictStore.visible` in `scripts.swarm.health.verdicts`. When that method
changes, recorded execution connects the test to it despite the indirect
import. No extra import or manual call chain configuration is needed. Recorded
execution supplies candidates; it does not prove a test asserts enough to kill
a mutant.

The plan saves the selection by changed source path in
`.mutation-selection.json`, uploaded as `mutation-selection`. Statistics jobs
consume this list, and measured refinement uses the same saved list instead of
repeating import selection. This keeps helper callers in the measured plan and
keeps its statistics keys consistent with the collected parts. If the saved
file is absent, the refine command falls back to import selection.

### Usage and configuration

The Proofs workflow passes the repository to the planner
automatically. Its planning command is:

```bash
python -m scripts.ci_mutation.plan \
  --base "$BASE" \
  --repository "$GITHUB_REPOSITORY"
```

This runs inside CI with dependencies installed and `GH_TOKEN` supplied by the
workflow. Use a mutation run of Proofs; do not
run tests or mutation locally. `--base` defaults to `origin/dev` and `--head`
to `HEAD`. `--repository OWNER/REPO` enables lookup of a usable dev test
dependency record available before the lookup's UTC cutoff. Omitting it uses
import selection only. There is no environment switch for the helper coverage
rule.

Current planning can narrow candidate files to recorded test node ids. See
[Individual tests for statistics](#individual-tests-for-statistics) for the
line coverage rule, compatibility with older function records and whole file
fallbacks. The saved list preserves helper callers and can mix file paths and
node ids; inspect it instead of expecting a fixed test count.

### Inspect the selection

Replace `RUN_ID` and `EVIDENCE_DIR` with the run and a task evidence folder:

```bash
gh run view RUN_ID --log

gh run download RUN_ID \
  --name mutation-selection \
  --dir EVIDENCE_DIR/selection

jq '."scripts/swarm/health/verdicts.py"' \
  EVIDENCE_DIR/selection/.mutation-selection.json
```

A successful lookup prints
`Recorded coverage from dev run RUN_ID adds the tests that executed a changed function.`
Read the returned entries for the expected helper caller, then inspect the
mutation report to establish whether those tests killed the mutant. The
selection artifact is retained for one day;
mutation reports are retained for seven days.

### Selection limits and troubleshooting

| Symptom | Meaning and action |
|---|---|
| `No dev test dependency manifest found; tests are selected by import only.` | Lookup completed without a usable record. Import selection still applies; inspect dev Tests record production and lookup diagnostics before assuming indirect callers were included |
| `Mutation selection fallback` warning | Current code retries a coverage read failure once, then selects every test module for each changed file. Read the preceding attempt errors and repair the record or GitHub access failure; expect more statistics work. See [Unreadable coverage record](#unreadable-coverage-record) |
| Expected helper test is absent | Check the recorded dev run, containing function identity and test file's continued existence. A new call path or renamed function may have no historical execution record; import selection remains available but recorded coverage cannot invent that execution |
| File reports `not mutated, no matching or importing test modules` | Neither selection route supplied a test for a changed file containing functions. Planning fails; supply covering tests and inspect their recorded coverage |
| Candidate file appears as individual node ids | Current drift checks allowed narrowing. Compare those ids with the function's recorded coverage instead of requiring the whole file |
| Selected test still leaves a survivor | Execution coverage does not ensure an assertion detects the change. Read the mutant diff and strengthen the relevant assertion, or obtain an independent equivalent-mutant ruling |

### Delivery evidence

[Pull request 4553](https://github.com/the-cloud-clockwork/agentihooks/pull/4553)
delivered recorded coverage selection and saved-selection refinement on
2026-10-18. Its [source issue](https://github.com/the-cloud-clockwork/agentihooks/issues/4552)
records the original omission:

| Evidence | Result |
|---|---|
| [Original mutation run 39117411178](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39117411178), head `352490e` | Three import-selected files; 27 survivors in `VerdictStore.judge` (7) and `VerdictStore.visible` (20) |
| Dev dependency record from [Tests 39138888661](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39138888661) | 101 files recorded execution of those functions, including `tests/doctor/test_loop.py` and `tests/doctor/test_doctor_cli.py`, reaching them through production loop and CLI helpers |
| [Red mutation run 39140647781](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39140647781) | The helper-coverage and saved-refinement regression tests failed; two failed and four passed |
| [Delivered Tests 39144942050](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39144942050) | Mutation and Gate Required passed on delivered head `96ef387` |

The source investigation also recorded 38 verdict mutants killed and zero
surviving once the loop test was selected on corrected head `b5ef273` in
[run 39117969221, attempt 2](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39117969221/attempts/2).
That head also removed a fallback, so this supports the selection diagnosis but
is not an identical-head replay proving all 27 original mutants killed.
The helper regression fixture and saved-selection refinement regression are
maintained in `tests/test_ci_mutation_planned_selection.py`.

## Unreadable coverage record

When the planner cannot read the recorded dev coverage, it plans with every
test module rather than failing the planning job. A GitHub or artifact hiccup
then costs extra statistics work, never a failed pull request check. The
behavior lives in `read_record` in `scripts/ci_mutation/plan.py` and applies
wherever the planner runs with `--repository`: the `mutation-plan` job of the
Tests run, in the step **Size mutation shards from stored timings**.

### Retry and fallback

The planner reads the record through `find_record` in `scripts/ci_test_plan.py`,
which lists completed dev push Tests runs, lists each candidate's artifacts,
reads its unit shard jobs and downloads its `dep-manifest` zip, all through
`gh api`. On a dev gate the job first restores the records the pushes to `dev`
keep in the `dep-records-` cache and names their folder in `DEP_RECORDS`; a
record found there is not downloaded. One read can end three ways:

| Read outcome | Planner behavior | Log |
|---|---|---|
| A usable record | Import selection plus the tests whose recorded coverage reaches the change, narrowed as described in [Individual tests for statistics](#individual-tests-for-statistics) | `Recorded coverage from dev run RUN_ID adds the tests that executed a changed function.` |
| No usable record, every request answered | Import selection only. No retry; a missing record is an answer, not a failure | `No dev test dependency manifest found; tests are selected by import only.` |
| The read raised a read error | Wait `RECORD_RETRY_SECONDS` (10), read again with the same cutoff time. A second success plans normally; a second failure falls back | `Reading the recorded dev coverage failed on attempt N: REASON` per failed attempt |

A read error is any exception in `RECORD_ERRORS`: a failed or timed out `gh api`
call (`subprocess.SubprocessError`), `OSError`, `ValueError` (unparsable JSON and
an unusable manifest zip or schema included), `KeyError` and
`zipfile.BadZipFile`. Any other exception still fails the step.

After the second failure the planner prints one warning annotation, which
appears on the run summary:

```text
::warning title=Mutation selection fallback::The recorded dev coverage could not be read, so every test module is selected for each changed file: CalledProcessError: gh: Server Error (HTTP 502)
```

`REASON` is the exception class and the `gh` stderr text, decoded with
replacement characters for undecodable bytes; without stderr it is the
exception message. `find_record` wraps a corrupt `dep-manifest` zip, a missing
`manifest.json` or an invalid schema as `UnusableRecord`, so those reasons read
`UnusableRecord: Dev run RUN_ID: File is not a zip file` or
`UnusableRecord: Dev run RUN_ID: "There is no item named 'manifest.json' in the archive"`.
The planner keeps the reason from the second attempt.

In the fallback, every changed source file gets every `test_*.py` file under
`tests/`, at any depth, as its selection. No recorded coverage is consulted and
no narrowing runs, so the selection is a superset of what a readable record
would have produced. The plan still validates the selection, writes
`.mutation-selection.json`, sizes shards and statistics parts from it and
continues. Statistics then collect the whole suite for those files, so expect
more statistics parts and a longer statistics phase on that run.

### Configuration

The fallback has no switch. The planner command is the existing CI step:

```bash
python -m scripts.ci_mutation.plan --base "$BASE" --repository "$GITHUB_REPOSITORY"
```

The step needs `GH_TOKEN` for `gh api`. The retry delay is the
`RECORD_RETRY_SECONDS` constant, one retry is fixed, and each `gh api` call
times out after 60 seconds. Without `--repository` the planner reads no record
and uses import selection.

### Inspect a run

Find the planner step's lines in the job log:

```bash
gh run view RUN_ID --log | grep -E "Reading the recorded dev coverage failed|Mutation selection fallback|Recorded coverage from dev run|No dev test dependency manifest"
```

A recovered read shows one `attempt 1` line followed by `Recorded coverage from
dev run`. A fallback shows both attempt lines and the warning. Confirm the
selection with the planner artifact, downloaded as in
[Inspect the selection](#inspect-the-selection):

```bash
jq -r '.[] | length' EVIDENCE_DIR/selection/.mutation-selection.json | sort -u
```

In a fallback every changed file lists the same count, the number of test
modules in the tree.

### Limits and troubleshooting

| Symptom | Meaning and action |
|---|---|
| `Mutation selection fallback` warning on one run | The record read failed twice. Read the reason; a transient `HTTP 5xx` or timeout needs nothing, and the next run reads the record again |
| The same warning on every run | The failure is persistent. A `gh` authentication or permission error points at `GH_TOKEN`; a reason starting `UnusableRecord: Dev run RUN_ID:` (raised by `_usable` in `scripts/ci_test_plan.py`) names a dev run whose `dep-manifest` zip or schema is unusable, which the planner reads again on every attempt; repair the record production on dev |
| Statistics take much longer than usual | Expected after a fallback: the whole suite runs for each changed file. Check the warning before diagnosing the statistics shards |
| Planning step fails with a traceback | The exception is outside `RECORD_ERRORS`, or the failure is elsewhere in planning; read the traceback |
| `attempt 1` line followed by a normal plan | The retry recovered; the selection is the coverage based one |

The fallback covers reading the record only. A failed upload or download of
the planner's own selection artifact between jobs is a separate transfer
failure; see [Empty pull request runs](#empty-pull-request-runs).

### Delivery evidence

[Pull request 5201](https://github.com/the-cloud-clockwork/agentihooks/pull/5201)
delivered the retry and fallback on 2026-10-20 for
[issue 5199](https://github.com/the-cloud-clockwork/agentihooks/issues/5199).

| Evidence | Result |
|---|---|
| [Mutation run 39263117668](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39263117668), 2026-10-19 | Planning failed downloading the `dep-manifest` artifact zip with a `gh api` `CalledProcessError` |
| [Mutation run 39227109213](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39227109213), 2026-10-19 | Planning failed listing dev runs with a `gh api` `CalledProcessError` |
| [Red Proofs 39399678910](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39399678910) | Tests only: 6 failed, 50 passed on the old planner |
| [Green Proofs 39400480288](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39400480288) | 149 passed across the planned selection, plan and mutation workflow test modules on the delivered head |

The source investigation found the artifact unexpired and downloadable
afterwards, and the run listing reads no artifact. Nothing observed showed that
the organization's private artifact storage quota, reported over its included
amount the same day, caused either failure; the old planner discarded the `gh`
stderr, which the fallback reason now carries. The regression cases are
`test_plan_retries_an_unreadable_record_once_then_selects_every_test` and
`test_record_failure_names_the_gh_error_text` in
`tests/test_ci_mutation_planned_selection.py`: one failure then a recovered
read keeps the coverage selection, and two failures from a 502, a timeout, a
bad zip, unparsable JSON or a missing manifest select every test module.

## Individual tests for statistics

Statistics collect the tests that reach the changed code instead of every test
in each candidate file. Recorded dev coverage still brings in callers through
production helpers. Narrowing then chooses test function or method node ids
within those files, so unrelated tests in a large file need not run during
statistics preparation.

With a manifest containing per-test `lines`, the planner selects tests whose
recorded executed source lines intersect the graded lines. It maps current
lines back to recorded lines, preserving coverage when earlier edits shift
line numbers. Equal-length replacements map to their old lines; changed lines
elsewhere since the record are considered too. A test reaching only another
line in the same function can be excluded when this mapping is available.
An older manifest without `lines` uses recorded function or method units
instead: every test reaching a changed function remains eligible.

For example, two tests in one file call different branches of `visible`.
Changing a line executed only by `test_visible_pending` can produce this saved
selection when line contexts are complete and drift permits narrowing:

```json
{
  "scripts/swarm/health/verdicts.py": [
    "tests/test_verdicts.py::test_visible_pending",
    "tests/doctor/test_loop.py::TestLoop::test_visible_verdict",
    "tests/test_legacy_verdicts.py"
  ]
}
```

These names illustrate the format. The second entry represents an indirect
helper caller; the last represents a file retained because its contexts are
incomplete. Selection is at test function or method granularity: parameter
suffixes are removed for selection, keeping the function's parameter cases.
Consumers also accept recorded ids carrying xdist `@group` suffixes. Statistics
partitioning, duration estimates, per-path filtering and cache identity accept
the mixed list.

A changed file whose changed lines hold no mutant, such as an entry added to a
table at module level, brings no test: the plan writes an empty list for it and
the run reports it as graded with no mutant.

### Conservative fallbacks

Missing evidence broadens selection. It never authorizes discarding a covering
test merely to meet a time target.

| Record or intervening change | Selection behavior |
|---|---|
| Candidate test file changed since the manifest, a defined test has no recorded id, a test has no recorded units, or a line manifest lacks that test's line context | Keep that whole candidate test file |
| A changed function has no recorded unit | Keep candidate files whole for that source path |
| Manifest has no commit | Disable narrowing; retain candidate files |
| A shared test helper or a conftest below the root one changed | Keep whole the test files that import it, directly or through other files in `tests/`; a path through `hooks` or `scripts` adds none. Of a helper the root conftest loads, only the test files that import it themselves |
| Dependency inputs, a job that collects tests or a Python module outside the measured roots changed | Narrowing goes on; the tests that opened the changed file are added |
| The root `tests/conftest.py` or `tests/__init__.py` changed | Narrowing goes on and nothing is added: the record names them for about one test of nearly every file, because the first test to load them is recorded as their reader |
| The manifest is older and has no `lines`, and one of the inputs in the three rows above changed so that it can reach every test | Disable narrowing; retain candidate files |
| Inserted or deleted source cannot map directly | Include tests reaching the affected recorded functions; added or removed modules use their recorded units |
| Import-time source changes or replaced lines outside a function that change the module shape | Include tests reaching recorded units in that module. Edits that leave the shape unchanged keep line selection; see [Class body edits outside a function](#class-body-edits-outside-a-function) |
| Changed data file was opened by a recorded test, as one of its `files` or a file in its `outside` list | Retain that test as a covering candidate |
| Narrowing would leave a source path with no tests | Keep its original candidate list |

#### Class body edits outside a function

An edit to a plain class attribute, such as a dataclass field or a constant in
a class body, no longer selects every test that touched the file. Selection for
that file comes from the tests that executed the changed function lines and the
functions enclosing inserted or deleted lines, as for any other edit inside a
function.

The planner compares the module's shape before and after each change between
the manifest commit and the head. The shape is the list of top level
statements, where a class is reduced to its name, bases, keywords and
decorators, its methods by name and decorators, its nested classes reduced the
same way as a top level class, and its attributes whose value is a dict
literal. A top level function is reduced to its name and decorators, so its
signature and body are not part of the shape. Every other top level statement,
such as an assignment or an import, is compared in full. Plain class attributes
and method bodies are not part of the shape.
No module wide fallback is added when the shape is unchanged, or when every
top level change is additive: new imports, new undecorated functions, new
assignments to unused names, or new entries appended to an existing top level
list, tuple, set or dict literal, where a dict gains new constant keys and no
new entry contains a call. That last exemption covers
only a top level assignment; the same append to a dict literal inside a class
body changes the shape.

| Change outside any function | Module shape | Selection for that file |
|---|---|---|
| A class attribute value changes, `X = 1` to `X = 2`, annotated or not | Unchanged | Tests that executed the changed lines |
| A class attribute is added or removed, such as a new dataclass field | Unchanged | Tests that executed the changed lines |
| A class attribute whose value is a dict literal changes, such as a dispatch table | Changed | Every test reaching a recorded unit of the module |
| A top level assignment changes, `SETTING = 1` to `SETTING = 2` | Changed | Every test reaching a recorded unit of the module |
| A new entry is appended to a top level literal, `HANDLERS = {"a": f}` to `HANDLERS = {"a": f, "b": g}` | Changed, exempt as additive | Tests that executed the changed lines, plus tests that executed a line reading that table, plus any test that executed a line of that file and whose own test file names the table. A dict subscript lookup outside a `try` block is not counted as a read, because only a test passing the new key reaches the new entry |
| A class base, keyword or decorator changes | Changed | Every test reaching a recorded unit of the module |
| A decorator on a function or method is added, removed or changed | Changed | Every test reaching a recorded unit of the module |
| A method or nested class is added, removed or renamed | Changed | Every test reaching a recorded unit of the module |
| The new source does not parse while the old one does | Changed | Every test reaching a recorded unit of the module |

A replaced line still maps to its recorded line, so a test whose recorded
lines include the changed class body line is selected. An inserted or deleted
line inside a function still adds the tests reaching that function, and a
replaced function header line still adds that function's tests. The table rows
that mean "changed" are the cases where a top level rebinding, a new dispatch
entry or a changed decorator can alter behavior in code no changed line
belongs to.

For example, a pull request adds one field to a configuration dataclass and
changes one line in the method that reads it. The names below illustrate the
shape of the measured change; they are not the store's source:

```diff
 @dataclass
 class Config:
     slug: str
+    mode: str = "legacy"

 class Store:
     def config(self, slug: str) -> Config:
-        raw = self._read(slug)
+        raw = self._read(slug) or {}
         return Config(**raw)
```

The shape of the module is the same before and after, so the selection for
that file holds the tests whose recorded lines include the changed `config`
line, plus helper callers and any whole files the other fallbacks keep. Before
this rule, the added field selected every test reaching any unit of the
module.

##### Configuration

There is no switch or threshold. The rule runs inside the existing planner
command whenever a usable line manifest is found, and does not apply when the
manifest is missing or narrowing is disabled by the drift rows above.

##### Inspect the class body selection

Download the selection as in [Inspect the selection](#inspect-the-selection)
and count the entries for the changed file. A count near the number of tests
reaching any unit of the module means the module wide fallback fired:

```bash
jq -r --arg path scripts/swarm/store.py '.[$path] | length' \
  EVIDENCE_DIR/selection/.mutation-selection.json
```

##### Troubleshooting

| Symptom | Check |
|---|---|
| A class field edit still selects thousands of tests | Look for another change in the same file since the manifest commit: a top level assignment, a decorator, a new or removed method, or a dict literal class attribute changes the shape and restores the module wide fallback |
| A test that reads the new attribute is absent | The attribute line itself runs at import time, so only tests whose recorded lines include the changed line or a changed function line are selected. Change or cover a function line that reads the attribute, or rely on the test's file being kept by another fallback |
| A survivor appears in code that reads the attribute | The mutant's line was not executed by a selected test. Add a test that executes that function line; the next dev record carries it |

##### Delivery evidence

[Pull request 7170](https://github.com/the-cloud-clockwork/agentihooks/pull/7170)
delivered this rule for issue 7165. The measurement used one `SwarmConfig`
field and one `RedisStore.config` line on a proof branch, read through the
Proofs mutation workflow:

| Run | Selection for `scripts/swarm/store.py` | Shards |
|---|---|---|
| [Before, Proofs 40193087658](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40193087658) | 7216 tests | About 976 s of the 1080 s budget; seven of ten shards ran out the budget on the original repair |
| [After, Proofs 40310822438](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40310822438) | 583 tests | Nine shards, each completed in 640 to 1040 s |
| [Planted fault, Proofs 40219199912](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40219199912) | 566 tests | A fault planted in the engine default of the reader; all 64 mutants killed and the report green |

The regression cases are
`test_statistics_select_only_contexts_executing_the_edited_branch`, with the
`constant`, `dropped`, `rebound` and `decorator` modes, and
`test_only_top_level_statement_edits_change_the_module_keys` in
`tests/test_ci_mutation_planned_selection.py`.

Escape-only tests do not supply recorded mutant coverage: their child process
uses a light bootstrap that does not record trampoline hits. They cannot
substitute for a test that executes the instrumented function. Missing contexts
still trigger the conservative file fallback above.

### Configuration and inspection

The existing CI planner command with `--repository "$GITHUB_REPOSITORY"`
enables recorded selection automatically. There is no separate environment
switch or time threshold for choosing individual tests. The manifest's
available coverage and intervening changes determine the granularity. Without
a usable dev manifest, selection uses matching and importing modules; a
coverage lookup failure follows the broader fallback described above.

Use the [selection download example](#inspect-the-selection) to inspect one
source path, or list every source and selected entry:

```bash
jq -r 'to_entries[] | .key as $source | .value[] | [$source, .] | @tsv' \
  EVIDENCE_DIR/selection/.mutation-selection.json
```

A `::` entry selects a test function or method; a bare `.py` entry selects a
whole file. Check the statistics job and mutation report as well: fewer entries
alone do not establish equal mutant grading or a shorter job wall time.

| Symptom | Check |
|---|---|
| A large test file remains whole | Compare it with the manifest commit, check recorded test ids and contexts, and inspect shared helper or dependency drift |
| Many ids from the same function remain | Check whether the manifest has `lines`; older records select by function. Current records also broaden when line mapping is unsafe |
| A helper caller disappears | Check that its recorded context executes the changed line or fallback unit and the test file still exists; preserve the helper inclusion rule |
| Statistics time differs from the sum of selected durations | Collection, instrumentation, setup, runner contention and cache reuse also affect wall time; compare the same source, record and duration corpus |

### Line contexts in the dependency manifest

The line rule depends on the dev dependency manifest that the full-scope Tests
run records. Python 3.12 unit shards run with `--cov-context=test`;
each shard builds its part of the record with
`python -m scripts.dep_manifest build --partial`, and the
`Build the test dependency manifest` step merges the parts with
`python -m scripts.dep_manifest merge`. The `dep-manifest` artifact holds
`manifest.json`, which is also cached under `dep-manifest-<sha>` when Gate
Required passes. Mutation planning reads that record through the
`--repository` lookup described above.

| Manifest field | Content |
|---|---|
| `version` | `2` |
| `commit` | The dev commit the coverage was recorded on; drift checks compare the pull request against it |
| `units` | Every recorded function, method or module unit, as `path::Qualified.name` or `path::<module>` |
| `tests` | Per test: `units` (indexes into `units`), data `files` it opened, `escapes` for escape-only child processes, and, once a lab verdict noted them, the `outside` files it opened outside its record |
| `lines` | Per test: each measured source path and the sorted line numbers that test executed |

Test ids come from the coverage context with its phase suffix after the last
`|` removed, so setup, call and teardown lines of one test merge into one
entry. A test executes a line when coverage recorded that line inside the
test's context; a line reached only during an import in another test's context
belongs to that other test. A `tests` entry with no `lines` entry is selected
whenever planning considers it, never dropped.

Download the record a dev run produced and count the tests that execute each
line of one function. Replace `DEV_RUN_ID` and `EVIDENCE_DIR` with the dev run
and a task evidence folder:

```bash
gh run download DEV_RUN_ID --name dep-manifest --dir EVIDENCE_DIR/manifest

jq -r '[.version, .commit, (.tests | length), (.lines | length)] | @tsv' \
  EVIDENCE_DIR/manifest/manifest.json

jq -r --arg path scripts/swarm/health/verdicts.py \
  '[.lines[] | .[$path] // [] | .[]] | group_by(.) | map("\(.[0]) \(length)") | .[]' \
  EVIDENCE_DIR/manifest/manifest.json
```

List the tests that execute one line, and the tests that have no line context
and therefore keep their whole file:

```bash
jq -r --arg path scripts/swarm/health/verdicts.py --argjson line 27 \
  '.lines | to_entries[] | select(.value[$path] // [] | index($line)) | .key' \
  EVIDENCE_DIR/manifest/manifest.json

jq -r '[.tests | keys[]] - [.lines | keys[]] | .[]' \
  EVIDENCE_DIR/manifest/manifest.json
```

Dev run [39910141570](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39910141570)
on `cbf887e` recorded 42,974 tests, 42,972 of them with line contexts. In
`VerdictStore.visible`, 935 tests executed the method's first body line, 194
reached the loop body, and one,
`tests/doctor/test_loop.py::test_a_legacy_verdict_adopts_evidence_identity_without_returning_on_new_wording`,
executed line 27. Under the function rule a change to line 27 selects all 935
tests; under the line rule it selects that one test, plus any helper caller,
fallback unit or whole file the conservative rules keep. The two tests without
line contexts were Postgres ledger tests and keep their whole files.

| Symptom | Check |
|---|---|
| `jq` reports `null` for `lines` | The record predates line contexts; selection falls back to function units for every test |
| A test listed for the line is missing from the selection | Check that its file still exists and is named `test_*.py`; recorded files that are gone or renamed are not added as candidates |
| A test that never reaches the changed line is selected | It has no line context, it opened a changed data file, or the line falls in an insertion, deletion, import-time change or replaced block the mapping cannot place |
| The line numbers in `lines` differ from the pull request's | The record is from `commit`; planning maps the pull request's lines back through the diff from that commit before comparing |

### Delivery and measurement limits

[Pull request 4710](https://github.com/the-cloud-clockwork/agentihooks/pull/4710)
delivered individual test ids using function coverage. Its reported red
[Tests run 39216973077](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39216973077)
selected whole files in the narrowing regression. Its green
[Tests run 39221081659](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39221081659)
passed selected units, statistics, three mutation shards and the gate. The
recorded verdict-store replay selected 562 seconds before and 422.5 seconds
after; 788 recorded tests reached `VerdictStore.visible`. The source request's
528 seconds and approximately 26-second covering share were investigation
figures, not the delivered replay's result.

The later [pull request 4809](https://github.com/the-cloud-clockwork/agentihooks/pull/4809)
delivered the current line coverage selection requested in
[issue 4792](https://github.com/the-cloud-clockwork/agentihooks/issues/4792).
Red Proofs runs
[39251990627](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39251990627)
(recording and selection regressions) and
[39253762512](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39253762512)
(fallback regressions) failed on the old selection; green Proofs run
[39258209332](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39258209332)
passed the 86 regression checks. Its
[paired proof 39258204668](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39258204668)
reported 530 entries / 373.63 stored test seconds before and 115 entries /
20.33 seconds after, with all 38 mutation verdicts equal. Both sides used the
same source, tests, contexts and durations. This is a different recorded corpus
from the earlier replay; the two reductions must not be combined. The later
[green Tests run 39260211042](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39260211042)
graded all 187 planned mutants, with 183 killed, four independently cleared and
zero failures. These proofs establish selection behavior and sample grading;
they do not establish the requested ten-before versus ten-after statistics
job wall-time comparison.

## Continuation publication

When a successor continues an existing pull request, `swarm publish` and the
Stop push gate select the retained pull request branch when its tracking ref
is an ancestor of the new head. They do not additionally push the successor's
prepared branch, so one publication produces one branch push and the pull
request Tests run grades the new head. See [continuation usage, configuration and failures](../pillars/swarm.md#continue-an-existing-pull-request-with-one-push).

If the same head appears on two branches, compare both branch names with the
publication result and continuation record. Check for a separate manual push
of the prepared branch. If ancestry no longer holds after restacking, a new
prepared branch can be the intended publication target.

## Mutation statistics and shard worker sizing

The `mutation-stats` jobs fork one process per statistics bucket, and each
`mutation` shard passes `--max-children` to mutmut. In CI both counts are now
capped by the runner container's CPU quota, so a batch runner limited to three
CPUs on a sixteen core node starts three buckets or three mutmut children
instead of sixteen.

`worker_count` in `scripts.ci_mutation.selection` takes the CPU count each step
can see and returns:

| Environment | Worker count |
|---|---|
| `CI` set to a non-empty value, finite CPU quota | `max(1, min(CPU count, int(quota)))` |
| `CI` set to a non-empty value, no finite quota | the CPU count |
| `CI` unset or empty | `min(CPU count, 2)` |

The quota comes from `quota_cpus` in `scripts.ci_cpu_quota`, the helper the
unit shards and the Proofs `tests` proof use. It reads every finite cgroup
v2 `cpu.max` or v1 `cpu.cfs_quota_us` and `cpu.cfs_period_us` limit on the
process's cgroup path and its parents and keeps the smallest. A fractional
quota is truncated; a quota below one CPU still gives one worker.

| Step | CPU count read | Further cap |
|---|---|---|
| **Collect one stats part for every mutation shard** (`mutation-stats`) | `os.sched_getaffinity(0)` | `stats_shards` makes at most one bucket per test unit, so a selection of two test files never forks more than two buckets |
| Statistics of a `python -m scripts.ci_mutation` run without `--stats`, collected inline before mutating | `os.sched_getaffinity(0)` | the same `stats_shards` cap |
| **Mutate dispatched Python files** (`mutation`) and **Mutate the only shard in the statistics job** | `os.cpu_count()` | none |

`stats_shards` keeps files that share an `xdist_group` in one
bucket, so the number of buckets can be lower than the worker count. A shard
given `--stats` reuses the collected parts and forks no buckets.

For example, on a runner with sixteen visible CPUs and a `cpu.max` of
`300000 100000`:

| Selected test units | Statistics buckets | mutmut `--max-children` |
|---|---|---|
| 40 | 3 | 3 |
| 2 | 2 | 3 |

With a `cpu.max` of `250000 100000` both values for 40 units are 2; with
`50000 100000` they are 1.

### Configuration

There is no input, flag or environment variable for this worker count. Change
it by changing the runner's CPU limit or CPU affinity; a CPU request without a
limit sets no finite cgroup quota, so the step uses every visible CPU. The cap
does not limit processes a test starts itself.

Local runs, where `CI` is unset, keep the two worker limit from the local
mutation run. Run the mutation gate in CI, not on the shared host.

### Inspect a run

The selection does not print its worker count. Read the runner's quota and the
job wall times instead:

```bash
gh api "repos/the-cloud-clockwork/agentihooks/actions/runs/<run-id>/attempts/1/jobs?per_page=100" \
  --jq '.jobs[] | select((.name|startswith("mutation-stats")) or (.name|startswith("mutation ("))) | [.name, .runner_name, .started_at, .completed_at] | @tsv'
```

To see the quota a runner image exposes, run the same helper the unit shards
log, in a CI step on that runner label:

```bash
python -m scripts.ci_cpu_quota
```

It prints `pytest workers N: cpu quota Q, affinity A` on standard error and the
count on standard output. `cpu quota None` means no finite limit was found, so
the mutation steps use every visible CPU.

| Symptom | Check |
|---|---|
| Statistics or shards start as many workers as the node has cores | The runner has no finite CPU limit; `cpu quota None` in the helper output confirms it. |
| Fewer statistics buckets than the quota | The selection has fewer test units, or several files share an `xdist_group`. |
| One worker on a multi-CPU runner | The quota is below two CPUs, or `CI` is unset or empty and the CPU count is one. |
| Two workers in a local run | Expected: local runs cap at two. |

### Worker sizing delivery evidence

[Pull request 4979](https://github.com/the-cloud-clockwork/agentihooks/pull/4979)
merged on 20 October 2026 at 02:48 UTC. Its
[red run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39343122438)
failed the new quota cases with `--max-children 16`, and the
[green run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39344403807)
passed `mutation-plan`, `mutation-stats` and `mutation`. The regression
`test_local_selection_caps_mutation_and_stats_workers` covers sixteen CPUs with
quotas of 3, 2.5 and 0.5, a request below the quota, no quota and local runs.

Job wall times were read with the source task's sampler: successful first
attempts of pull request Tests runs, counting only `mutation-stats` jobs whose
**Collect one stats part for every mutation shard** step succeeded and
`mutation` jobs whose **Mutate changed Python files** step succeeded, all on
`anton-oss-batch` runners. Wall time is `completed_at` minus `started_at`, so
runner queue wait is excluded.

| Sample | Jobs started | Statistics jobs | Shard jobs |
|---|---|---|---|
| Before the merge | 19 October 10:26 to 23:11 UTC | 397 jobs, median 199 s, mean 189.9 s, p90 277 s | 263 jobs, median 102 s, mean 170.9 s, p90 399 s |
| After the merge | 21 October 08:00 to 11:03 UTC | 47 jobs, median 129 s, mean 131.6 s, p90 184 s | 39 jobs, median 121 s, mean 114.0 s, p90 177 s |

The samples are unequal in size and window, the after read was cut short by
GitHub API errors, and other mutation changes merged between the two windows,
so the drop cannot be attributed to worker sizing alone. To repeat the
comparison, sample equal counts of at least ten runs on each side and keep the
selected test counts comparable:

```bash
gh api -X GET repos/the-cloud-clockwork/agentihooks/actions/workflows/test.yml/runs \
  -f event=pull_request -f per_page=100 -f created='<start>..<end>' --paginate \
  --jq '.workflow_runs[].id' | head -n 40
```

Then read each run's `attempts/1/jobs` with the job query under
[Inspect a run](#inspect-a-run).

## Shard planning from the batch runner CPU quota

The mutation jobs run on the standard runner set, and a batch runner
here is a runner of that set. Its CPU limit is four, and the planners still plan
for three workers, so their estimates leave room.

The mutation planner sizes shards and statistics parts for three test
workers on each batch runner. Before this change it assumed four, so its estimates were
optimistic by a third and a shard could run past its budget.

Planning steps run on the light or the standard runner, and a light runner's
own CPU limit says nothing about the runner that grades, so no planning step
reads the quota from its cgroup. Each one passes `MUTATION_SHARD_CPU_QUOTA`, and
`shard_workers` in `scripts.ci_mutation.plan` turns it into a worker count
with `worker_count` from `scripts.ci_cpu_quota`, the same function the unit
shards and the Proofs `tests` proof use to choose their pytest workers.

| `MUTATION_SHARD_CPU_QUOTA` | Planned workers |
|---|---|
| unset or empty | 4 |
| `3` | 3 |
| `4` or higher | 4 |
| `2.5` | 2 (a fractional quota is truncated) |
| `0.5` | 1 (never below one) |
| not a number | the planning step fails with a `ValueError` |

The rule is `max(1, min(4, int(quota)))`, with four as the CPU count, so the
variable can lower the planned workers but never raise them above four.

### Shards past the batch runner pool

The batch pool holds six runners (`BATCH_RUNNERS` in `scripts.ci_mutation.plan`), and the planners may ask for twice that, twelve shards (`SHARD_CEILING`, two `RUNNER_WAVES`). Shards past the sixth queue on the pool and start as the first wave finishes, so a change whose work exceeds six shards is still graded whole; it takes about two shard budgets of wall time instead of one. The measured planner raises the shard count until the slowest shard fits its budget less setup, up to that ceiling.

Only a plan whose slowest shard still overruns at the ceiling fails at plan time with **Mutation plan over budget**. When one mutant, or one unit of a split mutant, alone needs more than a shard holds, the message names that mutant and asks for its covering tests to be shortened or split, since no shard count or pull request split can grade it. Otherwise the message names the twelve shards in two waves of six runners and asks for at least the change's worker seconds divided by what those twelve shards hold, and never fewer than two, pull requests.

When the plan holds mutants of changed functions no test calls in process, either over budget message, at plan time or after the early stage, ends by naming those functions with how many of the change's mutants they hold and how many of its worker seconds those mutants carry. The measured plan prices each such mutant at `MUTANT_SECONDS` alone, since mutmut grades it `no tests` without running a test; it still counts as a failure on a changed line. Until 24 December 2026 the plan priced it as if it ran the slowest tested function's tests, or sixty seconds of tests when those took less, and full gate 51678106793 refused its whole batch for 909 such mutants at 341,485 of 403,951 worker seconds. On the ledger cutover, [pull request 11561](https://github.com/the-cloud-clockwork/agentihooks/pull/11561), the `mutation-measured-plan` artifact of Tests run 43943313510 priced 58 such mutants, in three functions, at 64698 of its 93282 worker seconds. The plan records the functions under its `untested` key, which the replan keeps.

| Measured worker seconds at three workers | Shards | Result |
|---|---|---|
| up to 16200 | up to 6 | one wave |
| 16201 to 32400 | 7 to 12 | two waves, every mutant graded |
| over 32400, or one unit over 2700 | 12 | refused at plan time |

### What the worker count sizes

| Planner call | Step | Effect of fewer workers |
|---|---|---|
| `shard_count` | **Size mutation shards from stored timings** (`plan`, target 120 s) and **Refine mutation shards from measured statistics** (`refine`, target 240 s) | Shards = `ceil(worker seconds / (workers * target))`, capped by the shard limit of ten and the mutant count, so more shards are planned for the same work |
| `slowest_bucket` and `stats_part_count` | **Size mutation shards from stored timings** | Each statistics part forks one bucket per worker; the slowest bucket grows, so the step can choose more `Stats parts` to stay within the 60 s statistics target. Past the limit of ten it adds parts, up to 24, while the slowest bucket is still above 240 s. When that needs more than four parts, each part is a job of its own, so the step then takes the smaller count with the lowest `(jobs + 1) * (65 s + slowest bucket)`: the waiting plus the runner seconds, with the 65 s a job spends outside its tests. Four parts or fewer share the runner of the plan job, so they are taken only while their slowest buckets together stay inside 240 s (`runner_bucket`): run [52254501532](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/52254501532) put three parts there because one test of 703 s set the floor, and all three ended at the limit. Otherwise it keeps at least five, as long as `--limit` allows as many (CI uses ten), and takes no smaller count whose slowest bucket is above 160 s, because a part takes longer than its bucket and has a budget of 1080 s. A test file or case no stored time matches weighs the mean of the timed ones; a file with some timed cases counts those only. At 0.01 s each, a branch run that held times for 1749 of 4038 test files estimated 176 s for parts that took up to 998 s. The step prints `Estimated seconds of a statistics part`, 45 s plus 1.7 times the slowest bucket, that of parts sharing a runner added up (`STATS_PART_FIXED_SECONDS`, `STATS_PART_FACTOR`), fitted on the longest part of 16 gates on `dev` from 25 to 27 December 2026 |
| `plan_shards` | **Refine mutation shards from measured statistics** | The measured plan records the count in its `workers` field |

For example, a measured plan of 2880 worker seconds with the 240 second
target gets `ceil(2880 / (3 * 240))` = 4 shards at a quota of 3, and
`ceil(2880 / (4 * 240))` = 3 shards at a quota of 4. Twelve test files of ten
seconds each in one statistics part give a slowest bucket of 40 seconds at
three workers and 30 seconds at four.

### Configuration

Every step that runs a mutation planner sets the variable to the three
workers it plans for:

| Workflow | Step |
|---|---|
| `proofs.yml` | **Size mutation shards from stored timings** in the `mutation-plan` job |

A new planning step needs the same entry:

```yaml
      - name: Refine mutation shards from measured statistics
        env:
          MUTATION_SHARD_CPU_QUOTA: "3"
        run: python -m scripts.ci_mutation.measured --bases "$BASES" --stats .mutation-stats
```

`test_every_mutation_planning_step_reads_the_batch_runner_cpu_quota` scans
every workflow for steps that run `scripts.ci_mutation.plan`,
`scripts.ci_mutation.measured` or `scripts.ci_mutation.replay prepare`, and
fails when any of them lacks
`MUTATION_SHARD_CPU_QUOTA: "3"`. When the batch runner's CPU limit changes,
change the value in every one of those steps and in that test together.

The variable only affects planning. The mutation and statistics jobs still
choose their own workers from the quota they read on the batch runner, as
described under
[Mutation statistics and shard worker sizing](#mutation-statistics-and-shard-worker-sizing).

### Inspect a plan

At most twelve statistics parts run at once, so a gate leaves main pool runners to pushes to dev.
The plan step prints `Mutation shards: N` and `Stats parts: P`; the
`mutation-refine` job prints `Measured mutation worker seconds` and `Measured mutation shards`.
The measured plan carries the worker count it was sized with:

```bash
gh run download RUN_ID --name mutation-measured-plan --dir EVIDENCE_DIR/plan
jq '{workers, shards, estimated_worker_seconds, shard_worker_seconds}' \
  EVIDENCE_DIR/plan/plan.json
```

To confirm the batch runner's real quota, run `python -m scripts.ci_cpu_quota` in a CI step on the batch runner
label; it prints `pytest workers N: cpu quota Q, affinity A`.

| Symptom | Check |
|---|---|
| `workers` is 4 in a measured plan | The planning step does not set `MUTATION_SHARD_CPU_QUOTA`, or the head predates pull request 5140. |
| Shards still run out of budget with `workers` at 3 | Compare the batch runner's `cpu quota` with the variable; a lower quota on the runner means the value in the workflows is stale. |
| A planning step fails with `could not convert string to float` | `MUTATION_SHARD_CPU_QUOTA` holds a non-numeric value. |
| The workflow scan test fails | A planning step was added or renamed without `MUTATION_SHARD_CPU_QUOTA: "3"`. |

### Shard planning delivery evidence

[Pull request 5140](https://github.com/the-cloud-clockwork/agentihooks/pull/5140)
merged on 20 October 2026 at 08:41 UTC. Its
[red Proofs run 39376352913](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39376352913)
on the tests-only head planned three shards at a quota of 3, where three
workers need four shards, and failed the workflow scan; the quota 4 case passed. The
[green Proofs run 39376809049](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39376809049)
passed 151 plan, mutation workflow and selection tests. The regression
`test_shards_are_sized_by_the_workers_the_batch_runner_quota_starts` covers
quotas of 3 and 4 across `shard_count`, `slowest_bucket` and `plan_shards`.
No shard wall time comparison was recorded for this change.

## Single shard plans in the statistics job

In a mutation run a plan with
one statistics part and one shard mutates that shard inside `mutation-stats (0)`
and skips the separate `mutation` job. The shard no longer waits for a second
batch runner, a second checkout and a second dependency install. Plans with two
or more shards or two or more statistics parts keep their separate `mutation`
shard jobs. Which mutants are graded, the tests that run them and the report
format are unchanged.

### When the shard runs inline

The decision reads two outputs of `mutation-plan`:

| `shards` | `stats_parts` | `forwarded` | Statistics job | `mutation` job |
|---|---|---|---|---|
| `[0]` | `[0]` | not `true` | Collects its part, then runs **Mutate the only shard in the statistics job** | Skipped |
| `[0]` | `[0]` | `true` | Runs no mutation step; the plan job already uploaded `mutation-report-0` | Skipped |
| `[0]` | two or more parts | any | Collects its parts | One shard job, `mutation (0)` |
| two or more shards | any | any | Collects its parts | One job per shard |

`python -m scripts.ci_mutation.plan` writes `shards` and `stats_parts` from its
measured shard and part counts. An empty change set sets both to `[0]`; see
[Empty pull request runs](#empty-pull-request-runs).

The inline step runs after **Upload mutation stats part**, on the same runner:

```bash
python -m scripts.ci_mutation --bases "$BASES" --budget 1080 --shard 0 --shards 1 --stats .mutation-stats
```

It is the command a `mutation` shard runs, with the shard fixed at 0 of 1 and
the statistics read from the part the job just collected, so the job downloads
no `mutation-stats-*` artifact. **Upload complete inline mutation evidence**
then uploads `mutation-report-0`, as `mutation (0)` would: only `report.json`
when the job succeeded, the whole `.mutation-gate/` folder otherwise. Both
steps share the statistics job's 26 minute timeout, and the 1080 second budget
is the same as a shard's.

### Gate Required and graded bases

Until the mutation jobs left it ([Beside the release](#beside-the-release)),
Gate Required set `INLINE` to `true` when `shards` and `stats_parts` were both
`[0]`, and `scripts/ci_reuse.py` and `scripts/gate_protected.py` still hold that
form. With `INLINE` true it drops `mutation` from the jobs a pull request
requires and accepts that job as skipped; `mutation-plan` and `mutation-stats`
must still succeed. A failed inline step fails `mutation-stats (0)`, so the
gate fails as it would on a failed shard. The inline form came with
[pull request 5180](https://github.com/the-cloud-clockwork/agentihooks/pull/5180):
`inline_mutation` in `scripts/ci_reuse.py` builds the same form, and
`scripts/gate_protected.py` accepts it as the protected gate.

`graded_green` in `scripts.ci_mutation.scope` decides whether a pushed commit
counts as a [graded base](#graded-lines). For an open pull request it reads the
Tests runs of that commit and counts a run as graded when every shard result
in it succeeded. A shard result is a `mutation (<n>)` job's conclusion or,
for a `mutation-stats` job whose inline step ran, that job's conclusion. A head
graded inline therefore stays a base for later pushes, like one graded by a
shard job.

### Inspect a single shard run

List the mutation jobs of a run and the inline step's result:

```bash
gh api "repos/the-cloud-clockwork/agentihooks/actions/runs/<run-id>/attempts/1/jobs?per_page=100" --paginate \
  --jq '.jobs[] | select(.name|startswith("mutation")) | [.name, .conclusion, .started_at, .completed_at, ([.steps[]? | select(.name == "Mutate the only shard in the statistics job") | .conclusion] | join(","))] | @tsv'
```

An inline run shows `mutation-stats (0)` with `success` in the last column and
a `mutation` job `skipped`. On the delivered pull request's green run:

```text
mutation-plan       success  2026-10-20T09:38:58Z  2026-10-20T09:39:55Z
mutation-stats (0)  success  2026-10-20T09:40:01Z  2026-10-20T09:40:50Z  success
mutation            skipped  2026-10-20T09:40:50Z  2026-10-20T09:40:50Z
```

A forwarded run shows the same skipped `mutation` job with the last column
`skipped`. Read the plan outputs from the plan job log, which prints
`Mutation shards: <n>` and `Stats parts: <n>`. The report is read as on any
other run:

```bash
gh run download <run id> -n mutation-report-0 -D mutation-report
jq '{failed, not_mutated}' mutation-report/report.json
```

### Single shard limits and troubleshooting

- The inline step only applies to a plan of one shard and one part. A plan
  that needs two shards pays for the second runner as before.
- The statistics and mutation work share one runner and one timeout, so the
  statistics job of a one shard plan runs longer than before by its mutation
  time.
- The step reuses the statistics job's checkout, dependencies and browser, so a
  setup failure there fails both statistics and mutation in one job.

| Symptom | Check |
|---|---|
| `mutation (0)` ran for a plan that printed one shard | The plan printed more than one `Stats parts`, or the run used a workflow revision older than pull request 5186. |
| `mutation` skipped and no `mutation-report-0` | Read `mutation-plan`: a forwarded run uploads the report there, not in the statistics job. |
| `mutation-stats (0)` failed after its stats part uploaded | The inline step failed; download `mutation-report-0`, which then holds the whole `.mutation-gate/` folder, and read [Clean baseline failures](#clean-baseline-failures) when no mutant was graded. |
| Gate Required failed with `mutation` skipped, before the mutation jobs left it | The plan had more than one shard or part, or `mutation-stats` did not succeed; the gate accepts a skipped `mutation` only when both outputs are `[0]`. |
| A later push regrades lines of an inline graded head | That head's statistics job did not succeed, or its run was not a pull request Tests run for that commit. |

### Single shard delivery evidence

[Pull request 5186](https://github.com/the-cloud-clockwork/agentihooks/pull/5186)
merged on 20 October 2026 at 10:41 UTC and closed
[issue 5179](https://github.com/the-cloud-clockwork/agentihooks/issues/5179).
Its [red run 39392961654](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39392961654)
on the tests only head failed only the new
`test_a_one_part_one_shard_plan_mutates_inside_the_statistics_job` and
`test_pull_request_grading_counts_the_shard_mutated_inside_the_statistics_job`.
Its [green run 39402043868](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39402043868)
passed, and graded its own one shard plan inline (the run shown above).

The measure is wall time from the `mutation-plan` job start to the end of the
job that graded the shard: `mutation` before the change, `mutation-stats (0)`
after. Both samples are the five newest successful first attempts of pull
request Tests runs whose plan had one part and one shard.

| Sample | Runs created | Plan start to grade | Median | Mean |
|---|---|---|---|---|
| Before, recorded by the source task | 20 October 00:00 to 08:10 UTC | 191, 220, 207, 178, 186 s | 191 s | 196.4 s |
| After, sampled for this page | 20 October 10:42 to 21 October 08:00 UTC | 125, 163, 171, 104, 129 s | 129 s | 138.4 s |

Before runs: 39387418173, 39386682588, 39386638469, 39386392354 and
39381833895, whose separate shard jobs ran 45 to 62 s. After runs:
39555030857, 39554885886, 39543789929, 39530006213 and 39492325418, whose
statistics jobs with the inline shard ran 37 to 68 s. The after sample also
needed its `mutation` job skipped and the inline step successful. Other
mutation changes merged between the two windows, so the 62 s drop in the median
is not attributable to this change alone.

## Planning input reuse

Mutation sizing reuses expensive inputs while building a plan and checking
statistics cache entries. This happens automatically in the pull request
**Size mutation shards from stored timings** step.

| Input | Work retained and reused | Boundary |
|---|---|---|
| Recorded dev coverage | The planner reads a record before estimating changed files and passes the manifest into selection. Job lookup requests 100 jobs per page, reducing pagination on large dev runs | One planner invocation; a read failure can trigger the [coverage retry](#unreadable-coverage-record). More than 100 jobs still require another page |
| Test import index | `mentions` caches Unicode-normalized tokens and relative import detection. `imported_names` caches parsed imports by test text and package. `select_tests` parses a file only when it names a reached module's last component or contains a relative import; its import walk visits statements | In-process reuse by content and package, including repeated selection for changed sources. Each selection still reads test text; unrelated files avoid AST parsing |
| Test duration map | `stats_part_count` computes `file_seconds` once, then passes the same map to every candidate part count and worker bucket. `partition` splits the files using that map without rereading durations | One statistics part sizing calculation. A new plan reads its current duration input |
| Statistics dependency fingerprints | `StatsInputs.for_test` retains a test file's dependency trace when multiple selectors name that file, and the import closure of each distinct measured dependency list; `StatsInputs.discovery` retains the digest of each distinct input set. Test ids with equal measured lists cost one closure walk when their records are saved and one when they are checked for reuse. `StatsInputs.every_module` walks the closure of every module once and merges it into each unmeasured test file that reaches a module loaded under a computed name, so the lab scheduler keys 3,333 test files in 75 seconds where each file walked 7,313 files again. `test_inputs` materializes each module's AST walk once while recording its dependencies | One `StatsInputs` instance, separately for measured and unmeasured dependencies. Recorded coverage and dynamically loaded inputs still participate in validation |
| Statistics cache input digests | `collect_cached_stats` passes one path to digest map to every `StoredStats.load` call of a cache lookup, so each input file the cached records list is read and hashed once, and every other record that lists the file reuses that digest | One cache lookup. The next lookup hashes its inputs again, so a changed or deleted input still misses; a `load` call without a map hashes every input it checks |

These in-memory values reduce repeated planning work. The persisted statistics
cache still validates its inputs before reusing collected results, as described
in [Measured shards and split mutants](#measured-shards-and-split-mutants).

### Planning reuse configuration and usage

There is no enable switch, new cache directory or cache lifetime setting for
this reuse. The workflows supply the repository, base and stored durations.
The existing command, shown here with its default sizing values, runs in CI:

```bash
python -m scripts.ci_mutation.plan \
  --base "$BASE" \
  --head HEAD \
  --repository "$GITHUB_REPOSITORY" \
  --target 120 \
  --stats-target 60 \
  --limit 10
```

`--target` and `--stats-target` are target seconds for mutation shards and
statistics parts; `--limit` caps their counts. They control sizing, not whether
inputs are reused. The planner reads `.test_durations` as JSON when present;
`file_seconds` starts each selected entry at 0.01 seconds and adds matching
recorded test durations. Without the file, that starting estimate remains.
Omitting `--repository` uses import selection without the recorded dev lookup.
The repository lookup needs the workflow's `GH_TOKEN` for `gh api`.

Dispatch the [focused mutation proof](#pull-request-mutation-gate) on a pushed branch
to exercise planning in CI. For a completed run, inspect the log and job step
times without executing tests locally:

```bash
gh run view RUN_ID --log

gh api repos/OWNER/REPO/actions/runs/RUN_ID/jobs --paginate \
  --jq '.jobs[] | {name, steps: [.steps[] | select(.name == "Size mutation shards from stored timings") | {name, started_at, completed_at}]}'
```

Compare equal head, base, recorded manifest and duration inputs when measuring
planning changes. Inspect the [selection artifact](#inspect-the-selection)
to confirm that the same tests remain selected.

### Planning reuse limits and troubleshooting

- A syntax error in an unrelated test module may no longer be found during
  import selection because that file is never parsed. Its own test run still
  fails on the syntax error; a green plan does not validate every test file.
- Missing coverage and unreadable coverage follow the existing
  [record lookup outcomes](#retry-and-fallback). Reuse does not remove the
  retry or the conservative selection after two failed reads.
- A slow first plan can still spend time downloading and parsing the dev
  manifest, reading test files and tracing dependencies before cache lookup.
  Check those phases and the selected test set before attributing the delay
  to mutation execution. Reuse does not guarantee a fixed total step time.

### Planning reuse delivery evidence

[Pull request 5462](https://github.com/the-cloud-clockwork/agentihooks/pull/5462)
closed [issue 5352](https://github.com/the-cloud-clockwork/agentihooks/issues/5352).
Its paired diagnostic used the original 57-mutant change with the same head,
base, recorded manifest and live dev record, alternating before, after, after,
before. The pull request records these observed seconds:

| Phase | Before 1 | Before 2 | After 1 | After 2 |
|---|---:|---:|---:|---:|
| Record lookup | 11.22 | 10.95 | 8.68 | 8.79 |
| Rest of sizing: selection, mutants and durations | 9.43 | 9.34 | 2.51 | 2.26 |
| Statistics fingerprint startup, in the stats job | 18.40 | 17.98 | 14.29 | 13.31 |

Selection matched the uploaded artifact in all four diagnostics. The separate
CI sizing steps were 35 and 29 seconds for the original 57-mutant runs
[39425710887](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39425710887)
and [39426673491](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39426673491),
and 25 and 27 seconds for the delivered branch's larger 145- and 153-mutant runs
[39553508079](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39553508079)
and [39554889987](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39554889987).
Those CI runs used different inputs and are not a paired speed comparison.
The delivery report identified download and parsing of the 13 MB dev record
as most of the remaining sizing step time at that point.

[Red Proofs 39553034360](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39553034360)
observed nine job requests, 120 duration reads, unrelated module parsing and a
duplicate file trace across the four failing seam tests.
[Green Proofs 39553523380](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39553523380)
passed all four, plus the plan, scope, stats cache, selection and test plan
files. These are delivery measurements, not a current runner speed guarantee.

## Plan job dependencies

The `mutation-plan` job of the mutation run installs only the third party
packages that the shard planner and the empty change grade import: mutmut,
pytest, pyyaml and tomlkit, at the exact pins `.github/test-requirements.lock`
holds. Before
[pull request 5439](https://github.com/the-cloud-clockwork/agentihooks/pull/5439)
the job installed the whole project with `.[dev,all]`, 95 packages, only to
size shards. It now resolves and installs 20 packages in about one second. The
plan outputs, the shard and part counts, the graded bases and the planned test
selection are unchanged. The `mutation-stats`, `mutation` and unit test jobs
still install `.[dev,all]`.

### What the step runs

```yaml
      - name: Install dependencies
        run: bash "$RUNNER_TEMP/workflow/.github/scripts/pypi-retry.sh" "Install dependencies" -- uv pip install --system --constraint "$RUNNER_TEMP/workflow/.github/test-requirements.lock" "mutmut==3.6.0" "pytest==9.1.1" "pyyaml==6.0.3" "tomlkit==0.15.2"
```

| Package | Pin in `.github/test-requirements.lock` | Declared in `pyproject.toml` | Planner module that imports it at module level |
|---|---|---|---|
| `mutmut` | `==3.6.0` | `dev` extra | `scripts.ci_mutation.selection` |
| `pytest` | `==9.1.1` | `dev` extra | `scripts.ci_mutation.killers`, `scripts.ci_mutation.selection` |
| `pyyaml` | `==6.0.3` | project dependencies | `scripts.dep_manifest` (imported as `yaml`) |
| `tomlkit` | `==0.15.2` | project dependencies | `scripts.ci_mutation.runner` |

- The packages go into the runner's system Python 3.12. The project itself is
  not installed: **Size mutation shards from stored timings** runs
  `python -m scripts.ci_mutation.plan` and **Grade the empty change set** runs
  `python -m scripts.ci_mutation` from the checkout root.
- `pypi-retry.sh` comes from the workflow revision through **Take the helper
  scripts from the workflow revision**. It retries the install only when the
  output names a package index or network outage, or when an attempt is still
  running at its time limit, `PYPI_RETRY_ATTEMPT_SECONDS` (default 60 s). Such
  an attempt gets TERM, then KILL 5 s later, and each one doubles the limit for
  the next attempt up to four times the first, so a slow download that keeps
  progressing still finishes. It waits 5 s between attempts, doubling to at
  most 30 s, and stops retrying once `PYPI_RETRY_SECONDS` (default 150) of that
  waiting has passed. Time spent inside attempts does not count toward it, so
  the job time limit bounds the whole step. Any other failure fails the step at
  once.

### Adding a planner dependency

`test_mutation_plan_installs_only_what_the_planner_imports_at_the_project_pins`
in `tests/test_ci_workflow.py` keeps the step, the planner and
`.github/test-requirements.lock` in agreement. `PLANNER_PACKAGES` in the same
file maps each installed distribution to its import name:

```python
PLANNER_PACKAGES = {"mutmut": "mutmut", "pytest": "pytest", "pyyaml": "yaml", "tomlkit": "tomlkit"}
```

The test makes two checks:

1. The step's `run` line equals the retry wrapper followed by
   `uv pip install --system --constraint` with the workflow revision's test
   requirements lock and the exact lock pin of every `PLANNER_PACKAGES`
   distribution, quoted and sorted by distribution name.
2. The third party top level modules imported by `scripts.ci_mutation.plan`,
   `scripts.ci_mutation.__main__` and every `scripts` or `tests` module they
   reach equal the `PLANNER_PACKAGES` import names. Module level imports count,
   including those inside `if`, `try`, `with` and class blocks. Inside a
   function only `scripts` and `tests` imports are followed, because a third
   party import there loads only when that function runs.

When a planner module gains a module level import of another third party
package, change three places in one landing:

1. Declare the package in the project dependencies or the `dev` extra of
   `pyproject.toml`, if it is not there yet, and regenerate
   `.github/test-requirements.lock` so it pins the package.
2. Add it to `PLANNER_PACKAGES`, distribution name to import name.
3. Add its exact lock pin to the step, in sorted order. For a hypothetical
   `packaging==24.2` lock pin the step becomes:

```yaml
        run: bash "$RUNNER_TEMP/workflow/.github/scripts/pypi-retry.sh" "Install dependencies" -- uv pip install --system --constraint "$RUNNER_TEMP/workflow/.github/test-requirements.lock" "mutmut==3.6.0" "packaging==24.2" "pytest==9.1.1" "pyyaml==6.0.3" "tomlkit==0.15.2"
```

A changed pin in `.github/test-requirements.lock`, such as a new mutmut
version, also needs the same change in the step, or the test fails.

### Inspect the plan job

List the plan job's steps with their times:

```bash
gh api "repos/the-cloud-clockwork/agentihooks/actions/runs/RUN_ID/attempts/1/jobs?per_page=100" --paginate \
  --jq '.jobs[] | select(.name == "mutation-plan") | .steps[] | [.name, .conclusion, .started_at, .completed_at] | @tsv'
```

The job log shows the install and the plan it fed:

```bash
JOB_ID=$(gh api "repos/the-cloud-clockwork/agentihooks/actions/runs/RUN_ID/attempts/1/jobs?per_page=100" --paginate \
  --jq '.jobs[] | select(.name == "mutation-plan") | .id')
gh api --allow-escape-sequences "repos/the-cloud-clockwork/agentihooks/actions/jobs/$JOB_ID/logs" \
  | grep -E "Resolved|Installed|Mutation shards|Stats parts"
```

On run 39550510897, the first sampled run after the change:

```text
Resolved 20 packages in 273ms
Installed 20 packages in 23ms
Mutation shards: 1
Stats parts: 1
```

### Plan job dependency troubleshooting

| Symptom | Cause and fix |
|---|---|
| **Size mutation shards from stored timings** or **Grade the empty change set** fails with `ModuleNotFoundError` | A planner path imports a package the step does not install. A module level import also fails the contract test; an import inside a function does not. Add the package as described in [Adding a planner dependency](#adding-a-planner-dependency). |
| The contract test fails on the `run` line | The step and `.github/test-requirements.lock` disagree on a pin, the order, the constraint or the retry wrapper. Copy the exact pin from `.github/test-requirements.lock` into the step. |
| The contract test fails on the import set | A planner module gained or dropped a third party import. Add or remove the package in `PLANNER_PACKAGES` and in the step. |
| The test raises `KeyError` with a package name | A `PLANNER_PACKAGES` distribution has no exact pin in `.github/test-requirements.lock`. Declare it in the project dependencies or the `dev` extra, then regenerate the lock with `bash .github/scripts/lock-test-deps.sh`. |
| The step fails with `Python package index unavailable` | The package index did not answer within the retry window. This is not a code verdict; rerun the job. |

### Plan job dependency delivery evidence

Pull request 5439 merged on 21 October 2026 at 05:02 UTC and closed
[issue 5437](https://github.com/the-cloud-clockwork/agentihooks/issues/5437).
Its [red run 39543828313](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39543828313)
on the tests only head failed only the new contract test, which found the full
`.[dev,all]` install. Its
[green run 39544257187](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39544257187)
installed 20 packages in about one second in a 54 s plan job and passed Gate
Required. The retry wrapper came later, with
[pull request 5665](https://github.com/the-cloud-clockwork/agentihooks/pull/5665);
[pull request 6020](https://github.com/the-cloud-clockwork/agentihooks/pull/6020)
then took the helper from the workflow revision.

Both samples are ten successful first attempts of pull request Tests runs
whose plan job ran **Install dependencies**, with one statistics part and the
`mutation` job skipped. Plan to grade is the time from the plan job's start to
the end of `mutation-stats (0)`.

| Measure | Before, median and mean | After, median and mean |
|---|---|---|
| Plan job wall | 60.5 s, 61.1 s | 49.5 s, 51.6 s |
| **Install dependencies** step | 8.5 s, 8.3 s | 1.0 s, 0.9 s |
| Plan to grade | 82.5 s, 88.2 s | 77.5 s, 93.6 s |

Before runs, recorded by the source task, were created on 21 October from
00:00 to 03:13 UTC: 39518577449, 39521917584, 39521996438, 39524995859,
39529046356, 39529540156, 39529843243, 39530006213, 39536567127 and
39537333298. After runs, sampled for this page, were created on 21 October
from 05:36 to 11:02 UTC: 39550510897, 39551689495, 39554637694, 39554885886,
39555030857, 39571379733, 39574555819, 39578496930, 39580532724 and
39588941249.

The install fell by about 7.5 s per run. The plan job wall fell by 11 s at the
median, more than the install saving, so runner variation also moved it. Most
of the job is not the install: on run 39550510897 the 44 s job spent 9 s in
job setup, 12 s in checkout, 1 s installing and 14 s in **Size mutation shards
from stored timings**. Plan to grade is dominated by the statistics job, which ran 50 to
163 s from plan start in the after sample, and shows no change attributable
to this pull request.

To repeat the measurement on another window, list the runs and compute the
three numbers per run:

```bash
R=repos/the-cloud-clockwork/agentihooks
gh api "$R/actions/workflows/test.yml/runs?event=pull_request&status=success&created=2026-10-21T05:02:17Z..2026-10-21T16:00:00Z&per_page=100" --paginate \
  --jq '.workflow_runs[] | select(.run_attempt == 1) | .id' |
while read -r id; do
  gh api "$R/actions/runs/$id/attempts/1/jobs?per_page=100" --paginate --jq '.jobs[] | select(.name | startswith("mutation"))' |
    jq -rs --arg id "$id" 'def t: fromdateiso8601;
      (map(select(.name == "mutation-plan"))[0]) as $p
      | (map(select(.name == "mutation-stats (0)"))[0]) as $s
      | (map(select(.name == "mutation"))[0]) as $m
      | ([$p.steps[]? | select(.name == "Install dependencies")][0]) as $i
      | select($p and $s and $m and $m.conclusion == "skipped" and $i.conclusion == "success")
      | "\($id) plan=\(($p.completed_at|t) - ($p.started_at|t)) install=\(($i.completed_at|t) - ($i.started_at|t)) grade=\(($s.completed_at|t) - ($p.started_at|t))"'
done
```

The `mutation` job is skipped only when the plan had one shard and one part,
so the filter keeps one shard runs and drops plans with more statistics
parts. The same expressions reproduce the source task's before figures, for
example 69, 9 and 99 s on run 39537333298.

## Suite speed contracts

`tests/test_suite_speed.py` holds the suite speed contracts. They run with the
rest of the unit suite in CI:

| Test | Contract |
|---|---|
| `test_suite_never_runs_the_real_deps_preflight` | Under the suite, the dependency preflight finds no manifest even when the linked bundle holds `deps.json` |
| `test_modules_on_the_store_double_run_on_every_worker` | No test module that names `store_double` carries an `xdist_group` mark in its module `pytestmark` |

A broken contract fails the unit suite with the test name above. Fix the
module that raises on import, or remove the module's `xdist_group` mark, then
push again.

## Measured shards and split mutants

The mutation run collects shared function-to-test coverage and test durations in its `mutation-stats` parts, then its `mutation-refine` job builds the measured plan. Expensive mutants are placed first on the least loaded shard; a release gate that keeps its results [keeps each file together](#files-on-few-shards) instead. A survivor must run all its covering tests, which can leave one shard running long after shards whose mutants were killed early.

The planner splits a heavy function's covering tests into a shared fast head and balanced tail slices. Every mutant of that function runs as several units: each unit runs the head plus one slice on a distinct shard. The head repeats so tests that kill mutants quickly remain available on every unit; the slices together retain every remaining covering test. Other mutants keep one shard assignment.

These are implementation defaults, with no environment variable or workflow dispatch input to tune them:

| Setting | Default | Meaning |
|---|---|---|
| `HEAD_SECONDS` | 20 traced seconds | Select the fastest covering tests up to this budget, always including at least one test when available |
| `SLICE_SECONDS` | 120 traced seconds | Divide the remaining duration by this value, rounding up to choose the slice count |
| Split limit | 10 slices | Cap a mutant's units; fewer than two slices leaves it unsplit |
| Shard target and limit | 240 seconds, 10 shards wanted; up to 12 shards when the budget needs them ([Shards past the batch runner pool](#shards-past-the-batch-runner-pool)) | Size the plan using estimated work and the [batch runner's planned workers](#shard-planning-from-the-batch-runner-cpu-quota), ensuring enough shards to place a mutant's units separately |

For example, ten covering tests of one second each form a ten-second head. Thirty more tests of twenty seconds each make a 600-second tail, split into five 120-second slices. Each unit runs the ten head tests and six tail tests on its own shard. All forty distinct tests remain covered, although the head runs five times. Unit cost is estimated as `5.6 + 1.25 * (head_seconds + slice_seconds)`, or 168.1 worker seconds here. A split mutant's total estimated cost includes every repeated head.

Repeated measurements use the maximum observed duration; a missing duration uses at least 5.6 seconds or the largest observed test duration, whichever is greater. A test stays whole, so a single slow test or the ten-slice cap can exceed the slice target. Traced duration and estimated worker seconds are planning inputs, not a wall-time deadline or a guarantee that jobs finish together.

### Pricing from recorded killing tests

mutmut stops a mutant at its first failing test, and a shard runs the test that last killed a mutant of the same function first. The planner prices an unsplit mutant the same way: from that one test, not from every test traced to its function.

| What the plan knows about the mutant's function | Estimated cost |
|---|---|
| A recorded killing test that is among the function's traced tests | `5.6 + 1.25 * killer_seconds` |
| No recorded killing test, or one the function no longer traces | `5.6 + 1.25 * traced_seconds`, the sum of every traced test |
| No traced tests | `5.6 + 1.25 * max(60, largest function sum)` |
| The function is split into units | The unit costs above, unchanged |

For example, a function traced by tests of 2, 8 and 30 seconds costs 55.6 worker seconds per mutant without a killer. Once the 2 second test has killed one of its mutants, each mutant costs 8.1. Durations follow the same rules as split planning: the maximum observed duration, at least 5.6 seconds or the largest observed duration when a test has none. Shard sizing, the shard target and limit, and the 1080 second shard budget are unchanged; a lower estimate places more mutants on fewer shards.

The `mutation-stats` parts also keep each test file's statistics in one merged `mutation-test-stats-v2-<os>-` cache per run, which every part restores, so an unchanged test file is not traced again even when it moves to another part. A single part saves the cache itself; with more parts each uploads only the entries it wrote, and the first `mutation-shard` job restores the previous merged cache, lays the parts over it and saves it. An entry is reused when the gate code, configuration, runner options, the sha256 of `.github/test-requirements.lock` and the `.github/test-excludes.txt` list every test install reads, the test file and everything it imports or names as a file are unchanged (except `.test_durations`, which CI rewrites from dev on every run and which only orders and splits tests), together with the changed lines of each source among them. When every test of an entry recorded its own dependencies and complete read evidence in the `tests.dep_inputs` audit, the entry keys on the repository files its tests opened or checked with `stat`, `lstat` or `access` in place of the non-Python files the test file and its imports name, so an edit to a named non-Python file that no test read reuses it. A test without that evidence, or one that escaped the audit through anything other than an `importlib` import, keeps every named file for its entry, plus every repository file the audit saw it read. A file that reaches a dynamic import whose target is not a literal is also checked against every repository module its statistics bucket loaded and what those import or name; a collection that recorded no modules falls back to every Python module in the repository. Each part prints `Mutation stats cache: reused N test files; collect M` in its **Collect one stats part for every mutation shard** step. When a lookup misses, a second line, `Mutation stats cache: misses {...}; changed inputs [...]`, counts each miss reason and names the five inputs that changed most often. The [dev stats seed](#dev-stats-seed) adds the merged pull requests' entries to the dev cache that a new pull request's first run restores.

The pull request Tests run carries killing tests between its runs. A kill is recorded per function as the failing test's node id, in a file named by a digest of the function name. The run keeps them per ref in an actions cache:

| Job | Killing test step |
|---|---|
| `mutation-stats`, when it plans as a single job, `mutation-refine`, `mutation-probe` and `mutation-replan` | Restore the newest `mutation-killers-v1-<os>-<ref>-` cache before building the plan |
| `mutation-shard` | Restore the same cache; `seed_measured_shard` copies it into the shard work folder, so the shard runs the priced test first. A step marks the restored files as old, and after mutating the shard uploads only the files newer than that mark, its own, as `mutation-killers-<shard>` |
| `mutation` | Restore the cache, add every shard's kills on top, and save the union under a key naming this run and attempt |

A pull request's first run has no cache and prices every mutant from its traced tests; its second run is the first to use kills. The kill artifacts are kept for one day. Each shard also orders tests by the kills it records during that run.

Inspect a run's kill handling in its job logs:

| Log line | Where | Meaning |
|---|---|---|
| `Cache restored from key: mutation-killers-v1-...` | Restore steps | Earlier kills reached this job |
| `Cache not found for input keys: ...` | Restore steps | First run on the ref, or the cache expired |
| `Measured mutation worker seconds: N` | `mutation-refine` | The plan's total estimate, with kill pricing applied |
| `Functions with a recorded killing test: N` | `mutation-shard`, **Collect the tests that killed mutants** | Kills this shard uploads |

```bash
gh run view RUN_ID --log | grep -E 'mutation-killers-v1|Measured mutation worker seconds|Functions with a recorded killing test'
```

When the estimate still runs far over the **Mutate dispatched Python files** step time, check whether the restore found a cache, then whether the heavy mutants belong to split functions: split units keep their traced cost even when a killing test is known. A cached killer that no longer kills falls back to normal ordering in the shard, and is replaced by the next test that kills.

[Pull request 4753](https://github.com/the-cloud-clockwork/agentihooks/pull/4753) delivered kill pricing and the cache. In [proof run 39237282629](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39237282629) the first attempt found no cache and planned 418.3 worker seconds for 40 mutants against 52 worker seconds of mutation; the rerun restored three killing tests and planned 226.1 against 56. [Seeding proof run 39239742322](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39239742322) showed `refine`, all eight shards and the merge job restoring the cache and the merge job saving the union. Before the merge, 625 mutation shards between 18 October 09:50 UTC and 19 October 09:50 UTC had a median planned over actual ratio of 9.77, and 6.72 for shards without split units. The remaining floor is the fixed 5.6 seconds per mutant against about 1.4 seconds observed in the proof run.

### Test durations adjusted for statistics contention

When a statistics job runs more buckets than its runner's CPU quota, as it did before [statistics and shard worker sizing](#mutation-statistics-and-shard-worker-sizing) or on a runner with no finite quota, buckets wait on each other and every recorded test duration carries that wait. Before pricing, the planner divides each recorded duration by the contention ratio of the statistics it read:

| Input | How the planner reads it |
|---|---|
| Recorded wall per test | The largest duration recorded for that test across the statistics results, so a test repeated by overlapping cached entries counts once |
| CPU per result | `cpu` in each statistics result: the bucket's process CPU seconds, or for a cache entry an equal share of the fresh collection that wrote it |
| Results used for the ratio | Only results with a nonzero `cpu` and at least one recorded duration; empty buckets and results without `cpu` are left out |
| Contention ratio | `max(1, sum of recorded walls / sum of CPU)`, computed separately for each statistics group the plan loads; `1` when no result qualifies |

The adjusted duration, `recorded / ratio`, replaces the recorded one everywhere the measured plan uses durations: unsplit mutant cost, killing test cost, the fallback for a test with no duration (at least 5.6 seconds or the largest adjusted duration), the no traced tests fallback, and split head and slice sizing. No test leaves a mutant's covering set, and shard execution, grading and the 1080 second shard budget are unchanged; only the estimates fall, so the plan can place mutants on fewer shards and split fewer functions.

For example, one bucket records tests of 6 and 12 seconds with 6 CPU seconds, and a second bucket records an 18 second test with 6 CPU seconds. The ratio is 36 / 12 = 3. A function traced by the 6 and 18 second tests was priced at `5.6 + 1.25 * 24 = 35.6` worker seconds per mutant; with adjusted durations of 2 and 6 seconds it costs `5.6 + 1.25 * 8 = 15.6`. A ratio below one, where CPU exceeded wall, is floored at one, so durations are never inflated.

There is no setting for the ratio, and no log line prints it. Compare `Measured mutation worker seconds` and `Measured mutation shards` in the `refine` log against an earlier run on the same head, or recompute the ratio from the downloaded statistics results: sum each test's largest duration across the results that carry `cpu`, then divide by the summed `cpu`.

| Symptom | Check |
|---|---|
| The estimate did not fall after this change | Statistics results without a nonzero `cpu` or without durations are left out of the ratio; with no qualifying result the ratio is one |
| The estimate is below the observed **Mutate dispatched Python files** step time | The ratio removes waiting recorded during statistics, while mutation shards add their own instrumentation and setup; compare planned over actual on the same run before treating it as a regression |
| One group's mutants are priced differently from another's | Each statistics group the plan loads has its own ratio |

[Pull request 4786](https://github.com/the-cloud-clockwork/agentihooks/pull/4786) delivered the adjustment. Replaying the planner on the same statistics artifacts, the account scan head of [run 39207424222](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39207424222) fell from 48.2 to 16.2 estimated minutes per mutant and from 100 to 60 units on ten shards; five other recent pull request runs fell between two and four times, and two of them needed fewer shards (10 to 6, and 5 to 3). Predicted over actual shard wall stayed between 1.6 and 4.9 across all six runs, so the estimate still exceeds observed work. On the account scan head every one of the 1881 traced tests executes the changed one statement function, so line level narrowing could not have cut its test set.

### Early stage and shards sized after it

A plan with split mutants runs two stages. In the early stage (`mutation-probe`), each split mutant runs only its head tests once. The shards then skip the head and run only what the early stage left. A mutant no selected test covers (`no tests`) goes whole to one shard, which grades it like a survivor: a failure on a changed line unless it is cleared; a timeout or any other ungraded result still fails the early stage. Each stage is sized for its own work, so neither stage is sized for the worst case of the other.

| Stage | Job count | Work priced |
|---|---|---|
| `probe` | `probe_shards` in `plan.json`: the split mutants' head cost, `5.6 + 1.25 * head_seconds` each, divided by the planned workers times 120 seconds, rounded up. It is at least 1 and at most 6 (the batch runner pool) or the number of split mutants | One head run per split mutant |
| `replan` | One job on the light pool, after every `probe` job succeeds | Merges the early results into the plan, replans the shards and uploads `mutation-plan-probed` |
| `mutation-shard` | `shards` in the probed plan, sized for the lowest planned stage wall. A stage costs one job setup of 180 seconds plus its slowest shard's work per worker for each wave of 6 batch runners. The planner takes the fewest shards whose stage plans within six minutes (360 seconds, or the shard budget less the longest early job when that is smaller); when no count does, it takes the count with the lowest planned stage wall whose slowest shard fits the remaining budget, so a large remainder runs one wave of longer shards before two waves of short ones. A shard is graded against the remaining budget | Whole mutants at their measured cost. Each surviving split mutant's units at their slice cost without the head (`unit cost - 1.25 * head_seconds`), or at the cost the same mutant and slice took on the branch's last run. A split mutant the early stage killed is assigned to one shard at zero cost and graded as killed without running |

On the e2 proof, [run 41605474823](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/41605474823) sized both stages at 49 jobs from 130220 estimated worker seconds. Its early stage killed 451 of 493 split mutants. The 356 surviving units then took 16849 observed worker seconds; their head plus slice estimate was 69876.

The `replan` log prints `Early mutation kills: K of N split mutants` and `Probed mutation worker seconds: S; probed shards: C`. When the remaining budget cannot hold the slowest shard, `replan` fails with **Mutation plan over budget** and the shards do not start. A plan without split mutants skips `probe` and `replan`, and the shards use the `refine` plan as before. The pull request Tests workflow runs the same two stages as `mutation-probe` and `mutation-replan`, after `mutation-refine` and before `mutation-shard`. `mutation-replan` uploads `mutation-plan-probed`, the shards download it over the measured plan, and the `mutation` job counts shards from it first. A refine plan without split mutants, or a head whose planner predates `probe_shards`, skips both stages. The longest chain of Tests stage budgets to Gate Required runs through the mutation stages and already took the whole fifteen minutes, so the two new stages take their budget from the shard stage: `mutation-probe` 120 seconds, `mutation-replan` 30 seconds and `mutation-shard` 210 seconds, which together keep the former 360. The shards no longer rerun each split mutant's head, so they need less of it.

### Hanging mutants

A mutant that hangs counts as a `timeout`, which is an incomplete result and fails the gate. Three limits end it, whichever comes first:

| Limit | Value | Ends |
|---|---|---|
| Processor time of the running test, with the child processes it waited for | 15 times its recorded seconds, at least 30 (`SPIN_SECONDS`) | A loop that never ends, in the test or in children that end. A single child that loops forever is left to the next limit. A test that waits uses no processor time, so a slow test keeps its result |
| Wall time of the whole function | 15 times (the recorded seconds of all its tests plus one) | A test that waits forever |
| Wall time of the retry | 15 times (the recorded seconds of the tests it still runs plus one), at least 130 (`RETRY_SECONDS`) and never above the limit of the whole function | A second hang. The floor lets a test that waits two minutes for something finish |

A timed out mutant whose function has a recorded killer runs once more without that test. It does not when the test that hung is another one, since the retry would meet it again. The limits live in `scripts/ci_mutation/timeouts.py`.

On the 237 mutants of one module with 18 looping ones, the mutants took 988 seconds with the limits of the function alone ([before](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51932705413)) and 494 with the limit of the running test ([after](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51933721577)). Both runs graded every mutant alike.

### Combined grading

A shard grades its unsplit mutants normally and records split results under `units` for the final `mutation` merge job. A successful unit or shard alone does not establish a successful gate.

| Unit outcomes for one mutant | Combined outcome |
|---|---|
| Any unit killed it | Killed, counted once |
| Every unit survived | Survived, evaluated against changed lines and the checked out clearances |
| No kill and an abnormal outcome, such as a timeout | Preserve an abnormal outcome for normal failure evaluation |
| A shard report is missing or a shard did not finish successfully | Fail the workflow |

Splitting changes execution units, not the selected mutant set or the clearance fingerprint. An uncleared combined survivor on graded lines still fails. Per-shard `expected` and `graded` count assigned units, so their sum can exceed the number of distinct mutants; use the merged file counts when comparing distinct mutant totals. Retained mutation replay uses the same split selection and combined grading, and checks completeness against the planned unit count.

### Download a run's evidence

Download evidence from the mutation run being investigated into a task work folder. Replace `RUN_ID` and `EVIDENCE_DIR` with that run and folder:

```bash
gh run download RUN_ID \
  --name mutation-measured-plan \
  --dir EVIDENCE_DIR/plan

gh run download RUN_ID \
  --name mutation-report \
  --dir EVIDENCE_DIR/merged

gh run download RUN_ID \
  --pattern 'mutation-report-*' \
  --dir EVIDENCE_DIR/shards

jq '{shards, shard_worker_seconds, assignments, splits}' \
  EVIDENCE_DIR/plan/plan.json

jq '{failed, shards, files}' \
  EVIDENCE_DIR/merged/report.json
```

In `assignments`, an integer is an unsplit mutant's shard; an array maps each slice position to its shard. `splits` records the function's head, slices and unit costs. Shard reports record `wall_seconds`, `expected`, `graded`, `complete`, `budget_exhausted` and estimated worker seconds. Plan and report artifacts are retained for seven days. A run with no changed Python may have no measured plan or shard artifacts; inspect the merged evidence and run steps first.

When investigating uneven work, compare the **Mutate dispatched Python files** step durations within one run, excluding setup and runner waits. Inspect the heavy function's slices and shard completeness before comparing distinct mutant counts. Missing reports, incomplete grading and budget exhaustion are failures to investigate; shard balancing retains every selected mutant and covering test.

### Delivery evidence and timing limits

[Pull request 4025](https://github.com/the-cloud-clockwork/agentihooks/pull/4025) delivered splitting and combined grading, with [successful mutation run 39028535693](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39028535693). Its planning replay of run 38999090987 divided the slow survivor's function into nine units of about 173 estimated worker seconds and estimated shard loads between 3000 and 3108 worker seconds. Those numbers describe the plan, not observed shard completion times.

The source acceptance target is a slowest mutation shard within sixty seconds of the next slowest, preserving the graded mutant set. The recorded comparison covered twenty mutation runs before and twenty-one after: the maximum gap between the slowest and next slowest shard fell from 369 to 18 seconds. Three earlier runs exceeded sixty seconds; none of the later runs did. All later runs reported complete grading with expected and graded unit counts equal; two earlier runs were incomplete. These are observations across different branch workloads, rather than a replay of identical mutant sets.

For example, [earlier run 38999090987](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38999090987) recorded shard walls of 399 and 30 seconds for its slowest two shards. [Later run 39052293854](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39052293854) recorded 212 and 194 seconds, an eighteen-second gap, with all 1656 planned units graded. The target compares the slowest two shards, not the spread across all shards or their absolute completion time. See [Tests workflow timing](../ci-timing.md) for the surrounding CI timing context.

## Dev stats seed

A pull request run saves its `mutation-test-stats-v2-<os>-` cache on the pull request's own ref, where no other pull request can restore it. The `mutation-stats-seed` job of a mutation run on dev carries those records onto dev, so the first run of a new pull request restores them from dev through the same restore key and does not trace those test files again.

| Step | What it does |
|---|---|
| **Restore the dev test stats** | Restores the newest `mutation-test-stats-v2-<os>-` dev cache into `.mutation-stats-cache` |
| **Mint the token that reads the merged pull requests' test stats** | Mints an App token with actions read and pull requests read |
| **Add the merged pull requests' test stats** | Runs `python -m scripts.ci_stats_seed .mutation-stats-cache --head "$GITHUB_SHA" --before "$BEFORE"`, where `BEFORE` is the push's previous head |
| **Save the dev test stats** | Saves the folder as `mutation-test-stats-v2-<os>-<run id>-<attempt>-seed`. The statistics the gate measures itself are saved without the suffix, and a cache key can be saved only once |

The runner options in an entry's key name every changed file (`--mutated-path`), so two dev gates that change different files share no entry. In run [51816968533](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51816968533) every part restored the 910 records of the gate before and reused none.

### What the seed adds

`scripts.ci_stats_seed` works in this order:

1. **Merged pull requests.** It starts from the commit in `seeded.sha` in the cache folder, the head the last saved seed reached, or from `--before` when that file is missing. When that commit is not an ancestor of the head, it starts from the head's parent. It reads at most 50 commit subjects up to the head and keeps the number of each subject that ends in `(#N)`.
2. **Harvest, newest pull request first.** For each number it reads the pull request's head commit. A 404 prints `Mutation stats seed: #N is not a readable pull request` and moves on. It lists up to ten `pull_request` Tests runs at that head and, for each run, up to ten pages of a hundred artifacts, stopping at the first page with fewer than a hundred. Each page is a separate gh call that is asked again under [Retry](#retry) when it fails with anything other than a timeout or an HTTP 404 answer. It keeps the unexpired artifacts named `mutation-test-stats-cache-*`, which the `mutation-plan` and `mutation-stats` jobs upload with seven day retention. It downloads them lowest id first and copies their `.json`, `.index` and `.shared` files and `context.sha` into the folder. The first run that has any stats artifact ends that pull request. An `.index` pointer that a newer pull request already supplied is not replaced by an older one.
3. **Prune and record.** It drops `.index` pointers that are broken or name a record made under another `context.sha`, the records no kept pointer names, and the shared input files no kept record names. It writes the head to `seeded.sha` and prints one summary line.

### Call the seed

```bash
python -m scripts.ci_stats_seed FOLDER --head HEAD_SHA --before BEFORE_SHA
```

| Argument | Meaning |
|---|---|
| `FOLDER` | The stats cache folder, required. It is created with its parents when missing and reused when present |
| `--head` | The pushed head commit, required. Subjects are read up to it, and it is written to `seeded.sha` at the end |
| `--before` | The push's previous head, required. It is the start only when `seeded.sha` is missing |

A missing `--head` or `--before` stops the seed with an argparse usage error and exit status 2, before any git or gh call. The seed runs `git` in the current directory, so it needs a clone that holds both commits; the job checks out the full history of the graded commit.

The seed takes no credential argument. Each call runs `gh api repos/{owner}/{repo}/<path>`, where gh fills the owner and repository from the current directory's repository, or from `GH_REPO` when it is set, and authenticates with `GH_TOKEN`. The workflow step sets `GH_TOKEN` to the App token with actions read and pull requests read, `--head` to `$GITHUB_SHA` and `--before` to the push event's `before` commit.

### Budget and timeouts

| Constant | Value | Meaning |
|---|---|---|
| `BUDGET` | 300 seconds | One deadline for the whole harvest, set when the seed starts |
| `TIMEOUT` | 120 seconds | Each `gh api` call times out at the smaller of this and the time left before the deadline |
| `RETRY_DELAYS` | 5, 10 and 20 seconds | Waits between calls of one failed gh request |
| `DEPTH` | 50 | Commit subjects read per push |

The job's own `timeout-minutes` is 10. These are module constants in `scripts.ci_stats_seed`; no workflow input, flag or environment variable changes them.

A `gh api` call that times out, or that would start after the deadline, raises a timeout. The seed then stops that pull request, never retries it, keeps any files it already copied from it and names it in the summary: `skipped [N] on a GitHub timeout or past the budget, never retried`.

### Retry

`retried` makes every gh call of the harvest: the pull request read, the Tests run listing, each artifact listing page and each download, `gh api repos/{owner}/{repo}/actions/artifacts/<id>/zip`. When gh exits non-zero, it prints the call and gh's error, waits and makes the same call again, at most four calls:

| Call | Wait before it |
|---|---|
| 1 | none |
| 2 | 5 seconds |
| 3 | 10 seconds |
| 4 | 20 seconds |

Each wait is cut short at the deadline, `min(wait, max(0, deadline - now))`. The first call that succeeds is used and the harvest goes on as usual. Each call that is made again first prints a line like this one:

```text
Mutation stats seed: actions/runs/44582121638/artifacts?per_page=100&page=1 failed, asking again in 5 s: gh: Bad Gateway (HTTP 502)
```

When the deadline passes during the waits, the failed call prints its line with `asking again in 0 s` and the next call raises a timeout at once, so the pull request is skipped as above and the job does not fail.

These are made once:

- A call that times out. The pull request is skipped.
- A call answered HTTP 404. A pull request read skips that number, a download fails as below and a listing fails the step.

When the fourth call of a listing fails too, the seed raises gh's `CalledProcessError` from that call, and the lines printed before it name each gh error.

### When every download fails

When the fourth download fails too, or any download is answered HTTP 404, the seed raises an error naming the artifact, its id and gh's last standard error with trailing whitespace removed:

```text
RuntimeError: Mutation stats seed: every download of mutation-test-stats-cache-1 (6) failed: gh: Bad Gateway (HTTP 502)
```

This is the message the regression test asserts; in a run, the name, id and gh message are the real ones. The traceback above it shows the chained `CalledProcessError` with the gh command.

A failed seed leaves this behind:

- The **Add the merged pull requests' test stats** step and the `mutation-stats-seed` job fail. Nothing is pruned, `seeded.sha` is not written and no summary line is printed.
- **Save the dev test stats** does not run, so no new dev cache is saved. The newest dev cache still holds the `seeded.sha` of the last successful seed, so the next dev push reads the missed merges again, within its 50 commit subjects.
- Promotion is unaffected. `mutation-stats-seed` runs in Proofs, so a red, running or cancelled seed never holds or fails a promotion ([What a promotion does](promotion.md#what-a-promotion-does), step 5).

### Read a seed run

Find the job and read its seed lines, replacing `RUN_ID` with a mutation run on dev and `JOB_ID` with the id the first command prints:

```bash
gh api "repos/the-cloud-clockwork/agentihooks/actions/runs/RUN_ID/jobs?per_page=100&filter=latest" \
  --jq '.jobs[] | select(.name == "mutation-stats-seed") | [.id, .conclusion] | @tsv'

gh run view --repo the-cloud-clockwork/agentihooks --job JOB_ID --log \
  | grep -E 'Mutation stats seed|RuntimeError|TimeoutExpired|Cache (restored|saved)'
```

A green seed on dev push run 44408247988 printed:

```text
Cache restored from key: mutation-test-stats-v2-Linux-44407028824-1
Mutation stats seed: 0 files from pull requests [12175], none skipped; kept 851 records; 2760652 bytes before the prune, 2760652 after
Cache saved with key: mutation-test-stats-v2-Linux-44408247988-1
```

To check an artifact a failed seed names, read it by its id:

```bash
gh api repos/the-cloud-clockwork/agentihooks/actions/artifacts/ARTIFACT_ID \
  --jq '[.name, .expired, .created_at, .size_in_bytes] | @tsv'
```

### Seed troubleshooting

| Symptom | Meaning and action |
|---|---|
| `RuntimeError: Mutation stats seed: every download of <name> (<id>) failed: <message>` | Four downloads of that artifact failed, or one was answered HTTP 404. Read gh's message and check the artifact with the command above. The release is not held, and the next dev push reads the same merges again; rerun the failed job only when the dev cache must carry them sooner. |
| A `CalledProcessError` traceback from `pulls/N`, `actions/workflows/test.yml/runs` or `actions/runs/<id>/artifacts` | Four calls of that listing failed, or a run or artifact listing was answered HTTP 404. The `failed, asking again` lines above it name gh's errors. Let the next dev push read the merges again. |
| `Mutation stats seed: <path> failed, asking again in <seconds> s: <message>` | That gh call failed and is made again after the wait; nothing is wrong unless its fourth call fails too. |
| `skipped [N, ...] on a GitHub timeout or past the budget, never retried` | A gh call reached its 120 second timeout or the 300 second budget ran out. Those pull requests' records are not on dev, so the first pull request run that needs them traces those test files again. |
| `0 files from pull requests [...]` | The merged pull requests had no unexpired stats artifact on their head's Tests runs, or every file was already taken from a newer pull request. |
| `#N is not a readable pull request` | The subject number is not a pull request the token can read; the seed skips it. |
| The seed step runs longer than usual with no error | Calls were made again and one succeeded; each failed request adds at most 35 seconds of waits, and each wait printed a `failed, asking again` line. |

### Seed retry delivery evidence

[Pull request 11778](https://github.com/the-cloud-clockwork/agentihooks/pull/11778) merged on 17 November 2026 at 21:29 UTC. In the [dev push run 44122201272](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44122201272) that led to it, one gh exit 1 on `mutation-test-stats-cache-6` (artifact 14336562103), the fourth of nine downloads, failed the step with an uncaught `CalledProcessError` whose gh message was never printed. The artifact existed and downloaded afterwards with a digest equal to the artifact's, so the error was transient. That run's promotion also failed, before [pull request 11810](https://github.com/the-cloud-clockwork/agentihooks/pull/11810) put the seed on the promotion exempt list.

The [red run 44149719513](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44149719513) on the tests only head failed both new tests with the old `CalledProcessError`. The [green run 44154020322](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44154020322) passed them, and mutation on the changed lines killed 39 of 39 mutants. The feature map entry `ci-stats-seed-download-retry` lists the tests in `tests/test_ci_stats_seed.py`:

| Test | What it proves |
|---|---|
| `test_harvest_downloads_a_failed_artifact_again_after_a_wait` | One failed download is followed by a second, after a wait of 5 seconds, 2 seconds when only 2 remain before the deadline, or none past it; the records are copied |
| `test_harvest_fails_naming_the_artifact_once_every_download_failed` | Four failed downloads after waits of 5, 10 and 20 seconds raise the error above, chained from the last gh failure, and pointers from an artifact already copied stay taken |
| `test_harvest_downloads_a_timed_out_or_missing_artifact_once` | A download that times out, or is answered HTTP 404, happens once with no wait; the 404 raises the error above |

[Pull request 12494](https://github.com/the-cloud-clockwork/agentihooks/pull/12494) gave the listing calls the same retry. In the [dev push run 44592721366](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44592721366) that led to it, one gh exit 1 on the artifact listing of Tests run 44582121638 failed the step with the same unprinted `CalledProcessError`. That listing answered HTTP 200 with its 48 artifacts afterwards. The [red run 44603794716](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44603794716) on the tests only head failed 7 cases: the three listings of each of the first two tests below, and the HTTP 404 download above. The feature map entry `ci-stats-seed-listing-retry` lists these tests in `tests/test_ci_stats_seed.py`:

| Test | What it proves |
|---|---|
| `test_harvest_asks_again_for_a_listing_call_that_failed` | A pull request read, run listing or artifact listing page that fails once is made again after 5 seconds with the same deadline; the failure is printed and the records are copied |
| `test_harvest_raises_the_last_failure_once_every_call_of_a_listing_failed` | Four failed calls of one listing, after waits of 5, 10 and 20 seconds, raise the fourth gh failure |
| `test_harvest_asks_once_for_a_listing_that_timed_out_or_was_not_found` | A listing call that times out, and a run or artifact listing answered HTTP 404, happen once with no wait |
| `test_harvest_skips_a_number_that_is_not_a_pull_request` | A pull request read answered HTTP 404 happens once with no wait and skips that number |

## Graded lines

A branch is graded only on its own lines, so a dev refresh or a stacked branch does not pay for work that was already graded:

- **Real bases.** The plan job resolves them once:
  - the merge base with the given base;
  - the merge base with `origin/dev`;
  - every pushed commit inside the head whose pull request Tests run graded every shard, inline or in a shard job (see [Gate Required and graded bases](#gate-required-and-graded-bases)).
- **Which lines count.** A line is graded only when it differs from every real base. Because the given base always counts, the scope never grows past `base...head`.
- **Proof of grading.** The plan reads the Tests run proof through the Actions API on the App token. Dispatched runs never count, since they choose their own base.
- **Weakened tests.** The narrowing never hides weakened tests. If the head changed `tests/` against a newer base beyond adding tests, every line that base excluded is graded again. Adding tests means new `test_` functions, or new `Test` classes holding only test methods, with only `pytest.mark` decorators, or imports in a new test file, and no reused or repeated name. An import added to an existing test file counts as a change, since it can shadow a fixture or builtin those tests use. Anything else counts as a change: an edit, a deletion, a rename, a skip marker, a fixture, a helper, a conftest or a data file.
- **One list for every job.** The plan writes the resolved list as `bases`. The stats parts, shards and the proofs mutation take it with `--bases`, so every job grades the same mutants.

- **Forwarding in the pull request plan.** When the pull request plan finds no changed Python file and grades that empty set itself, the plan job uploads the report as `mutation-report-0`. The `mutation-stats` and `mutation` jobs then run none of their own steps and still succeed. Measured on PR 3965: an empty change set spent 8 s in stats and 9 s in mutation in run 39019862061, against 25 s and 28 s in run 39018870323, with the same report. [Empty pull request runs](#empty-pull-request-runs) covers the conditions, what a forwarded run looks like and how to inspect one.

Measured on dispatched proofs:

| Case | Old scope | New scope | Shard time |
|---|---|---|---|
| Branch refreshed with dev, base pinned to an older dev commit | 17 files | 203 own mutants | 39 s |
| Branch stacked on a graded branch | earlier branch's 303 mutants plus own | 13 own mutants | 23 s |

On the pull request that delivered this, the whole mutation chain finished 184 s into the Tests run: the plan, including the App token mint, took 21 s, and the stats and two shards finished by 184 s. Gate Required finished at 431 s, well inside the fifteen minute budget. Sonar and the coverage ratchet set that time, not mutation.

## Empty pull request runs

Mutation runs as three jobs of the Proofs workflow: `mutation-plan`, then the `mutation-stats` matrix, then the `mutation` shard matrix. None of the three is a need of Gate Required. A change with no changed Python file needs no mutant work, so the plan job forwards its own grading of the empty set, `mutation-stats` succeeds after its runner setup steps, and `mutation` is skipped as for a [single shard plan](#single-shard-plans-in-the-statistics-job).

### When the plan forwards

The plan job sets its `forwarded` output to `true` in this case:

| Case | Condition | Report in `mutation-report-0` |
|---|---|---|
| Empty change set | `python -m scripts.ci_mutation.plan` reports `changed=0`: no changed Python file in `hooks` or `scripts` that still exists at the head, against the graded bases. A pull request that only deletes Python files takes this path. | The plan job's own grading of the empty set, run as `python -m scripts.ci_mutation --bases "$BASES" --budget 1080` |

Everything else runs unchanged. A change with one or more changed Python files still collects stats in every planned part and mutates in every planned shard, so the selected tests and the statistics match a run before forwarding existed.

### Planned test selection and older heads

The workflow comes from the ref a mutation run starts on, while its
planner runs from the head being graded. An older head can therefore run under
a newer workflow without producing the new planned test selection. The
`mutation-plan` job checks this contract before uploading anything.

The planner's file is `.mutation-selection.json`; its Actions artifact is
`mutation-selection`. These are separate from the mutation report artifacts.
The compatibility check applies whenever the plan is not reusing an exact head
report.

| Planner output | Contract result | Following jobs |
|---|---|---|
| File absent | Succeeds with `selection=false` and explains the fallback in the job summary | Skips selection upload and downloads; mutation selects matching and importing test modules as before |
| Valid JSON object whose values are lists of strings | Succeeds with `selection=true` | Uploads `mutation-selection`; stats and mutation download it when `forwarded` is not `true` |
| File present but invalid JSON, a non-object, or an object containing a value that is not a list of strings | Fails with `.mutation-selection.json is malformed.` | No successful plan proceeds to stats or mutation |

The missing file path preserves test selection and mutation grading for older
producers. It does not waive the mutation gate. A malformed file must be fixed
in the producer; removing it to hide the failure discards the planned selection.
For empty reports, the [forwarding behavior](#when-the-plan-forwards)
still applies, and forwarded jobs do not download a selection.

#### Format and configuration

This is an automatic workflow contract; it has no operator environment variable
or dispatch switch. The planner produces the file in the job checkout, and the
workflow carries it between jobs. Contributors changing the planner should emit
a JSON object mapping source modules to test module lists, for example:

```json
{
  "scripts/example.py": ["tests/test_example.py"],
  "scripts/another.py": []
}
```

An empty object and empty test lists pass this shape check. The check validates
types; it does not prove that paths exist or that the selected tests cover the
changed behavior. A scalar value such as
`{"scripts/example.py": "tests/test_example.py"}` or a list containing a number
fails. Keep the upload and both downloads gated by the plan's `selection`
output when changing the workflow. Upload remains strict when a selection was
promised: `if-no-files-found: error`.

#### Inspecting compatibility and failures

Open the mutation run's `mutation-plan` job and read **Check the planned selection
contract**. For an absent file, its summary says:

```text
This head's planner predates the planned test selection, so mutation selects matching and importing test modules as before.
```

Inspect a run without starting another one:

```bash
gh run view RUN_ID --log --repo the-cloud-clockwork/agentihooks
gh api 'repos/the-cloud-clockwork/agentihooks/actions/runs/RUN_ID/artifacts' \
  --jq '.artifacts[] | {name, expired}'
```

Replace `RUN_ID` with the mutation run being investigated. When the contract
publishes a selection, download it into your task evidence folder:

```bash
gh run download RUN_ID --repo the-cloud-clockwork/agentihooks \
  --name mutation-selection --dir EVIDENCE_DIR
cat EVIDENCE_DIR/.mutation-selection.json
```

| Symptom | Interpretation and action |
|---|---|
| No selection artifact and the older planner summary is present | Expected compatibility fallback; inspect stats and mutation results for the actual grade |
| Contract step reports malformed selection | Read the producer output and correct its JSON or value types; this case never falls back |
| Selection was promised but upload or download fails | Inspect the transfer step and artifact availability; the fallback covers an absent planner file, not a failed artifact transfer |

The delivered change is [pull request 4560](https://github.com/the-cloud-clockwork/agentihooks/pull/4560).
Its incident was [Tests run 39118631511](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39118631511),
which failed at **Upload planned mutation test selection** because the older
head did not write the file. Regression coverage exercises absence, valid and
malformed selections, transfer conditions and the runner's previous selection
behavior.

### What a forwarded run shows

| Job | Forwarded run | Normal run |
|---|---|---|
| `mutation-plan` | Ends with `Forward the empty mutation report` | Planning; the forward step is skipped |
| `mutation-stats (0)` | Succeeds after its runner setup and post steps; no `mutation-stats-*` artifact | Collects one stats part per matrix entry and uploads `mutation-stats-<part>` |
| `mutation` | Skipped, since both matrices are `[0]`; uploads nothing | Mutates its shard and uploads `mutation-report-<shard>`, or is skipped when a [single shard plan](#single-shard-plans-in-the-statistics-job) mutates inside `mutation-stats (0)` |
| Gate Required | Does not read the mutation jobs | Does not read the mutation jobs |

An empty change set gets the single entry `[0]` for both matrices from the plan, since it has no mutants to split.

For an empty change set the plan log ends with the line printed by the `Grade the empty change set` step:

```text
Mutation bases: <base sha>
Mutation shards: 1
Stats parts: 1
Mutation shard: 1 of 1
```

The empty set's `report.json` is:

```json
{"files": [], "not_mutated": [], "failed": false}
```

Measured on the docs only pull request #4121 after this shipped, run 39047441340: `mutation-plan` 35 s, `mutation-stats (0)` 7 s with 2 of 12 steps run, `mutation (0)` 8 s with 2 of 13 steps run, and a 178 byte `mutation-report-0` holding the report above. Before forwarding, the same kind of run, 39018870323, spent 25 s in stats and 28 s in mutation.

### Inspecting a run

List the mutation jobs and how many steps each ran:

```bash
gh api "repos/{owner}/{repo}/actions/runs/<run id>/jobs?per_page=100" \
  --jq '.jobs[] | select(.name | test("^mutation")) | "\(.name) \(.conclusion) \([.steps[] | select(.conclusion == "success")] | length)/\(.steps | length) steps"'
```

Download the forwarded report:

```bash
gh run download <run id> -n mutation-report-0 -D mutation-report
cat mutation-report/report.json
```

### Troubleshooting

| Symptom | Cause | What to do |
|---|---|---|
| `mutation-plan` fails at `Forward the empty mutation report` with no files found | The forward step requires `.mutation-gate/`, and the empty grading wrote nothing | Read the `Grade the empty change set` step log; `mutation-stats` and `mutation` do not start after a failed plan |
| `mutation-plan` fails at `Grade the empty change set` | The empty grading exited nonzero | Fix the error named in the step log; the forward step still runs, and when it finds no files the grade step log is the evidence |
| `mutation-stats` or `mutation` skipped rather than succeeded | `mutation-plan` did not succeed | Fix the plan failure |

`--head`, `--output` and `--budget` override the comparison head, evidence directory and total seconds. The default budget is eighteen minutes, leaving eight minutes for setup, both browser install attempts and evidence upload in the twenty six minute job. Over budget files and failed runs are named and fail the gate. All outcomes, including survivors on untouched lines, are recorded in `report.json`; CI uploads the complete evidence directory on success or failure.

Mutmut 3 mutates functions and methods. Files without mutable functions are reported explicitly with a zero count. A surviving or uncovered mutant fails when its original source lines intersect added or changed hunk lines. Incomplete, timed out and unexpected mutant outcomes fail regardless of their line. Generated trampolines and function relative diffs are mapped back to the original source, including decorators and methods.

A Standards reader clears an exact survivor with one JSON file under `mutation-clearances/`. Each file holds one key combining the source file, the mutated function name without its mutmut number and the mutant identity from the report. The filename is the SHA256 of that complete key followed by `.json`, so different rulings can be added by concurrent pull requests without editing a shared object. Every entry requires the reader and its reason. The runner also reads the legacy root `mutation-cleared.txt`; identical duplicates are accepted and conflicting rulings fail. The identity hashes only the lines the mutant changes, with how often those original lines already appeared earlier in the function so identical mutants on repeated lines stay apart, so a clearance survives unrelated edits on other lines of its function, such as a new argument that renumbers its mutants, unless the edit adds an earlier copy of the mutant's original lines, and a change to the mutant's own lines invalidates it. Older clearances keyed by mutant name and whole function fingerprint still match the exact mutant they were written for.

```json
{
  "hooks/example.py:hooks.example.x_example:IDENTITY": {
    "reader": "Standards",
    "reason": "The changed argument does not change the observed output."
  }
}
```

Write an independently reviewed ruling with `scripts.ci_mutation.clearances.write_clearance(root, key, ruling)`; `clearance_path(root, key)` returns its deterministic filename. To record a Standards reader ruling for survivors in a downloaded `report.json`, run `python -m scripts.ci_mutation.clearances write <report.json> <mutant names> --reader "<reader>" --reason "<reason>"` from the repository root (or pass `--root`). It accepts the merged report and a per shard report, keys each named survivor with the report module's clearance key, writes one clearance file per survivor, prints each path, and refuses before writing when a name is not a survivor in the report. The local test guard lets this command through; a direct import of the report module in a shell command is still refused. Run `python -m scripts.ci_mutation.clearances` with no arguments from the repository root to migrate legacy rulings without changing their reader or reason. The migration leaves an empty legacy object for compatible older readers. Trace plans and the build scope gate accept both clearance locations as supporting proof.

## Clean baseline failures

Before it mutates anything, mutmut runs the selected tests against the unmutated copy. When that clean baseline fails, no mutant is graded: every file in the group is reported as not mutated and the gate fails. The run names each failing test with its first error line in three places, so the cause is readable without downloading the run log:

| Where | What it shows |
|---|---|
| Step log, the gate's red message | One `not mutated` line per file in the group, its reason listing every failing test |
| `report.json` | `failing_tests`, a list of failing test ids with their first error line, in the order they first appear |
| Job summary | A `Mutation clean baseline failed` heading followed by one bullet per failing test |

This applies to every job that runs `python -m scripts.ci_mutation`: in the mutation run, each `gate-mutation-stats` part, the inline mutation step of a single shard `gate-mutation-stats` job, and each `mutation-shard`. Which tests run and how mutants are graded are unchanged.

### A failing test in a gate that keeps results

In a gate that keeps results and has more than one statistics part, a part with a failing test runs again without it, until it passes, names no new failing test or is out of time. The test run of a part does not stop at a failure (`--maxfail=0`, after the `-x` of mutmut), so one pass names every failing test: with one pass for each of them, the five parts of run [52260812802](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/52260812802), about 95 seconds a pass, all ended at the limit. It records the tests it set aside in `aside-N.json` beside its statistics. The measured plan then assigns no mutant of a file one of those tests is selected for. Each report names that file as not mutated with `a selected test fails on the code as it is` and the test, so the run stays red, and the other files are graded.

### A lost statistics part

A part whose selection step ends with a nonzero status and names no failing test, as a crash or a killed process does, runs that step once more in what is left of its 1080 seconds. This holds for a `gate-mutation-stats` job and for a part that runs as a process inside `mutation-plan`. The step log carries a warning titled `Mutation statistics part run again` with the part, the exit status and the last line of the first run, whose log stays as `run-died.log` beside `run.log`. A part that names a failing test, one that is out of time and a mutation shard are not run again by this. A failed install and a lost runner end the job outside this step.

A `gate-mutation-stats` job can still be lost: a failed install, a timeout, a lost runner or a second death. When more than one part collects the statistics in jobs of their own, each part records in `part-N.json` how all parts divided the tests (`divided`), so the parts that arrived tell which tests a lost one held. The measured plan names the lost parts in `lost_parts` and assigns no mutant of a file one of their tests is selected for, since a file graded without a test shows survivors that test kills. Each report names that file as not mutated with `no statistics from gate-mutation-stats (N)`, so the run stays red, the next run takes the file again, and the other files are graded and kept. The merge log lists them after `Mutation files graded beside those left out`.

A shard takes exactly the gap the plan had: a part missing beyond it is still a producer error. No file is graded when every part is lost, when a lost part reaches every file, or when the parts that arrived are stale or were divided differently. Parts that run as processes inside `mutation-plan`, four or fewer, still end the run together when one of them stays red.

### How failing tests are read

The runner reads the group's `run.log`, the output of the mutmut selection step, after that step exits nonzero. It keeps every line that starts with `FAILED` or `ERROR` and names a `.py` test id, which is pytest's short test summary format:

```text
FAILED tests/test_sample.py::test_gate[ops0-True] - AssertionError: assert 'a' == 'b'
ERROR tests/test_sample.py::test_setup - RuntimeError: no server
FAILED tests/test_sample.py::test_bare
```

- The entry is the test id and, when pytest printed one, the text after ` - `: the first error line.
- A test named more than once keeps its first line; a later teardown `ERROR` for the same test is dropped.
- `RERUN` lines and other output are ignored, and undecodable bytes in the log are replaced rather than failing the read.
- With two test groups in one job, `failing_tests` joins both groups' entries and drops exact repeats; each file's reason lists only its own group's tests.

When the log holds no such line, for example an import error before collection, the reason keeps its plain form and the report carries no `failing_tests` key. A selection step that runs out of budget is reported as `over budget`, and a failed report step as `report failed`; neither reads failing tests.

### What a failed baseline shows

The step log of the failing job prints the reason for each file in the group:

```text
hooks/sample.py: not mutated, mutmut failed with exit 1; failing tests: tests/test_sample.py::test_gate[ops0-True] - AssertionError: assert 'a' == 'b'; tests/test_sample.py::test_setup - RuntimeError: no server; tests/test_sample.py::test_bare; see WORKSPACE/.mutation-gate/0-abc123/run.log
```

The same reason is the file's `reason` under `not_mutated` in `report.json`, beside the `failing_tests` list:

```json
{
  "files": [],
  "not_mutated": [
    {
      "path": "hooks/sample.py",
      "reason": "mutmut failed with exit 1; failing tests: tests/test_sample.py::test_gate[ops0-True] - AssertionError: assert 'a' == 'b'; tests/test_sample.py::test_setup - RuntimeError: no server; tests/test_sample.py::test_bare; see WORKSPACE/.mutation-gate/0-abc123/run.log"
    }
  ],
  "failed": true,
  "failing_tests": [
    "tests/test_sample.py::test_gate[ops0-True] - AssertionError: assert 'a' == 'b'",
    "tests/test_sample.py::test_setup - RuntimeError: no server",
    "tests/test_sample.py::test_bare"
  ]
}
```

When `GITHUB_STEP_SUMMARY` is set, as on every GitHub Actions step, the gate appends this to the job summary on the run page:

```markdown
### Mutation clean baseline failed

- `tests/test_sample.py::test_gate[ops0-True] - AssertionError: assert 'a' == 'b'`
- `tests/test_sample.py::test_setup - RuntimeError: no server`
- `tests/test_sample.py::test_bare`
```

Nothing is appended when `failing_tests` is absent or empty, so a run with no clean baseline failure leaves the summary unchanged. Outside Actions, with the variable unset, only the step log and `report.json` carry the names.

### Reading the names from a run

Open the run page to read the job summary, or download the evidence. On failure each group's `run.log` is in the artifact named below:

| Workflow | Failed job | Artifact |
|---|---|---|
| Proofs | `gate-mutation-stats` part | `mutation-evidence-stats-<part>` |
| Proofs | `mutation-shard` part that failed or was cancelled | `mutation-log-<shard>` for the logs; `mutation-report-<shard>` holds only `report.json`, the file the `gate-mutation` job joins |
| Proofs | Inline step of a single shard `mutation-plan` or `gate-mutation-stats` job | `mutation-report-0`, the complete `.mutation-gate/` folder |

For example, for a failed statistics part:

```bash
gh run download <run id> -n mutation-evidence-stats-0 -D mutation-evidence
jq -r '.failing_tests[]?' mutation-evidence/report.json
jq -r '.not_mutated[] | "\(.path): \(.reason)"' mutation-evidence/report.json
```

The `see` path at the end of the reason is the absolute path on the runner, shown above with `WORKSPACE` for the job checkout; its last two parts, the group folder and `run.log`, locate the log inside the artifact, which is `mutation-log-<shard>` for a `mutation-shard` part. Read it for the full traceback.

### Clean baseline troubleshooting

| Symptom | Cause | What to do |
|---|---|---|
| A file is not mutated with `mutmut failed with exit N; failing tests: ...` | A selected test fails on the unmutated code inside the mutation workspace | Fix that test or the code it exercises; when the test passes in the unit shards, compare the isolated copy with the checkout, such as a fixture file the workspace does not copy, and remember the baseline runs serially |
| The reason ends `mutmut failed with exit N; see .../run.log` with no test named | The log has no `FAILED` or `ERROR` summary line, for example a collection or import error, or a crash before pytest's summary | Read `run.log` from the evidence artifact; a statistics part ran twice, and `run-died.log` holds its first run |
| The job summary has no `Mutation clean baseline failed` heading on a red mutation job | The job failed for another reason: survivors, `over budget`, `report failed`, or a missing statistics part | Read the step log and `report.json` |
| The same failing test is listed for several files | All files in one mutation group share one clean baseline run | Expected; one fix clears every file in the group |

The behavior is pinned by `tests/test_ci_mutation_runner.py`, which feeds a planted pytest summary through `run_gate` and checks the reason, the printed red message and `report.json`, and by `tests/test_ci_mutation_main.py`, which checks the job summary block and that a run without failing tests leaves the summary untouched.

## Results kept between release gates

The release gate on dev grades every line changed since the last promoted revision, which holds more mutants than one gate can run. A gate therefore keeps the raw rows of every file it graded completely, and the next gate mutates only files without a kept result. The code is `scripts/ci_mutation/kept.py`. Only a mutation run on `dev` uses it: the plan step sets `MUTATION_KEPT` for that run alone, so a pull request run, a plant branch and a focused proof plan and grade as if nothing was kept.

### One gate

1. The plan computes the key of every changed file with a function and reads the kept rows whose key matches.
2. It takes the other files in order of their number of selected tests, fewest first, and stops at the first one the shards or the statistics parts have no room for. It counts the mutants of a file when it comes to it, so the files after that one are not counted. A changed function without mutants therefore refuses the gate that takes its file, and until then the file is named as left over. Filling the rest of the room with later files would save one gate in fifteen and make the first one depend on 1,392 test files instead of 50. A file no gate has room for goes last and alone.
3. Every file left over is named in each report as not mutated, `left for the next gate`.
4. Shard 0 repeats the kept rows. Clearances and changed lines are applied to them as to new rows, so a kept survivor keeps the mutation job red until a test or a clearance covers it.
5. The merge writes the kept rows and the newly completed files to the artifact `mutation-kept`, also when the gate is red.

The plan also prints the seconds of each of its phases, one line each, such as `Mutation plan seconds, kept results: 6.1`.

The mutation jobs stay red while a file is left, a survivor is uncleared, a shard is missing or a mutant has no settled result, and a file left over is never reported as passed. Kept rows stay out of the shard measurements. The plan and the merge each print one line:

```text
Mutation files kept from earlier gates: 190; graded by this gate: 41; left for the next gate: 330
```

A file counts as completely graded when every row the measured plan owes for it arrived and each mutant was killed, survived or has no tests. A timeout or an unchecked mutant leaves the file unfinished. Completed mutants are kept even when their file is unfinished; the next run selects only its missing mutants. Every test slice of a split mutant must arrive before its result is kept. Older records containing complete files remain readable.

A mutation shard reserves 60 seconds inside its unchanged 1080-second budget for reporting. Selection stops at most 1020 seconds after the shard began. On a timeout or process failure with persisted metadata, the report reads the results that arrived; unfinished names remain explicitly unchecked. Each report prints `Mutation report seconds` for the report subprocess itself. A killed pod that uploads nothing repeats its share.

The joining job records the expected names and unit counts alongside the completed rows. Files with missing rows remain unfinished, and later batches put them after healthy files, one file alone. A gate plan that still exceeds its budget fills its existing shards and leaves the other mutants for a later run. It never labels these mutants survived or without tests.

### Files on few shards

A file is complete only when all its rows arrived, so a gate that keeps results places the mutants of one file on as few shards as fit. A shard that loses its runner then costs the files it held and no others. The slices of split mutants go first, each on its own shard as before. Then the files go in order of their work, largest first. A file goes whole to the fullest shard with room for it, else its mutants fill the emptiest shard and the rest goes on to the next. A shard has room up to an even share of the work plus the dearest mutant, or plus 5 percent when that is less. When this pushes a shard past its budget, those mutants stay spread as in any other run. A mutant the early stage settled costs nothing more and always goes to a shard of its file.

The shard budget is that of any other run, but the plan after the early stage fills a shard to 90 percent of it at most, and takes more shards when that needs them. The price of one file can be wrong, and no other files on its shard make up for it. Only a plan step that wrote `.mutation-kept.json` turns this on; every other run spreads its mutants as before.

Gate 51718589995 planned 60 files, 53 of them with mutants, on 36 shards and lost two of them, which left 49 files incomplete. With its plan as input, the gate takes 48 shards and a shard holds at most 5 files. Losing two shards leaves 3.7 files incomplete on average and 10 at worst. Gate 51728345820 lost two of its 24 shards and with them 52 of 56 files. Its plan takes 36 shards this way. With the times that gate measured, the slowest shard would take 1,584 worker seconds of the 2,339 it may, in place of 2,101, and the shard stage about 3.5 minutes more.

### The key of a file

Any difference in one of these grades the file again:

| Part | What it holds |
|---|---|
| The file | Its path, its content and its changed lines. `code_of` in `scripts/ci_mutation/kept.py` leaves blank lines, comments and the order of consecutive imports out of the content of this and every other Python file of the key, so a change of those alone does not grade the file again. Still counted: a comment with `pragma`, a line inside a string, an import beside another statement, and the order of imports that bind one name to different things or import `*`. When a changed line of the file is blank or a comment inside an expression, a simple statement or a `match`, the whole text of the file counts as it is |
| Its tests | The selected entries, the content of their test files, of every module under `tests/` they import at any depth, and of their conftests |
| The grading code | `runner`, `selection`, `report` and `identity` in `scripts/ci_mutation` and every module of this repository that loads with them |
| The tools | The mutmut and Python versions, `pyproject.toml`, `uv.lock`, `.github/test-requirements.lock`, `.github/test-excludes.txt` and `.github/test-constraints.txt` |

Known limit: a change in other product code, or in a data file a test reads, does not break the key. A kept result can therefore be older than the code its tests also run. Imports inside a function of the grading code are outside the key too, because through them it reaches the whole repository.

### Where kept results come from

The plan reads the five newest `mutation-kept` artifacts of completed Tests and mutation runs on `dev`, checked by `_recorded` in `scripts/ci_test_plan.py`. A run of a pull request, a fork, another branch or another workflow is never read. The newest record wins when two hold the same key. A record whose run or download cannot be read is lost alone: the warning names its artifact and run, it counts as one of the five, and every other record still counts. Files only that record held are priced at the mean of the kept rows. A record that cannot be parsed keeps nothing, and a store whose list cannot be read keeps nothing at all: the gate then grades from the start and passes no file for it. Each case prints a `Kept mutation results` warning. Artifacts live seven days.

### Size of one gate

Without any kept result, `plan_rest` in `scripts/ci_mutation/plan.py` prices a mutant at `MUTANT_SECONDS` plus 1.25 times its selected test seconds, capped at the 20 seconds the early tests get when the file has direct tests. The shards are full at 90 percent (`GATE_SHARD_FILL`) of 48 shards of a 1,080 second budget, less the shard setup and `EARLY_STAGE_SECONDS`, which the replan takes from every shard. The slowest early job took 202 seconds in run 51409572628 and 351 in run [51849468445](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51849468445). That run kept 240 seconds for it and filled the rest, so the replan refused the whole batch and no file was graded; now 360 are kept. The statistics parts are full at 90 percent (`GATE_STATS_FILL`) of 12 parts whose buckets hold `STATS_BUCKET_SECONDS` each, so all parts run at once and the uneven rest of a split adds no thirteenth. Run [51835602302](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51835602302) had room for 24 parts: its 23 parts ran in two waves for 19 minutes. A file that needs more alone is graded last and alone, on up to 24 parts.

A file an earlier run graded is priced from its kept rows instead, found by its path in the newest record that holds it, whatever its key. A shard notes on each row the seconds the mutant's tests ran (`seconds`, from the cost record of `KillMemory`) and the worker seconds its measured plan charged (`planned`); the units of a split mutant are added up. `kept_price` takes the mean over the rows of `MUTANT_SECONDS` plus 1.25 times `seconds`, and never less than `planned` in that run. A row without either is left out. A file with no such row takes the same mean over every kept row of the records read, whatever its path, and the price above only when no kept row holds a time. The room does not change.

The price above charged about 26 seconds a mutant, while the kept rows of the gates of 26 and 27 December 2026 average 7 to 13. Run [51940120292](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51940120292) priced 36 files, 31 of them without rows of their own, at 68,809 worker seconds; its measured plan charged 14,466 and 272 files waited.

A kept price can still be too low, because the file, its changed lines or its tests are others by now. When the measured plan or the plan after the early stage is over the shard budget, `within_budget` in `scripts/ci_mutation/measured.py` leaves files for the next run until the shards hold the rest: first each file with a mutant no shard holds, else the dearest ones. The run grades the others, names each left file as `left for the next gate` and prints `Mutation files left for the next gate`. Only a plan that keeps files together does this. A remaining oversized file fills the existing shards with the mutants they hold and leaves the others unfinished for the next run.

Run [51870485574](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51870485574) priced its 21 files at 68,101 worker seconds, its measured plan charged 21,582, and 159 files waited. The 59 files of that run and of run [51911498891](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51911498891) fill the room of 69,984 seconds with 25 files at the old price and with all 59 at the kept one (`tests/test_ci_mutation_kept_price.py`). The plan prints how many files it priced this way:

```text
Files of this gate priced from earlier results: 58
```

### Troubleshooting

| Symptom | Meaning and action |
|---|---|
| The kept count falls to zero | Something every key holds changed: the grading code, a dependency file, the root conftest or a helper it imports |
| Two gates grade the same batch | The first one kept nothing. Read its merge job: statistics parts that reach every file, or a plan over budget, end a gate before the merge, and the kept count then does not grow |
| `Mutation files planned but not completely graded` is not zero | A shard died, ran out of time or left a mutant unsettled; the next gate grades only their missing mutants |
| `not graded, no report from mutation shards 4` | The runner of that shard was lost and the file had rows on it, or no shard reported at all; the next run takes the file again |
| Each mutation run starts at the same old base | The last run did not grade all it planned. A plan or statistics part that fails every time holds the range: repair the cause its log names |

## Planner tests that check behaviour

The mutation planner tests check what a plan does, never how the planner spells a command or which arguments it passes to its estimator. A harmless planner change, such as a reworded command, a reordered argument or an added step setting, leaves them green; a change that selects the wrong tests, overruns a budget or publishes a different matrix turns them red.

| Test module | What it checks |
|---|---|
| `tests/test_ci_mutation_plan.py` | Plans built in a real Git repository with real revisions: the selected tests and mutants, the duration budgets that size shards and statistics parts, the published `plan.json` and the planner CLI's printed result. Fakes that remain for `discover_changes` and `own_bases` accept any arguments; none answers only for one exact argument tuple, and the measured CLI test reads its head from a real `git rev-parse` |
| `tests/test_ci_mutation_scope.py` | Finds the `mutation-plan` step by its `id`, `plan`, instead of by the start of its `run` text |

Two pull requests delivered this:

| Pull request | Change |
|---|---|
| [4811](https://github.com/the-cloud-clockwork/agentihooks/pull/4811), closing [4810](https://github.com/the-cloud-clockwork/agentihooks/issues/4810) | Planner tests check selection, budgets, Git revisions and public CLI results; the scope test finds the step by `id` |
| [5455](https://github.com/the-cloud-clockwork/agentihooks/pull/5455), closing [5452](https://github.com/the-cloud-clockwork/agentihooks/issues/5452) | Workflow step environment checks assert only their own keys, so the added `MUTATION_SHARD_CPU_QUOTA` and any later setting pass |

Both pull requests changed tests only; planner code and its outputs are unchanged.

### Writing a planner test

- Build the project in `tmp_path`, commit it with Git and plan against that branch. Assert the selection, the shard count, the costs or the published file.
- For a workflow step, find it by its `name` or `id`, then assert each key it needs: {% raw %}`step["env"]["GH_TOKEN"] == "${{ github.token }}"`{% endraw %}. Never compare the whole `env` mapping with `==`.
- Assert a command by running what it parses to, or compare it with the same step in another job, rather than pinning its literal text.

A pull request that adds a setting to a planning step needs no test edit. A pull request that changes which tests or mutants a plan selects must update the expected selection, because that is a real behaviour change.

### Measured result

The failures this removed were planner tests that went red on command text or estimator arguments while the plan itself was right. Task t490 counted them in the pull request Tests runs of one day before and one day after pull request 4811 reached dev at 17:50:41 UTC on 19 October 2026, with the same scan both times ([issue 5346](https://github.com/the-cloud-clockwork/agentihooks/issues/5346)).

| Window (UTC) | Pull request Tests runs | Red or cancelled, scanned | Command text or estimate failures, heads without 4811 | Same, heads with 4811 |
|---|---|---|---|---|
| Before: 18 October 13:38:33 to 19 October 13:38:33 | 397 | 216 | 3, all on pull request 4553 (runs 39140808827, 39141139538, 39141732266), before that branch merged dev | 0 |
| After: 19 October 17:50:41 to 20 October 17:50:41 | 623 | 371 | 0 | 0 |

The target, zero on heads that include pull request 4811, was met. Five after window runs matched the scan; every one of their heads contained the 4811 merge commit, and none was a command text or estimate failure:

| Runs | Pull request | Classification |
|---|---|---|
| 39376506323, 39381366510 | 5140 | A workflow step test compared a step's whole `env` with `==` and failed once the branch added `MUTATION_SHARD_CPU_QUOTA`. A separate class, fixed by pull request 5455 |
| 39380533356 | 5140 | Tests first red: a new behaviour test ran before its step existed |
| 39392961654 | 5186 | Tests first red: `scope.SHARDS` was not yet implemented |

Run 39326180375 was excluded: its runner lost communication and left no log.

### Repeating the scan

The scan is read only. It lists the `test.yml` runs of `pull_request` events created in the window, reads the jobs of each failed or cancelled run, and fetches the log of every failed job whose name contains `unit` or `stats` or is `plan`. A job counts when a log line holds `FAILED`, `failing tests:`, `TypeError:`, `StopIteration` or `AssertionError` together with `mutation_plan`, `mutation_preflight` or `mutation_scope`.

```bash
REPO=repos/the-cloud-clockwork/agentihooks
START=2026-10-19T17:50:41Z
END=2026-10-20T17:50:41Z
gh api "$REPO/actions/workflows/test.yml/runs" --paginate -X GET \
  -f created="$START..$END" -f event=pull_request -f per_page=100 \
  --jq '.workflow_runs[] | select(.conclusion == "failure" or .conclusion == "cancelled") | .id' \
  > runs.txt
while read -r run; do
  gh api "$REPO/actions/runs/$run/jobs?per_page=100" --paginate \
    --jq '.jobs[] | select(.conclusion == "failure") | select((.name | test("unit|stats")) or .name == "plan") | .id' |
  while read -r job; do
    hits=$(gh api --allow-escape-sequences "$REPO/actions/jobs/$job/logs" |
      grep -E 'FAILED|failing tests:|TypeError:|StopIteration|AssertionError' |
      grep -cE 'mutation_(plan|preflight|scope)' || true)
    [[ "$hits" -gt 0 ]] && echo "$run $job $hits"
  done
done < runs.txt
```

Each printed line is a run, a job and its match count. Then classify each matching run by hand:

1. Read the matched lines. A failure on a command string, an estimator argument or a whole `env` mapping is brittle; a tests first red, a real selection difference or a planner refusal is not.
2. Check whether the run's head contains the 4811 merge commit, `d0e2e9de85b04213070c0aa1caae9cb65089808f`: `gh api "$REPO/compare/d0e2e9de85b04213070c0aa1caae9cb65089808f...HEAD_SHA" --jq .status` prints `ahead` or `identical` when it does, `behind` or `diverged` when it does not. Replace `HEAD_SHA` with the run's `head_sha`.
3. Note runs whose failed job has no log, such as a lost runner, as excluded.

### Troubleshooting

| Symptom | Cause | What to do |
|---|---|---|
| A workflow step test fails with `assert {...} == {...}` on a step `env` after a setting was added | A test still compares the whole mapping | Assert only the keys the test is about, as [Writing a planner test](#writing-a-planner-test) shows |
| A plan test fails after a planner refactor that kept the plan the same | The test pins an internal call or command text | Rewrite it to build a Git project and assert the plan's result |
| A plan test fails because the selected tests changed | The planner's selection changed | Real behaviour change: confirm it is intended, then update the expected selection |
| The scan prints a run on a branch that has not merged dev since 4811 | The branch head predates the change | Count it under heads without 4811; it is not a regression |

# Recon: readers of Tests job, step and check names (item 13, t2941)

Facts read from GitHub: run 50950439802 (Worker hive pod, moved) lists 18 rows per call: `<job> / admission`, one
`<job> / execute...` that ran, 16 skipped. A caller that is itself skipped keeps its plain name. The run record's
`referenced_workflows` names `the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main` with ref
`refs/heads/main`; the job rows do not. The one step a moved job shows is `Run ./source/.github/actions/protected-job`.
A rerun copies every job into the new attempt with the new `run_attempt` (run 50903876473).

## What will be built

One rule, `scripts/ci_jobs.py` and its twin `.github/scripts/executor_jobs.cjs`: fold the 18 rows into one job under the
caller's name, only in a run whose own GitHub record names the executor on main. `caller()` is the name only form for
reports. Listings that stop at 100 rows page.

## Code areas touched

Decides a release or a gate:

| Reader | Matches | Decides | Pages | Needs hidden steps |
|---|---|---|---|---|
| .github/scripts/promote.cjs:11,77,96 | Gate — Required, Promotion ready, Launch hotfix grade, promote / promote, two exempt jobs, every job's result | promotion and release | yes | yes, :98 hotfix route step |
| .github/scripts/vm_release.cjs:50 | Gate — Required in antoncore runs | merge of the VM version raise | yes | no |
| scripts/gate_required_status.py:45 | Gate — Required check run | Gate — Required status on a pull request | by name; new job read pages | no |
| scripts/ci_launch_hotfix.py:83 | Gate — Required on the pull request head | hotfix promotion | by name; new job read pages | no |
| scripts/ci_gate_queue.py:369 | every graded queue job | queue gate | yes, ci_budget/jobs.py | no |
| scripts/ci_gate_shards.py:75 | unit, unit rerun | shard check | yes, same | no |
| scripts/ci_queue_order.py:132 | split, collect, test-count, unit | queue admission | yes, same | no |
| scripts/ci_reuse.py:483-509, ci_reuse_job.yml:67 | every needed job, reuse | skip of a whole graded run | yes, same | no |
| scripts/ci_dev_reuse.py:27-78, ci_requeue_reuse.py:50 | reuse, select, unit, coverage-ratchet | unit result reuse | yes, same | no |
| scripts/ci_test_plan.py:149 | unit | test reuse from dev | yes, same | no |
| scripts/ci_branch_plan.py:84 | unit, unit-selected | test reuse from the pull request | to 500 rows | yes, :72 test steps |
| scripts/swarm/staged_compatibility.py:60 | declared contract jobs | queue admission | yes | no |
| scripts/ci_tests_start.py:21 | run links of check runs | protected grade | was 100, now pages | no |
| scripts/ci_mutation/scope.py:19 | mutation (, mutation-stats | which base counts as graded | yes | yes, inline shard step |
| .github/workflows/test.yml:792 | unit, coverage-baseline | dev durations source | yes | yes |
| .github/workflows/test.yml:1540 | collect | split waits for collection | yes | yes |
| .github/workflows/test.yml:4107-4149 | unit, reuse, coverage-baseline, queue-baseline | coverage baseline source | yes | yes |

Requeues, reruns, cancels:

| Reader | Matches | Decides | Pages | Needs hidden steps |
|---|---|---|---|---|
| scripts/ci_queue_retry.py:126 | unit, unit rerun, dependents | requeue | was 100, now pages | :57 reads step commands from the workflow file |
| scripts/ci_lost_runner.py:194 | unit and dependents | cancel and rerun | yes | same :57 |
| scripts/ci_unit_rerun.py:21 | unit | in run shard rerun | yes, ci_budget/jobs.py | no |
| scripts/swarm/queue_exit.py:60,81 | Queue gate summary, Gate — Required, unit-lost, unit | whether a head may queue again | was 500 rows, now 2000 | no; log text of step timeouts |
| scripts/gates/reruns.py:75 | none, results only | rerun budget | was 100, now pages | no |
| scripts/ci_stale_runs.py:35 | none, states only | clears stale runs | yes | no |

Measures and reports:

| Reader | Matches | Pages | Needs hidden steps |
|---|---|---|---|
| .github/coverage/queue_watch.py:56 | unit prefix; pauses the sonar wait | was 100, now pages | no |
| scripts/swarm/promotion_watch.py:135 | failed jobs; files tasks | yes | yes, :140 :175 :177 :209 :232 |
| scripts/ci_budget/defects.py:51, swarm/metrics_ci.py | Gate — Required, stages | yes | yes, ci_budget/__init__.py:106 |
| scripts/ci_watcher_drops.py:47 | watcher, gate, summary | yes | no |
| scripts/doctor/ci_speed_read.py:185,215, doctor/ci_speed.py | Gate — Required | yes | no |
| scripts/doctor/ci_read.py:209 | failed names | was 100, now pages | no |
| scripts/swarm/run_wait.py:141 | failed names | was 100, now pages | no |
| scripts/swarm/health/merge_stall.py:104, scripts/ci_minutes.py:42 | names | yes | no |
| scripts/swarm/merge_path.py:194 | labels | yes | no; counts each skipped row as a job |
| scripts/feature_checks/semgrep-feature-tests.sh:10 | one step name | yes | yes |
| scripts/ci_lab/shadow.py, shadow_report.py | gate prefixes; lab comparison | yes | no; an admission row counts as an early pass |
| scripts/swarm/ledger_events.py, fleet_red.py, tick/adapters/github.py, hive/create_github.py, handoff/envelope.py, forge/github.py | check rollup | adapter's open listing stops at 100 contexts | no; GraphQL names no called workflow, so Gate — Required is met there by the commit status |

Read and not affected: scripts/hub/github_webhooks.py (check suites, no job name), scripts/ci_lab/webhooks.py,
plant_grade.py, rerequest.py, ci_lab_verdict.py (lab checks only). Bundle: .github/scripts/promote.cjs reads the
bundle's own runs. antoncore: promote-on-validation.yml, build-and-deploy.yml read antoncore runs;
ci-delivery-exporter.yaml and arc-runner-reaper.yaml read ours by check name and runner name, both page, reports and
runner cleanup only.

## What might break

Promotion or Gate Required, if a plain name folded or an unfinished row read as passed. A lookalike: a job named
`x / execute_job` in a run that never called the executor, beside the plain job, without its admission row, or twice,
stays unfolded and matches no reader. Whoever can edit the trusted workflow file can already name a plain job
`Gate — Required`; the fold gives them nothing more.

## Regression tests

Existing suites of each reader, tests/contracts/promotion. Added: tests/test_ci_jobs.py (rule, Python and JavaScript
parity, old, renamed and lookalike form per reader, paging) and cases in promote.cjs and vm_release.cjs.

## Resources needed

One more run read per listing that holds executor rows. A fully moved Tests run lists about 800 to 1100 rows: 8 to 11
reads per poll at 100 a page. No runner, service or image change.

## Protection plan

Focused tests proof, type gate and Semgrep on the exact head, one reader on promotion and the required gate.

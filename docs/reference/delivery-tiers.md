---
title: Delivery tiers
parent: Reference
nav_order: 9
---

# Delivery tiers

AgentiHooks ships a package rule, `delivery-tiers`, that every installed profile loads. It tells agents where each CI check runs and what a red result means at each stage, so a slow check never holds finished work and a red integration branch never stops the swarm.

It derives from one rule of the package CI manifesto, **Fast to dev, gate at main**: finished work goes to the integration branch at once after the local prepush check, the type gate and the tests of what changed run there, the user's own system runs that branch, and the full suite, the lab and CI validation hold the release only.

The control catalog, levels, thresholds and `delivery.yaml` declaration the tiers refer to are in the Delivery Requirements manifesto, `profiles/package/manifestos/DELIVERY-REQUIREMENTS-MANIFESTO.md`, which agentihooks ships to the `cicd` and `master` roles. A bundle adds its own platform setup beside it.

## The tiers

| Tier | Trigger | What runs | What it gates |
|---|---|---|---|
| **Integration** | the local prepush check, then `push` to the integration branch, usually `dev` | the minimum: lint, format and size before the push, the type gate and the tests the change touches after it | nothing; a red is fixed forward at once |
| **Pull request** | `pull_request`, only where the integration branch takes only pull requests | the same minimum | that merge |
| **Queue** | `merge_group`, where a repository has a merge queue | the same minimum on the combined head | that merge |
| **Promotion** | the newest integration head; a running run finishes and a newer head replaces only the pending run | everything else, once, skipping what already passed for the same tree: the full unit suite, the lab, static analysis, coverage and mutation, image builds and smoke tests, cluster and load tests, stage and shard time budget reports, then promotion | the release branch, usually `main`, and the release tag and images built from it |

Each tier has a wall time budget. A check outside the minimum moves to promotion.

In this repository mutation runs in the promotion tier and holds no release: survivors are worked off beside it, by the operator's decision of 24 December 2026 in `delivery.yaml` ([Beside the release](mutation-gate.md#beside-the-release)).

The sections below describe the jobs of this repository's workflows as they run today.

How a green promotion run merges `dev` into `main` and creates the release is in [Promotion and releases](promotion.md).

Removing the queue tier, so that a pull request merges on its pull request verdict and a red `dev` grade reverts its culprit, was evaluated with a no go verdict in [Post merge testing with automatic revert](../research/post-merge-testing.md).

## Pull requests into dev

Work on this repository lands on `dev` by direct push, so no pull request starts the Tests workflow and no new workflow may start on a pull request into `dev`. `python -m scripts.ci_wiring` is red on a workflow whose `pull_request` or `pull_request_target` trigger admits `dev` by its branch filter. One file is a named exception in `DEV_PULL_REQUEST_WORKFLOWS` of `scripts/ci_wiring.py`: `gate-protected.yml`. A workflow for pull requests into another branch, and one that starts only when a pull request leaves the queue, are allowed.

Some pages still describe a pull request run of Tests. They tell how such a run worked; none starts any more.

A pull request from an outside contributor or a fork never runs on our own runners: its jobs run on GitHub's hosted runners only, and in a swarm a master reads it.

The operator's own builds run on his own runners: a push, a schedule, a dispatch, a release, a merge group or a pull request of the repository itself by an actor of `.github/workflows/trusted-actors.json`. Each job makes that choice in its `runs-on`, and `.github/runner-classes.json` names its home set. Two checks hold it:

- `python -m scripts.ci_runner_classes` is red on a job of a home class that names `ubuntu-latest`, and on a `hosted` job without a reason in `.github/hosted-reasons.json`.
- `python -m scripts.ci_runner_trust` is red on a job that can land at home in a workflow that any other event can start, such as `workflow_run`, `issue_comment` or `pull_request_review`, also through a workflow that calls it.

The full gate grades with the checks of the last promoted `dev` revision, and callers run the copy of `protected-execution.yml` on `main`. So a new version of that file takes two releases. The first one carries its digest as `CANDIDATE_DIGEST` and the digest of the installed file as `PREVIOUS_DIGEST` in `scripts/ci_executor/digests.py`. After that release, `python -m scripts.ci_executor.fixture --write .github/workflows` writes the file, and the second release brings it to every caller.

`Gate — Protected` also works without a pull request run of Tests. When the `test.yml` on the base branch has no `pull_request` trigger, `scripts.ci_tests_start` does not wait for that run and `scripts.gate_required_status` follows the protected grade. While the base branch has the trigger, a head without the run stays held, also when the head removes the trigger itself.

## Lab authority and back pressure

The CI lab grades pull request heads from content addressed units and a verdict cache ([CI lab service contract](ci-lab.md)), the same test merge commit GitHub Actions grades once the lab resolves it, falling back to the bare head when GitHub has none yet. A gate moves to the lab only when the base branch's `delivery.yaml` names it under `lab.authoritative`. On a `pull_request` run the `lab-authority` and `lab-verdict` jobs read that list, the Actions job of each named gate is skipped on what `lab-authority` read, and `lab-verdict` waits for the lab's check run for that gate instead. An empty list keeps every pull request gate on Actions. The repository lists `lint`, `type-gate` and `test-count`; `docs`, `writer-lock` and `semgrep` stay on Actions, see [static units](ci-lab.md#static-units). While the lab posts no check for a listed gate on pull request heads, `lab-verdict` reads the missing verdict as a failure once its 1200 second wait ends and `Gate — Required` fails every pull request. `lab.queue.authoritative` names the gates the lab is to grade on merge groups. Each name must be a workflow job, and `scripts.ci_wiring` requires a `lab/<gate>` lab gate in `.github/gate-wiring.json` for it. `AGENTIHOOKS_LAB_OFF=true` empties the list, and `python -m scripts.ci_lab_verdict authority <grader root> merge_group` publishes it. An absent key is an empty list. `delivery.yaml` leaves the key out until the deployed lab scheduler runs a release whose delivery schema accepts it, because the scheduler validates dev's `delivery.yaml` against its own schema when it starts and the merge group base's on each merge group grade. No workflow reads that merge group output yet, so the queue and promotion tiers run on Actions whatever the list holds. The lab grades their heads too: a merge group head gets its [test units](ci-lab.md#test-units), and a promotion or backfill head its test units and [mutation units](ci-lab.md#mutation-units).

A pull request or hotfix grade runs lab units only for the jobs the pull request rules require. For every listed gate it runs no unit of, such as `unit`, `shard-check` or `mutation`, the lab posts a `lab/<gate>` check run completed with conclusion `skipped` on its first pass, so `lab-verdict` publishes `lab_<gate>=skipped` once that check run is on the pull request head instead of `failure` when its 20 minute wait ends. `Gate — Required` accepts `skipped` only for a gate the head does not require: listing `unit` passes a pull request whose `select` scope is `selected` or `none` and keeps one whose scope is `full` red, while a verdict still missing at the deadline stays red. [Skipped checks for authoritative gates](ci-lab.md#skipped-checks-for-authoritative-gates) has the decision table, an example list, limits and troubleshooting.

A long lab wait is back pressure, never a red. Each tick pass reads the lab's capacity document. When its predicted pull request wait exceeds `AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES` (default 20), the Doctor raises its `lab-behind` verdict; no claim is held. A reading older than ten minutes raises nothing. Nobody retries or dispatches to catch up. [Lab wait and capacity](../ci-timing.md#lab-wait-and-capacity) shows how to read the wait.

## Ledger comparison at promotion

The gate run calls `release-equivalence.yml` as `ledger-equivalence`. When a file under `scripts/swarm_ledger`, under
`tests/swarm_ledger` or the workflow itself changed since the released revision, it replays the same recorded requests
and page steps on the released revision and on the graded head and compares the stored answers and the pages. Otherwise
the job passes at once. `promotion-ready` and `promote` need its success, so a difference nobody declared holds the
release. A push to `dev` never starts it and waits for nothing. Each side runs in its own environment: the released
revision is installed from its own lock, so a package the head dropped is there for it and for nobody else. The released
revision's own copy of the check grades, and a copy that cannot run turns the job red.

A released copy can be older than the head's own way to load its modules. It then imports the ledger core, the server
and the ledger maker by their bare names and freezes the clock there, while the head reads them through its package. The
job puts `tests/swarm_ledger/package_names.py` into the environment of the head alone: those three names lead to the
modules of the package, and a package from another tree than the replayed one is refused. Once the released
revision has that file its replay uses the package itself, and the step does nothing.

### Declare a wanted ledger change

Add one JSON file of your own to `scripts/swarm_ledger/expected_changes/`, named after the task, in the same landing as
the change. The run counts every file the released revision lacks or holds with other content, so all wanted changes
since the last release count together and nobody edits another author's file. It prints each reason.

```json
{
  "reviewed_by": ["spec-reader"],
  "added": [{"selector": "#sec-orders", "order": "Operator: show the open orders", "matches": 1}],
  "stored": [{"path": "stored.owner", "order": "Operator: keep who made the ledger", "matches": 11}]
}
```

| List | Names | Counts |
|---|---|---|
| `removed` | a CSS `selector`, or a `request` as `METHOD /path`, that only the released page has | the most the released page shows at once, or the requests it makes |
| `added` | the same, that only the new page has | the same on the new page |
| `stored` | the `path` of a stored answer that differs, list positions written as `[]`, such as `stored.tasks[].owner` or `response.body.owner` | the places that differ over the whole replay |

A red run prints each undeclared path of the stored answers with its count, ready to copy. `reviewed_by`, `order` and an
exact `matches` are required. A path names that one place, never a
difference below it; a key that holds a dot or a bracket is written in quotes. A `selector` hides the element with
everything inside it from the compare, so name the smallest element that changed. When a later change alters what an
unreleased file names, correct that file. A file that has been released has no effect and can be deleted.

## Hierarchy CPU proof at promotion

The Tests workflow calls `Hierarchy CPU proof` as `hierarchy-cpu` on the gate's
dispatched run on `dev`. It compares hierarchy request CPU and response identity and runs paired
ledger load measurements. A hierarchy cost regression therefore receives a
grade before that head can reach `main`. The
[hierarchy grading reference](ledger-load-gate.md#hierarchy-cpu-grading) explains
the CPU ratio, same code margin, response checks and retained pair artifacts;
the [paired load grade](ledger-load-gate.md#grading-after-the-fix) explains the
separate load comparison.

| Event | Hierarchy proof | Effect |
|---|---|---|
| Gate run (`workflow_dispatch` admitted on `dev`) | Called by Tests | `promote` requires `hierarchy-cpu` to succeed |
| Pull request or merge group | Skipped | Never holds entry to the queue or merging into `dev` |
| Manual dispatch of `Hierarchy CPU proof` | Runs on the selected ref | Evidence only; this workflow does not promote |

`hierarchy-cpu` is a direct need of `promote`, with an explicit
`needs.hierarchy-cpu.result == 'success'` check. It is outside the
`Gate — Required` dependency list. A failed, cancelled or skipped hierarchy proof
cannot authorize promotion even if `Gate — Required` is green. `main` retains
its last promoted tree while ordinary pull requests keep merging into `dev`.

## Power cut gate at promotion

The Tests workflow runs the `power-cut` job on the gate's dispatched run on
`dev`, and `promotion-ready` and `promote` require it to succeed. The job runs the
`.github/actions/power-cut` composite action, which runs
`python -m tests.chaos.gate --plays 5`. Each play starts four throwaway
`nats-server` processes with the settings of the live message servers, writes to
both record streams, ends every process at once in the middle of the writes,
takes away what each had not synced and starts them again. A play counts once
both record streams ended without a leader, at most three cuts a play. The stream
keeper then has to bring both back: every copy secured before a stream leads, no
acknowledged record lost, no deleted key back, a new record taken, and the gate
of the swarm opened as its last step, within ten minutes of the servers' start.
The job fails on any play that falls short and names the slowest play in its
`power-cut` artifact, which also holds every play's report and logs. No machine
is switched off: a server is a process and its disk a folder.

The `power-cut-whole` job runs beside it on the same runner class, and
`promotion-ready` and `promote` require it too. Its
`.github/actions/power-cut-whole` action plays the same cut five times with
`--whole`, with the swarm's own hub, hive endpoint, controller and worker behind
the servers. The two jobs share no input key, server, port or folder, and each
keeps its own log and artifact.

`tests/chaos/test_power_cut_gate.py` and `tests/chaos/test_power_cut_whole.py`
hold what the gate asks and how the two jobs are wired. They are locked tests:
`scripts.locked_tests` refuses a change that deletes
one, skips it or lowers what it asserts without the entry described
in [Retire a locked assertion](#retire-a-locked-assertion).

## Retire a locked assertion

`tests/LOCKED_MANIFEST.json` records every assertion of the locked tests by its
hash, and `scripts.locked_tests` refuses a head that changes, drops or renames
one the base records. When an assertion is rightly replaced, the same landing
says so:

1. Change the test and run `python -m scripts.locked_tests --write`. The
   difference of the manifest shows the hash that left and the hash that came.
2. Add a `retired` list to the manifest entry of the test that holds the new
   assertion, with one record for each assertion that left:

```json
"retired": [
 {
  "test": "tests/test_example.py::test_the_old_name",
  "text": "the hash that left",
  "successor": "the hash that came",
  "reason": "why the old assertion no longer holds, with the measurement",
  "task": "the ledger task of the change"
 }
]
```

A record covers one assertion and a successor replaces one assertion. The
successor must be new against the base. A record without one of the five fields,
a record for an assertion that still stands and a second record for the same
assertion are refused. A renamed test needs a record for each of its assertions,
each with its hash under the new name as successor. A record the base already
holds excuses nothing, so an old one never covers a later change. The calls
inside a retired assertion leave with it and those of the successor come in.
Every other call and every case stays locked; when a test is retired whole, they
pass to the test that holds the successor. The reader of the landing checks the
reason.

The gate grades with the promoted copy of the checker and against the last
promoted `dev`. When a second landing replaces the successor before the first is
promoted, name the newest assertion as successor in the first record and add a
second record that retires the assertion in between, with the same successor.

## Tick scale gate at promotion

The Tests workflow runs the `tick-scale` job on the gate's dispatched run on
`dev`, and `promotion-ready` and `promote` require it to succeed. The job runs the
`.github/actions/tick-scale` composite action. The action seeds a real Redis
store at production size: 20 thousand archived executions, a ledger view of 6
thousand tasks, 2,060 of them open and 60 of those each under a focus record,
and 30 live Kubernetes executions holding claimed tasks. It then runs three scheduled passes of the tick
command against it. The ledger view is served from memory, so the gate
measures the tick's cost of using the view, not the ledger server's read. Every step on the spawn chain (the steps `SPAWN_NEEDS`
names) and the `tick view` must end ok within its
`budgets.FLOORS` floor on every pass it runs. A step that is cut off,
abandoned, does not end ok or never runs fails the gate. Unit fixtures hold a
few rows, so they cannot catch a step whose cost grows with stored data.

### Scheduling and runner isolation

Tests puts every gate in the single `promotion-dev` concurrency group, with
`queue: single` and `cancel-in-progress: false`: the second and later attempts
of a run CI started. The first attempt only reserves its commit at the push,
runs no job and has a group of its own, as has a run started by hand. A running
gate always finishes; a newer gate replaces only what waits behind it, and
`Start the gate` starts none for a commit older than one a proven gate already
holds. A rerun by hand uses `queue: max` and replaces nothing. A red run holds
only what waits behind it. The
release run's `release-version` group serializes the release writes, and a
graded head that is not ahead of the last promoted revision is refused, so an
older run cannot overwrite a newer `main`. The release runs in a workflow run of
its own, so the next gate does not wait for it. A running proof is not cancelled
merely because another pull request merges.

When called by Tests, the proof uses `hierarchy-cpu-<caller run id>` as its own
concurrency group, avoiding the caller's lock. A standalone dispatch uses one
of the three `hosted-lane-*` groups with `queue: max`, as described in
[CI timing](../ci-timing.md).

For trusted executions, the four current hierarchy pairs and five load pairs
use `anton-oss`; `grade` uses `anton-oss-light`. Other executions fall back
to `ubuntu-latest` under the workflow's actor and repository trust checks.
Both sides of a pair run on one runner, so the pool does not change what the
pair compares. Redis starts inside each pair job, using the
runner's installed binary when available; see
[Redis acquisition](ledger-load-gate.md#hierarchy-cpu-redis-acquisition).
The pairs share the pool with the unit shards, so a full pool can make them wait.

### Configuration and investigation

The promotion call has no operator setting to enable. Its workflow wiring is:

{% raw %}
```yaml
hierarchy-cpu:
  needs: admission
  if: ${{ github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev' }}
  uses: ./.github/workflows/hierarchy-cpu.yml
```
{% endraw %}

The reusable proof accepts one optional string input, `base`, for both
`workflow_call` and `workflow_dispatch`:

| Input | Hierarchy comparison base | Paired load comparison base |
|---|---|---|
| Explicit `base` revision | That revision | That revision |
| Empty on a standalone dispatch | Merge base of HEAD and `origin/dev` | The same pinned revision |

The gate always dispatches Tests with an explicit `base`, the `Graded dev
revision` named in `main`'s newest commit message, which can differ from the
last head promotion actually graded when an earlier gate run failed.
To compare a branch normally, or to measure identical code on both sides:

```bash
R=the-cloud-clockwork/agentihooks
BRANCH=your-branch
gh workflow run hierarchy-cpu.yml -R "$R" --ref "$BRANCH"
HEAD_SHA=$(gh api "repos/$R/commits/$BRANCH" --jq '.sha')
gh workflow run hierarchy-cpu.yml -R "$R" --ref "$BRANCH" -f base="$HEAD_SHA"
```

Run the workload in CI. A standalone green result supplies investigation
evidence; the gate run's own successful proof remains the promotion requirement.
Changing runner labels, the promotion condition or grading margins requires a
reviewed workflow change. Current margins and same code records are documented
under [hierarchy grading](ledger-load-gate.md#current-behavior).

Inspect the last attempt of the latest completed gate run, including jobs beyond the first page. A run that ended skipped is passed over: its first attempt only holds the place of a gate, which is attempt 2 of the same run.

```bash
R=repos/the-cloud-clockwork/agentihooks
read -r RUN ATTEMPT < <(gh api "$R/actions/workflows/test.yml/runs?event=workflow_dispatch&branch=dev&status=completed&per_page=100" \
  --jq '[.workflow_runs[] | select(.conclusion != "skipped")][0] // error("No finished gate run on dev") | "\(.id) \(.run_attempt)"')
gh api --paginate "$R/actions/runs/$RUN/attempts/$ATTEMPT/jobs?per_page=100" \
  --jq '.jobs[] | select(.name | startswith("hierarchy-cpu /") or . == "release start") | {id,name,conclusion,labels,runner_name,created_at,started_at,completed_at}'
```

Use a returned job id to read its logs with
`gh api --allow-escape-sequences "$R/actions/jobs/$JOB/logs"`, after setting `JOB` to that id.
For measurements, retain the run ids, job timestamps and runner labels for
each named before and after cohort. Separate whole Tests wall time from proof
duration and from runner wait (`started_at` minus `created_at`). Pool waits
alone do not attribute a slowdown to the hierarchy proof.

### Delivery evidence and limits

[Pull request 5223](https://github.com/the-cloud-clockwork/agentihooks/pull/5223)
delivered the promotion dependency, callable proof and batch runner selection.
Its tests only [red run 39408550884](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39408550884)
failed seven new workflow contract cases. The
[green Tests run 39427913795](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39427913795)
and [standalone proof 39427973115](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39427973115)
passed. The merged head's first
[dev push run 39453177041](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39453177041)
passed its hierarchy, five load and grade jobs; the pair jobs reported batch
runner labels and the grader reported the light pool. That delivery used one
hierarchy job; the current four pair matrix came later.

The delivered pull request records an eight run before cohort with median
Tests wall time about 1130 seconds and median maximum pull request and queue
pool wait about 45 seconds. It leaves the five dev push after cohort pending.
These records establish automatic execution and runner selection, not a
completed before and after timing comparison or a ten minute runtime guarantee.

### Troubleshooting

| Symptom | Check and action |
|---|---|
| `Gate — Required` is green but `promote` is skipped | Read `hierarchy-cpu / grade` and all other promotion dependencies. The hierarchy proof must succeed independently of the gate |
| A hierarchy pair or load pair fails before grading | Read the failing job's Redis readiness, dependency installation and probe logs; setup failure is not a measured CPU regression |
| `grade` reports a CPU or response regression | Follow [hierarchy troubleshooting](ledger-load-gate.md#troubleshooting-a-hierarchy-red), retain pair artifacts and push the fix straight to `dev` |
| A gate run has no proof jobs | Check whether it was replaced while pending in the `promotion-dev` group; inspect the newest run there. A pull request, merge group or a Tests dispatch off `dev` skips the proof by design |
| Proof jobs queue while merge queue jobs run | Compare the returned labels and runner times. The pairs and the other proofs share `anton-oss`; investigate its capacity before attributing the wait |

A red promotion receives a fixer task under the [delivery tiers rule](#rules).
It holds release promotion only; repeatedly rerunning a measured regression
until it passes does not repair it.

## Checks each event runs

No pull request starts these jobs. The table below compares selected gates; the complete configured queue roster follows it. The job `if` of `lint`, `lint-actions` and `semgrep` in `.github/workflows/test.yml` excludes `merge_group`, so those three skip there. The gate's dispatched run on `dev` grades the admitted set once `admission` succeeds. `Gate — Required` checks each event's set, including any trusted authoritative lab verdict:

- **Merge group configuration:** collection, shard completeness, coverage and the other queue requirements must pass; a delegated gate needs its trusted lab verdict. `lint`, `lint-actions` and `semgrep` skip on Actions. This describes configured routing, not a currently active dev queue.
- **Dispatched run (the gate, or any other admitted `workflow_dispatch`):** all five must succeed; a skip fails with `Every required gate must succeed.`

| Job | `merge_group` | gate run (`workflow_dispatch`) |
|---|---|---|
| `lint` | skipped | runs |
| `lint-actions` | skipped | runs |
| `semgrep` | skipped | runs |
| `test-count` (3.12) | runs | runs |
| `collect` (3.12) | runs | runs |
| `unit` and `shard-check` (3.12) | runs | runs |
| `sonar`, shown as `sonar hand off` on the gate run | skipped | runs, scans nothing |
| `sonar-after-unit`, shown as `sonar` on the gate run | skipped | runs the real analysis once every unit leg has finished |

### Configured queue roster and original promise

On 29 December 2026, the effective `dev` branch rules returned only `deletion`, `non_fast_forward` and `required_linear_history`, with no merge queue or pull request tier. The retained `merge_group` routing is dormant configuration. The newest run returned by the Actions API for that event was [41086990544, created on 30 October](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/41086990544); it does not prove execution of today's roster. Read the current rules with `gh api repos/the-cloud-clockwork/agentihooks/rules/branches/dev` and the latest event run with `gh api 'repos/the-cloud-clockwork/agentihooks/actions/runs?event=merge_group&per_page=1'`. Do not restore a queue to obtain evidence.

The original model promised only `durations`, `split`, eighteen `unit` shards, `shard-check`, `test-count` and `Gate — Required` on the queue, within fifteen minutes. Its checker required every collected test to run exactly once and skipped the queue time budget step. The table records the difference against [Tests at development revision e44cb6b06c](https://github.com/the-cloud-clockwork/agentihooks/blob/e44cb6b06c346a1c577256d0a89867f7255849b5/.github/workflows/test.yml). The workflow contract `test_each_event_runs_only_its_tier_jobs` checks the configured successful graph; it establishes neither an active queue nor failure recovery execution.

| Configured job or function | Relation to original roster | History and retained protection |
|---|---|---|
| `durations` | Original named job, now absent | [8695777b1d](https://github.com/the-cloud-clockwork/agentihooks/commit/8695777b1d) consolidated lookup into `select`; `split` consumes and adopts the durations. Shared behavior does not establish literal job identity. |
| `split` | Original | Retains duration adoption and shard allocation. |
| `unit` | Original, changed shard count | The current matrix excludes legs thirteen through twenty for `merge_group`, leaving twelve rather than the promised eighteen. That difference remains unresolved. |
| `shard-check` | Original | Retains completeness and report checks and skips the queue time budget. Reused tests have a separate current-execution-count difference retained in the original model audit. |
| `test-count` | Original | Retains collection count grading, with trusted lab grading where authority delegates it. |
| `gate-required`, displayed as `Queue gate summary` | Original aggregator, renamed display | [77f063534c](https://github.com/the-cloud-clockwork/agentihooks/commit/77f063534c) introduced the aggregator; the current queue summary validates required results, expected skips and recovery combinations. |
| `queue-order` | Added | [5410fb0400](https://github.com/the-cloud-clockwork/agentihooks/commit/5410fb0400) added predecessor shard allocation admission. |
| `lab-authority` | Added | [899cb09b23](https://github.com/the-cloud-clockwork/agentihooks/commit/899cb09b23) separated quick protected authority discovery so shards can start before verdicts arrive. |
| `lab-verdict` | Added | [763b57ac2c](https://github.com/the-cloud-clockwork/agentihooks/commit/763b57ac2c) introduced trusted lab verdict grading; missing, untrusted or unsuccessful required verdicts cannot substitute for successful Actions gates. |
| `select` | Added | [94a82ec635](https://github.com/the-cloud-clockwork/agentihooks/commit/94a82ec635) introduced selection while retaining full queue scope. Current selection records tested-tree and duration provenance and authenticates reused evidence. |
| `collect` | Added | [5e6e3bbbff](https://github.com/the-cloud-clockwork/agentihooks/commit/5e6e3bbbff) separated early collection and planning from test-count grading; current reports include canonical collection, reuse, deselection and head counts. |
| `coverage-ratchet` | Added to queue; originally promotion only | [fcb4353ee4](https://github.com/the-cloud-clockwork/agentihooks/commit/fcb4353ee4) added queue grading. It preserves base executed lines and produces measured coverage reports. |
| `unit-lost` | Added, conditional | [41e330bc1c](https://github.com/the-cloud-clockwork/agentihooks/commit/41e330bc1c) added lost-shard classification after failed or cancelled queue units, using jobs from the current attempt. |
| `unit-rerun` | Added, conditional | The same [41e330bc1c](https://github.com/the-cloud-clockwork/agentihooks/commit/41e330bc1c) added recovery legs selected by `unit-lost`; `shard-check` waits for the recovery outcome. |
| `queue-fail-fast`, displayed as `Gate — Required` | Added | [40fa12a591](https://github.com/the-cloud-clockwork/agentihooks/commit/40fa12a591) added early rejection and cancellation. The current verifier includes trusted lab verdicts and shard completeness. |
| `test-summary` | Added reporting | [57fa1b25d1](https://github.com/the-cloud-clockwork/agentihooks/commit/57fa1b25d1) moved reporting outside the required gate. |

These additions protect ordering, authority, selection, collection, coverage and recovery; this inventory authorizes no removal. The exact verified later operator words, dated 22 December 2026, are **“everything should go to dev as soon as possible with minimum checks”**. They direct fast landing on `dev` with minimum checks; they do not specify a replacement queue roster. The [original model audit](https://github.com/the-cloud-clockwork/agentihooks/issues/17700#issuecomment-8195823290) retains the unresolved roster promise. [The documentation correction](https://github.com/the-cloud-clockwork/agentihooks/issues/17787) delivers this inventory only. Reconciliation remains open until the original promise is fulfilled with applicable evidence or replaced by an exact verified quotation. Any workflow change first requires the recorded design disposition and must retain necessary protection; runners, execution and CI write locations remain unchanged.

The size and complexity limits `lint` holds on the gate run are graded again on the merge group's combined tree by the unit test `test_the_checked_out_tree_holds_the_size_limits` in `tests/test_size_limits.py`. It measures the checked out tree with `scripts.size_limits` against that tree's own `tests/SIZE_ALLOWLIST.json` and fails on a unit over a limit without an allowance, a unit grown past its allowance, or an allowlist that differs from the measurement. Two pull requests can each keep a file under the cap and still merge it over: on 20 November pull request 12249 passed `lint` with `tests/ci_lab/test_scheduler.py` at 2943 lines, the merge group combined it with eight later merges into 3077 lines, and every branch cut from `dev` then failed its prepush size step. The test starts `git` and `ruff`, so its dependency record escapes, and the queue planner reruns it whenever a `tests/`, `hooks/`, `scripts/` or `.github/workflows/` path or a global input changed ([Slice 5 as delivered](ci-result-cache.md#slice-5-as-delivered)).

When Sonar refuses the gate run's analysis as older than the last known one, `sonar-after-unit` ends green with a notice and hands over no analysis, so `Promotion ready` and `promote` are skipped and the head stays unpromoted. Any other Sonar failure and a red quality gate end it red, and the same refusal on a pull request or another branch stays red.

Every job runs Python 3.12 only. The analysis stays on the gate run: the promotion tier runs the integration scan. The skip removed about 284 runner seconds from each dev push: `lint` 64 s, `semgrep` 42 s and `test-count` 88 s and 90 s for its two Python legs, as measured over the ten dev pushes before the change and recorded in pull request 3517. Delivered by pull request [3517](https://github.com/the-cloud-clockwork/agentihooks/pull/3517), after [3486](https://github.com/the-cloud-clockwork/agentihooks/pull/3486) taught the protected gate check (`gate-protected.yml`, `scripts.gate_protected`) to accept the `promotion` form of the gate step. The check runs the base branch's own `scripts.gate_protected`, whose `_aggregator_problems` accepts a head's `Gate — Required` steps only when they equal one of twelve renderings of `scripts.ci_reuse.gate_steps`: the keyword sets none, `selected`, `queue_tier`, `queue_tier` with `promotion`, `queue_tier` with `consolidated`, and all three of `queue_tier`, `promotion` and `consolidated`, each with `summary` false and true. `dev` now carries the form rendered with `queue_tier=True, promotion=True, consolidated=True, summary=True`. `tests/contracts/ci_tiers/test_workflow.py` pins the gate's job set.

Check which of these jobs the newest gate run ran:

```bash
R=repos/the-cloud-clockwork/agentihooks
read -r RUN ATTEMPT < <(gh api "$R/actions/workflows/test.yml/runs?event=workflow_dispatch&branch=dev&status=completed&per_page=100" \
  --jq '[.workflow_runs[] | select(.conclusion != "skipped")][0] // error("No finished gate run on dev") | "\(.id) \(.run_attempt)"')
gh api "$R/actions/runs/$RUN/attempts/$ATTEMPT/jobs?per_page=100" --jq '.jobs[]|"\(.name) | \(.conclusion)"' \
  | grep -E '^(lint|semgrep|test-count|sonar|Gate)'
```

Dev push run [39064628062](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39064628062), from before this change, printed `lint`, `semgrep` and `test-count` as `skipped`, and `sonar` and `Gate — Required` as `success`.

| Symptom | Cause | Action |
|---|---|---|
| `Gate — Required` fails with `Every gate required for this event must succeed and other gates must be skipped.` on a pull request while `lint`, `lint-actions`, `semgrep`, `test-count` or `collect` reads `skipped` | A workflow change dropped the job's pull request condition. | Restore the job `if` shown above. |
| `lint`, `lint-actions`, `semgrep`, `test-count` or `collect` is skipped on the gate run | Its `workflow_dispatch` admission condition was dropped from its `if`. | Restore it; `tests/contracts/ci_tiers/test_workflow.py` fails on the change. |
| `gate-protected.yml` fails with `The head's Gate — Required changes its steps; the protected branch grades with its own.` | The head's gate step matches none of the twelve accepted renderings of `scripts.ci_reuse.gate_steps`. | Render the step from `scripts.ci_reuse.gate_steps` instead of editing it by hand; a new form lands first in its own pull request that teaches `scripts.gate_protected` to accept it. |

## Suite speed checks on pull requests

No event starts the Tests workflow for a pull request any more, so its selected tests job is gone and the whole suite runs in the gate. The `select` job in `.github/workflows/test.yml` still runs `scripts.ci_select`, which chooses the tests a change reaches and prints one of three scopes:

| Scope | When | What runs |
|---|---|---|
| `full` | The change touches a harness file or a `conftest.py`, or no test was selected and the change is not documentation only | `split`, `unit` and `shard-check`, the whole suite |
| `selected` | One or more tests were selected | No job of the Tests workflow; the files stand per leg of about 620 stored seconds, at most twenty legs, on the `files_<leg>` lines of the `selection` artifact the `select` job uploads |
| `none` | Every changed file is documentation (`docs/` or a `.md` file) and no test was selected | no unit tests |

A changed file under `docs/`, `evidence/` or `changelog.d/`, or the root `README.md`, always selects `tests/test_docs_sanity.py`, the check that keeps private names out of public pages. The dev round uses the same rule. It never replaces the whole suite or the fixed set of a dev round: a change that would run those still does.

A changed Markdown file, and any added, removed or moved file, selects `tests/test_docs_module_groups.py`, which reports a [contributor page that names a Python file or module](module-groups.md#names-on-every-contributor-page) this repository does not hold.

The merge queue always runs the whole suite. `tests/test_suite_speed.py` holds a whole suite check that reads every test module mentioning `store_double`: `test_modules_on_the_store_double_run_on_every_worker`. Each of those modules imports, and none carries an `xdist_group` mark, so they spread across every pytest worker.

Before pull request 4220 these checks ran only in full suite runs, so a pull request with a `selected` scope could pass its own tier and then be ejected from the queue. On 17 October that happened to two Doctor pull requests. Each ejection cost a merge group run.

### When the selection adds them

`scripts.ci_select` adds `tests/test_suite_speed.py` to a `selected` run when all three hold:

1. At least one other test was selected. A change that selects nothing still runs the full suite or, for documentation only, at most the public docs name check.
2. `tests/test_suite_speed.py` exists in the pull request checkout.
3. Either the change adds, edits, renames or deletes a file under `tests/` named `test_*.py`, or the text of any selected test file contains `store_double`.

The same rule adds `tests/test_no_redis_client.py`, the check that [nothing loads the Redis client](#the-store-double).

The changed file list comes from `git diff --name-only --no-renames`, so a renamed test module counts as a deleted path and an added path. The text match covers a source change in `hooks/` or `scripts/` whose selected tests use the double, even when no test module changed. Nothing else in the selection changes: the checks share a leg with the other selected files and do not change the scope.

| Change | Suite speed checks |
|---|---|
| Adds or edits `tests/swarm/test_plain.py` | selected |
| Deletes `tests/test_gone.py` and edits `tests/test_other.py` | selected |
| Edits `hooks/sample.py`, imported by a test module that uses the store double | selected |
| Edits `hooks/sample.py`, whose selected tests never mention the store double | not selected |
| Edits only a non-Python file such as `scripts/static/ledger.js` | not selected, unless a selected test mentions the store double |
| Changes `pyproject.toml` or a `conftest.py` | full suite, which already runs them |

There is no setting to configure. The `select` step runs the selector from the base branch copy checked out under `$RUNNER_TEMP/grader`, so a pull request that changes `scripts/ci_select.py` is still graded by the rule already on `dev`. The rule applied to pull requests whose runs started after pull request 4220 merged.

### The store double

A test that needs the swarm's store takes `StoreDouble` of `tests/store_double.py`: the production `StoreClient` over records held in memory. Doubles of one `StoreServer` share their keys.

```python
import pytest

pytestmark = pytest.mark.unit


def test_store_round_trip():
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    ...
```

The double may be imported at the top of a test module too: it loads `redis` only once it is used. Keep any other import that loads `redis` inside the test or a fixture. Leave the `xdist_group` mark out of `pytestmark`.

| A test wants | It does |
|---|---|
| Two clients of one store | `server = StoreServer()`, then `StoreDouble(server)` twice |
| Time to pass | patches `time.time`; the life of a key follows it |
| The store gone | `server.connected = False`: each command raises `StoreGone` |
| To count, read or fail commands | `server.on_command = seen`; `seen("HGET", key, field)` runs before each command and may raise |

No file may load the Redis client or its fake, and no dependency or lock may name them: `tests/test_no_redis_client.py` reads the whole repository and prints the path of a file that does.

### Checking a run

Read the `select` job output of the pull request's Tests run:

```bash
R=repos/the-cloud-clockwork/agentihooks
RUN=<Tests run id>
JOB=$(gh api "$R/actions/runs/$RUN/jobs?per_page=100" --jq '.jobs[]|select(.name=="select")|.id')
gh api --allow-escape-sequences "$R/actions/jobs/$JOB/logs" | grep -E 'Z (scope|count|files_[0-9])='
```

Pull request [5785](https://github.com/the-cloud-clockwork/agentihooks/pull/5785) edited `scripts/doctor/read.py` and `tests/doctor/test_read.py`. Its [Tests run 39746367123](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39746367123) printed:

```text
scope=selected
files_1=tests/doctor/test_empty_seats.py tests/doctor/test_read.py tests/test_suite_speed.py
```

The checks then failed inside the selected tests job of that time on the pull request instead of in the merge group.

Delivered by pull request [4220](https://github.com/the-cloud-clockwork/agentihooks/pull/4220). Its [red run 39064033422](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39064033422) planted an unregistered module on the Redis fake of that time, which the old selector left out. `tests/test_ci_select.py` holds the cases from the table above.

### Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| `unit` fails `test_modules_on_the_store_double_run_on_every_worker` | A test module on the store double sets `pytest.mark.xdist_group` in `pytestmark`. | Remove the mark. |
| `unit` fails with `Import probe exited` | A test module that mentions the store double raises on import. The failure prints the probe's stderr, whose last `Importing` line names the module. | Fix the import error in that module. |
| The queue ejects a pull request on a suite speed check its own run did not select | The change selected nothing, or no selected test mentions the store double, while a merge from `dev` or another queue entry brought in the failing module. | Read the merge group run's failed job, fix the named module in its own pull request, then requeue. |

## Rules

- **A red integration branch keeps merging; promotion does not advance.** A failed promotion run never holds another push to it. The release branch stays on the last green promoted head until a later run passes.
- **Promotion owns the slow checks.** Nothing is dropped to make the earlier tiers fast; it runs at promotion instead, and finished work is never held for a check only promotion runs.
- **A red promotion must produce one fixer task per failing check.** Each must be a `ci` task naming the job, the run and the commit, raised with a ledger alert and closed by the next green run. The fix is an ordinary push to `dev`. Failed jobs that lost their runner, timed out fetching, or hit a server outage have no code cause: they share one [infrastructure outage](../pillars/swarm.md#runner-outage-runs) that the alert names, and no task. A green run also releases the failing check a fixer nobody is working still holds, so the next red run of that check files a new fixer; see [Held causes and the green run](../pillars/swarm.md#held-causes-and-the-green-run).
- **A lost runner is retried once.** A retry after runner loss is not a pass on a failed check. In the merge queue a unit shard whose runner was lost is [rerun inside the same merge group run](#lost-unit-shard-rerun).

## Entering the merge queue

This applies to a repository that takes pull requests through a merge queue; agentihooks and agentihooks-bundle take direct pushes. A pull request enters the `dev` merge queue at the head its pull request checks passed on. It is not brought up to date with `dev` first. The merge group runs the unit suite on that head merged with the newest `dev` and the entries ahead of it. Merging `dev` into a green branch only creates a new head, which needs a second full pull request run before it can be queued. The repository needs an active merge queue on `dev` and a test workflow that runs on `merge_group`; the [dev rules of agentihooks](https://github.com/the-cloud-clockwork/agentihooks/blob/dev/.github/rulesets/README.md) hold no merge queue. The command takes only the swarm slug, the agent identity (`--as` or `AGENTIHOOKS_AGENT_NAME`) and the pull request URL.

In a swarm, an engineer queues its own pull request once its checks pass and its review closes:

```bash
agentihooks swarm <slug> merge queue https://github.com/<owner>/<repo>/pull/<number>
```

The command:

1. Reads the pull request. It refuses a pull request whose base is not `dev`, and one that is not the calling worker's recorded task pull request.
2. Reads the required checks of the pull request's own repository: its `dev` branch rules (`repos/<owner>/<repo>/rules/branches/dev`) and `dev` branch protection, each check by name and, where the rule names one, by app. It refuses unless every required check has reported on the current head and none failed. No workflow file name is assumed, so a repository whose required check comes from a workflow other than Tests is graded the same way. Where neither names a required check, the command grades the gate the repository declares itself, a job named `Gate — Required` in a workflow file at the head, and refuses until that gate is green on the current head. A repository that declares no gate is not held.
3. Enqueues that head with `expectedHeadOid`. GitHub refuses the enqueue if the branch moved after step 1.
4. Prints the pull request's state, head and queue entry:

```json
{"url": "https://github.com/<owner>/<repo>/pull/<number>", "state": "OPEN", "head": "<head sha>", "queued": true, "entry": {"id": "<entry id>", "position": 1, "state": "QUEUED"}}
```

A pull request already in the queue returns its state without another check or enqueue. For one that is not queued, it reads no `dev` comparison, commit list, job or log, never calls GitHub's update branch, and never commits to the branch, whatever changed on `dev` since the checks ran, CI and grading files included. The seat then waits with `agentihooks swarm <slug> wait --on merge <url>`. A pull request released with `agentihooks swarm <slug> ready` is queued the same way by the tick's merge pass once its checks pass.

Merge `dev` into the branch only on a real conflict or when GitHub refuses the enqueue. That commit is a new head, so the command refuses it until the required checks on that head pass.

A repository with no merge queue on `dev` gets a squash merge from the same command instead, only for a ready pull request with green checks and a review decision of none or approved; see the merge command row in the [swarm commands](../pillars/swarm.md).

| Message | Cause | Action |
|---|---|---|
| `required checks on the current pull request head must pass before queueing` | A required check of the pull request's repository has not reported on the current head, is still running, or failed. A failed check is named after `; failed:`. | Wait on checks with `agentihooks swarm <slug> wait --on checks <url>`, or fix the red check, then queue again. |
| `the repository's own gate Gate — Required must be green on the current pull request head before merging; <why>` | The `dev` rules name no required check and the repository's own gate is not green on the current head. The end of the line names the failed checks, or says that the gate is still running or has not reported, that it ended without passing, or that its checks could not be read. | Wait on checks as above, fix the red check or rerun a skipped or cancelled gate, then queue again. |
| `staged compatibility: <reason>` | The pull request body declares a staged prerequisite and candidate pair whose proof is incomplete, stale or unreadable on the exact heads. | Fix the reason named in [Staged compatibility before admission](../pillars/swarm.md#staged-compatibility-before-admission), then queue again. |
| `swarm merge queue operations require a pull request into dev` | The pull request base is not `dev`. | Retarget the pull request to `dev`. |
| `gh: Not Found (HTTP 404)` | The caller's `gh` cannot read the `dev` branch rules of the repository named in the URL. | Check `gh auth status`; the account must read that repository's branch rules and pull requests. |
| `GitHub URL does not identify a pull request` | The URL names no pull request the caller can read. | Check the owner, repository and number in the URL. |
| `final integration must target this task's recorded pull request` | The calling worker's task does not name the URL, and its head is not one of the worker's own worktree branches, or another task names it. | Record it with `agentihooks swarm <slug> pr <url>`, with `--stage` or `--prerequisite` for a pull request that lands before the final one. |
| A GitHub GraphQL error from the enqueue | GitHub refused the entry, for example because the head moved after the read or the pull request conflicts with `dev`. | Read `agentihooks swarm <slug> merge state <url>`, fix the cause, and queue once the new head is green. |

`tests/swarm/test_merge_queue.py` pins this behaviour: a green head is queued as is whatever `dev` changed, and a red head is refused without reading `dev`. Delivered by pull request [3476](https://github.com/the-cloud-clockwork/agentihooks/pull/3476). Its Tests run on the merged head passed: [38840793791](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38840793791). The red and green proofs it cites are Proofs workflow dispatches on branch `ci-323133-0814`: [38745333203](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38745333203) failed on the old path, which still updated the branch from `dev`, and [38746154923](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38746154923) passed on the new one.

`test_queue_adds_another_repositorys_pull_request_to_its_own_merge_queue` in the same file pins the cross repository case below: given a `dev` merge queue and the kernel's required check in its fixture, a pull request in another repository (the test runs antoncore and agentibrain-kernel) joins that repository's queue, and every read addresses that repository. Delivered by pull request [4187](https://github.com/the-cloud-clockwork/agentihooks/pull/4187); its red Proofs run [39058116611](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39058116611) failed on the old Tests workflow lookup with `gh: Not Found (HTTP 404)`, and [39058118542](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39058118542) passed.

### Pull requests in other repositories

The command works on any repository the caller's `gh` can reach, not only agentihooks. Every read and the enqueue address the repository named in the URL, and the merge queue it joins is that repository's own `dev` queue. A task that spans repositories records each pull request with `agentihooks swarm <slug> pr <url>` and queues each one the same way, in dependency order:

```bash
agentihooks swarm <slug> merge queue https://github.com/the-cloud-clockwork/agentibrain-kernel/pull/<number>
```

For agentibrain-kernel, whose `dev` rules require `Gate — Required` reported by GitHub Actions (`gh api repos/the-cloud-clockwork/agentibrain-kernel/rules/branches/dev` lists it with `integration_id` 15368), the command grades that check, not a Tests run, and enqueues into the kernel's `dev` merge queue. A repository with no merge queue on `dev`, such as antoncore, takes the squash merge described above. The antoncore `dev` rules name no required check, so the command waits for the `Gate — Required` job that antoncore declares in its own workflows. The checks wait accepts a pull request or an Actions run in another repository the same way: `agentihooks swarm <slug> wait --on checks https://github.com/<owner>/<repo>/actions/runs/<id>` reads only that repository's run and, when it is red, its jobs.

### Merge priority

The master, only for an outage fix, or the operator moves a green pull request ahead of the waiting entries of the `dev` merge queue:

```bash
agentihooks swarm <slug> merge priority https://github.com/<owner>/<repo>/pull/<number>
```

The priority applies when the command runs, also while a merge group's Tests run is building. Without `--lift` it moves only the entries still waiting, so the groups already under test finish and no Tests run is cancelled; the pull request joins the next group. This deferred priority is the default. The swarm stores no priority for later and replays none. A pull request of an urgent or focused task gets the same priority by code when it enters the queue ([Automatic priority on queue entry](#automatic-priority-on-queue-entry)).

The command:

1. Refuses every caller but the swarm's master seat and the operator with `only the master or the operator prioritizes the merge queue`.
2. Takes the swarm's priority lock, the `queue-priority-active` key, for at most an hour. A holder on the same hive whose process has ended is cleared first. While another priority or the refresh requeue holds the lock, the command fails with `another merge queue priority is running; try again when it ends`.
3. Reads the pull request and refuses, in this order: `queue priority requires an open pull request into dev`, `queue priority requires a ready pull request`, `queue priority requires a dev merge queue`, `staged compatibility: <reason>`, and `required checks on the current pull request head must pass before queueing`. A refused priority moves nothing and writes no journal record.
4. Dequeues, tail first, every waiting (`QUEUED`) entry ahead of the pull request, and every waiting entry behind it when it is already queued. Each entry is read again just before its dequeue, and one that started building since stays in place. Entries whose merge group is building stay in place unless the caller passed `--lift`.
5. Queues the pull request at its head when it is not in the queue. After a failed dequeue it does so only for a pull request that was queued when the command started and that the queue ejected during the pass. It then queues each displaced entry again at the head it had, in its original order, after that entry's own staged compatibility check. Restoring stops at the first refused entry.
6. Marks the pull request head hotfix in the swarm's [CI lab](ci-lab.md#control-routes), even when a queue step failed, and writes the `priority` record with the queue steps and the lab's reply to the [queue journal](#the-queue-journal).
7. Sends an information only inbox notice to the owner of each restored entry still working its task ([Merge priority owner notices](../pillars/swarm.md#merge-priority-owner-notices)).
8. When a step failed, requeues the entries still left out at once, as below, and fails with the step errors joined by `; `.

A master lifts on its own only for an outage fix whose blocker has agents stopped; any other lift runs on the operator's words. It writes a `priority-lift` journal record before taking the lock, so a busy or refused priority can still leave one, then runs the same steps with one difference: step 4 also dequeues every entry ahead of the pull request that is under test, and behind it when it is already queued. Step 5 restores those entries with the waiting ones, behind the pull request and in their original order. Their merge groups are discarded, so the Tests runs already spent on them are lost, and each restored entry is tested again in a new group behind the pull request ([Queue rebuild records](#queue-rebuild-records)). The queue builds up to five entries at a time, each with its own unit suite run, so one lift can lose up to five of those runs. Use it only for a blocker that has agents stopped:

```bash
agentihooks swarm <slug> merge priority https://github.com/<owner>/<repo>/pull/<number> --lift
```

For a queue holding a group under test A, then the waiting entries B and C, then the critical pull request P, the two forms send:

| Command | Dequeued, tail first | Queue after the pass |
|---|---|---|
| `merge priority <P>` | C, B | A (still testing), P, B, C |
| `merge priority <P> --lift` | C, B, A | P, A, B, C |

The `priority` journal record lists those dequeues and the `restore` steps in the order sent.

#### Automatic priority on queue entry

A pull request of an urgent or focused task gets the priority by code when it enters the `dev` merge queue, with nobody running `merge priority`. Three paths queue a pull request and then apply it:

- `agentihooks swarm <slug> merge queue <url>`, for every caller the command admits.
- The `ready` merge pass, when it queues the green head of a released task.
- The `ready` merge pass requeue after a transient unmergeable exit.

It runs only after a new enqueue into a repository with a `dev` merge queue. A pull request already in the queue, a repository with no merge queue (which takes the squash merge), `merge dequeue` and `merge state` skip it.

The swarm reads the tasks that name the pull request and applies the priority when one of them:

- has rank `urgent`, or
- sits under a focus record, for a follow up task one the operator wrote or that carries his words ([Focus](../pillars/swarm.md#focus)).

Any other pull request keeps its first in, first out place.

The move is the reorder above without `--lift`, so the groups under test keep running and the pull request joins the next group. It takes the same lock as step 2, runs the pull request refusals of step 3, moves the waiting entries ahead of the new entry behind it, marks the head hotfix in the CI lab, writes the `priority` journal record and sends the owner notices with the sender `swarm`. It never writes `priority-lift`.

The pull request stays queued whatever the priority does. The `merge queue` output reports the outcome under `priority`, or a failure of the priority step under `priority_error`:

```bash
agentihooks swarm <slug> merge queue https://github.com/<owner>/<repo>/pull/<number> \
  | jq -c 'with_entries(select(.key == "queued" or .key == "priority" or .key == "priority_error"))'
```

| `priority` | Meaning |
|---|---|
| absent | No priority was tried: the pull request was already queued, or the repository has no merge queue |
| `null` | No task naming the pull request is urgent or focused |
| `{"url", "displaced", "errors", "lab"}` | The priority ran; `displaced` lists the entries it moved behind the pull request |
| `{"url", "errors"}` | The priority was refused or a step failed, for example `another merge queue priority is running; try again when it ends`. Entries it left out are requeued as below |
| absent, with `priority_error` | The priority step raised before it could report an outcome, for example `HTTP Error 409: Conflict` from the ledger hierarchy read. GitHub accepted the entry, so the command prints the queue outcome and exits zero |

The merge watcher does not read that outcome and never retries a refused priority, because its next pass finds the pull request already queued. The master or the operator can then run `merge priority <url>`.

| Symptom | Check and response |
|---|---|
| A focused task's pull request entered the queue and did not move | Read `priority` in the `merge queue` output, or the last `priority` journal record for the pull request. `null` means no task naming it was urgent or focused |
| `priority.errors` names the busy lock | Another priority held the lock. Run `merge priority <url>` once it ends |
| Groups under test were cancelled | Only `--lift` dequeues them. Look for a `priority-lift` record in the queue journal |

#### Entries an interrupted priority left out

An entry the priority dequeued and could not queue again stays in the swarm's displaced set, the `queue-priority-displaced` key. The command retries it at once after a failed step, and the swarm refresh job the tick starts retries it on every run under the same lock, earliest displacement first. Each retry reads the pull request:

| Pull request | Result |
|---|---|
| Closed, merged, no longer into `dev`, or already back in the queue | Dropped from the set with no record |
| A draft, a moved head or a conflict with `dev` | Left out: a `priority-requeue-skipped` record carrying `reason`, one inbox notice to its owner, and dropped from the set |
| Anything else | Queued again at its recorded head once its staged compatibility check passes: a `priority-requeue` record |
| The read, the check or the enqueue fails | The entry stays for the next run and its owner gets one inbox notice per displacement. The refresh job also raises a `merge` ledger alert naming the pull request and the error |

While a priority holds the lock, the refresh job reports `merge queue priority waits: another merge queue priority is running; try again when it ends` and retries on its next run.

`tests/swarm/test_merge_queue_priority.py`, `tests/swarm/test_queue_priority.py` and `tests/swarm/test_queue_entry_priority.py` pin this behaviour, under the feature map entries `merge-priority-moves-waiting-entries-at-once`, `merge-priority-operator-lift` and `merge-priority-automatic-entry`. [Pull request 11818](https://github.com/the-cloud-clockwork/agentihooks/pull/11818) made the priority move the waiting entries at once, and [pull request 12065](https://github.com/the-cloud-clockwork/agentihooks/pull/12065) retired the replay of deferred priorities from the refresh. [Pull request 12346](https://github.com/the-cloud-clockwork/agentihooks/pull/12346) made `--lift` remove the groups under test and added the automatic priority on queue entry. Before it, Tests run [44454738193](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44454738193) failed `test_operator_lift_is_journaled` because the entry under test was never dequeued, and Proofs run [44641100197](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44641100197) failed the queue entry tests; Proofs run [44655372293](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44655372293) passed the focused set.

## Lab merge group interaction rule

For a `merge_group` head, the lab scheduler calls `scripts.ci_lab.interaction.decide` to choose between the test units the group's entries invalidate and the whole suite. A test unit is a test id of the manifest. The rule is pure. It reads the group's diff against `dev`, each entry's changes, the dependency manifest of `scripts.dep_manifest`, the test units with a cached verdict, the entry limit and the `pyproject.toml` flag, which the caller computes with `scripts.ci_select.pyproject_reaches_tests`. It returns the unit set or `FULL`. `full_reason` names the clause that held, checked in this order:

| Clause | `FULL` when | Read from |
|---|---|---|
| `harness` | the group diff touches a harness file, a `conftest.py` that is not nested below a tests subfolder, or a `pyproject.toml` table that reaches every test | `scripts.ci_select.needs_full_suite`, with the `pyproject.toml` flag from `scripts.ci_select.pyproject_reaches_tests` |
| `entries` | the group holds more entries than the limit | `lab.queue.full_suite_entries` in `delivery.yaml`, default 5, the merge queue's largest group |
| `overlap` | two entries change a common Python module; a shared file that is no module, such as `feature-map.json`, does not count | each entry's changes |
| `cache` | more than half the manifest's test units have no cached verdict | the store lookups for the group head |

When no clause holds, the result is the union of `scripts.dep_manifest.invalidated` over the entries. An entry that changes a global input of the manifest, such as `.github/test-requirements.lock`, invalidates every unit, so the set is then the whole manifest. `tests/ci_lab/test_interaction.py` holds the property cases for each clause and its boundary.

### How the scheduler derives each entry's changes

`scripts.ci_lab.scheduler.MirrorExpander` builds the group from its git mirror. The merge queue stacks each pull request of a group as one commit on the first parent chain from `dev` to the group head, so the scheduler runs `git rev-list --first-parent <base>..<head>` and takes each listed commit as one entry. An entry's changes are `scripts.dep_manifest.changes` between that commit's first parent and the commit itself, so they hold only what that pull request changed, never the entries stacked below it. The group's diff is `scripts.dep_manifest.changes` between the base and the head.

### Test files the manifest does not know

The manifest lists only the tests of the `dev` commit it was stored for, so `scripts.dep_manifest.invalidated` never names a test module an entry adds. For a `merge_group` head the scheduler therefore also adds one test unit per test module in the entries' changes that the head tree holds and the manifest lists no test of, whether the rule chose a unit set or `FULL`. Each such unit's member is the module's path, and `scripts.ci_lab.expand_tests.unlisted_units` keys it as a broad test: on every file under `hooks/`, `scripts/` and `tests/`, the inputs every test shares, the invocation and the toolchain. `scripts.ci_lab.run_tests.outside` records no manifest files for such a member, so it reports every file the module opens except the inputs the executor treats as shared, a narrower set than the key's. `StoredManifests` keeps a note that names such a module apart from the test records, under the manifest's `unlisted` mapping, and `unlisted_units` adds the noted files to that module's key, so a change to a file the module opened outside those trees and shared inputs, or its removal, rekeys the module's next unit.

## Queue shard sizing

A merge group runs on the `anton-oss` runner pool, the one every other trusted event uses. No admission and no workflow names the separate `anton-oss-queue` pool any more. The merge queue of agentibrain-kernel `dev` follows the same admission.

agentihooks `dev` has no merge queue, so the shard sizing below is unused until one returns. Its numbers describe the `anton-oss-queue` pool of 48 runners; `MAX_SHARDS` in `tests/queue_shards.py` is 28 today, where the table and the plan outcomes below say 40. The queue shard planner, `tests.queue_shards`, never plans more shards than the pool holds, so no shard waits for another shard's runner to free up.

### How the plan is built

No step of the Tests workflow calls the planner any more. A split job that plans a merge group would run these two commands, once per Python version:

```bash
python -m tests.queue_shards --root . --collection collected.json --version "$PYTHON_VERSION" --reused reused.json --output queue-plan.txt
python -m tests.queue_shards combine --from-output queue-plan.txt --root . --inputs queue-input
```

1. The first command prices every collected test from the median of the recent dev durations, drops tests the queue reuses, and starts at 12 shards. It adds one shard at a time until the predicted slowest shard is under `TARGET_SECONDS`, or half the step timeout when that is lower, or until it reaches `MAX_SHARDS`. It writes `queue_312=<legs>` to `queue-plan.txt` and prints `Python 3.12: <n> queue shards, predicted slowest <s>s of <target>s`.
2. `combine` reads the plan back and grades it against the pool. The `queue_312` output of the `split` job, which the `unit` matrix reads on a merge group, is empty.

| Setting | Value | Where it comes from |
|---|---|---|
| `MAX_SHARDS` | 40 | The 48 `maxRunners` of the antoncore `anton-oss-queue` scale set, less `split`, `test-count` and `collect`, the other merge group jobs on that pool, with five runners spare for an overlapping group's planning jobs |
| `STEP_SECONDS` | 720 | The `timeout-minutes` of the `unit` job's `Run tests` step, 30 minutes, read from `.github/workflows/test.yml` at import, less `SLOW_NODE_SECONDS`, 1080 s that no plan may use and that stay free for a slow node; see [Step timeout limits](#step-timeout-limits) |
| `TARGET_SECONDS` | 195 | The slowest shard the planner sizes for: 15 s under the 210 s acceptance, because merge group runs [40119907157](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40119907157) and [40119162144](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40119162144) after pull request [6707](https://github.com/the-cloud-clockwork/agentihooks/pull/6707) predicted 240 s and 264 s against a slowest `Run tests` step of 239 s and 242 s |
| Half step timeout | 360 s | The most a plan may predict before `combine` refuses it; also the sizing target when lower than `TARGET_SECONDS` |
| `SLOWDOWN` | 1.85 | The one margin: factor applied to the predicted slowest shard from median durations, calibrated so the prediction lands within 15 % of the slowest `Run tests` step of ten recorded merge groups |
| `STARTUP_SECONDS` | 30 | Added to every shard's prediction |

### What combine decides

Every plan that is not refused ends with the line `<n> queue jobs fit one wave of 40 runners; predicted slowest test step <s>s`; a capped plan prints its warnings before it.

| Plan | Outcome | Log line |
|---|---|---|
| At most 40 jobs, slowest under 360 s | Runs as one wave | `<n> queue jobs fit one wave of 40 runners; predicted slowest test step <s>s` |
| At most 40 jobs, slowest at or over 360 s | The step fails and the merge group goes red | `Queue plan exceeds 360s of the step timeout: <s>s` |
| More than 40 jobs, from `--from-output` with `--root` and `--inputs` | Replanned at 40 shards for every version and written back to `queue-plan.txt` | `::warning::<n> queue jobs exceed the pool of 40; capped at 40 shards` |
| Capped plan whose slowest shard reaches 720 s | Still runs at 40 shards, with a warning | `::warning::The capped queue plan predicts <s>s, over 720s of the step timeout` |
| More than 40 jobs from `--plans` | Refused | `<n> queue jobs exceed the pool of 40` |

The capped path caps the total across Python versions, not each version, so two versions share the 40 runners. With 3.12 alone the first command already stops at 40, so a plan that cannot reach 360 s at 40 shards is refused rather than capped. A single test too slow to fit any shard produces that refusal.

### Changing the pool

`MAX_SHARDS` must equal the queue pool `maxRunners` less any queue pool job that runs at the same time as the unit stage. When the antoncore scale set changes, change `MAX_SHARDS` in `tests/queue_shards.py` by pull request in the same window. Raising the pool is an antoncore change and stays with the operator. `tests/test_queue_shards.py` pins the cap: `test_a_fifty_job_queue_plan_is_capped_to_the_forty_shard_queue_pool` plants a 50 job plan and expects `50 queue jobs exceed the pool of 40; capped at 40 shards`.

### Checking a queue shard run

Read the plan from the `split` job log, then list the unit shards and their runner waits:

```bash
run="<merge group run id>"
gh api "repos/the-cloud-clockwork/agentihooks/actions/runs/$run/attempts/1/jobs" --paginate \
  --jq '.jobs[] | select(.name | startswith("unit (")) | [.name, .created_at, .started_at, .completed_at] | @tsv'
```

A shard's runner wait is `started_at` minus `created_at`. Count the shards: more than 40, or start times that fall into two groups minutes apart, means a second wave. The Doctor measure prints the run attempt's queue tier wall time in seconds:

```bash
agentihooks doctor rig-grade-swarm measure "ci-tier-wall-time/<run id>-<attempt>"
```

It prints `<finding> <seconds>`, for example `ci-tier-wall-time/39269601765-1 573`. A finding fires when the tier wall time passes 15 minutes, 900 s. A run with no recorded tier wall time is refused with `has no tier wall time`.

### Python 3.12 timing after the version removal

The read only research in [issue 5449](https://github.com/the-cloud-clockwork/agentihooks/issues/5449) measured the last twenty merge group Tests runs available in its 21 October window, after [5289](https://github.com/the-cloud-clockwork/agentihooks/pull/5289) made queue unit shards Python 3.12 only. GitHub records that merge at 2026-10-20T16:52:04Z. The measured runs were created from 2026-10-21 00:45 to 05:01 UTC and all succeeded. This is a dated baseline; the [current planner settings](#how-the-plan-is-built) have changed since it was measured.

For every completed `unit (3.12, n)` job, the research read the `Run tests` step duration, job duration and runner wait (`started_at` minus `created_at`). The split log supplied the shard count and predicted slowest step. At that time the planner started at twelve shards and added shards until its prediction was below 360 seconds, half the 720-second `Run tests` timeout. Its model used `SLOWDOWN = 1.5` and `STARTUP_SECONDS = 30`. These were workflow and planner settings, not command options or environment overrides for the measurement.

All times below are seconds. Margin is `720 - slowest step`; actual/predicted compares the slowest measured test step with the split log prediction. Runner wait is separate from test step time.

| Run | Shards | Slowest shard | Slowest step | Budget margin | Predicted slowest | Actual/predicted | Max wait | Median wait |
|---|---|---|---|---|---|---|---|---|
| [39547261885](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39547261885) | 15 | unit (3.12, 4) | 298 | 422 | 354.3 | 0.84 | 59 | 13 |
| [39546281646](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39546281646) | 15 | unit (3.12, 4) | 280 | 440 | 346.1 | 0.81 | 154 | 13 |
| [39545438351](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39545438351) | 15 | unit (3.12, 2) | 298 | 422 | 346.4 | 0.86 | 60 | 12 |
| [39544361559](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39544361559) | 15 | unit (3.12, 5) | 270 | 450 | 346.1 | 0.78 | 661 | 402 |
| [39543773254](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39543773254) | 13 | unit (3.12, 6) | 299 | 421 | 359.0 | 0.83 | 52 | 14 |
| [39543667755](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39543667755) | 13 | unit (3.12, 5) | 305 | 415 | 358.8 | 0.85 | 48 | 13 |
| [39539702444](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39539702444) | 15 | unit (3.12, 15) | 292 | 428 | 356.9 | 0.82 | 153 | 11 |
| [39539254367](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39539254367) | 15 | unit (3.12, 15) | 290 | 430 | 356.9 | 0.81 | 128 | 25 |
| [39538738982](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39538738982) | 15 | unit (3.12, 15) | 263 | 457 | 356.9 | 0.74 | 234 | 146 |
| [39535809203](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39535809203) | 16 | unit (3.12, 14) | 251 | 469 | 343.8 | 0.73 | 271 | 153 |
| [39535003559](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39535003559) | 16 | unit (3.12, 14) | 262 | 458 | 343.9 | 0.76 | 152 | 149 |
| [39530900324](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39530900324) | 15 | unit (3.12, 9) | 298 | 422 | 347.7 | 0.86 | 59 | 14 |
| [39529159214](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39529159214) | 15 | unit (3.12, 13) | 270 | 450 | 359.9 | 0.75 | 59 | 12 |
| [39528716304](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39528716304) | 16 | unit (3.12, 5) | 274 | 446 | 356.5 | 0.77 | 527 | 244 |
| [39528560896](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39528560896) | 16 | unit (3.12, 1) | 271 | 449 | 356.3 | 0.76 | 72 | 35 |
| [39526766219](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39526766219) | 17 | unit (3.12, 16) | 251 | 469 | 343.9 | 0.73 | 801 | 572 |
| [39526500365](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39526500365) | 17 | unit (3.12, 1) | 245 | 475 | 343.9 | 0.71 | 75 | 13 |
| [39526251616](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39526251616) | 17 | unit (3.12, 9) | 290 | 430 | 343.8 | 0.84 | 43 | 14 |
| [39523801715](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39523801715) | 16 | unit (3.12, 7) | 252 | 468 | 357.7 | 0.70 | 178 | 129 |
| [39523208346](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39523208346) | 16 | unit (3.12, 11) | 293 | 427 | 357.8 | 0.82 | 666 | 606 |

Across all 308 shards, test step time was median 243 seconds, p95 290 seconds and maximum 305 seconds. The slowest was `unit (3.12, 5)` in run 39543667755 at thirteen shards: 415 seconds, about 58 percent, below the step budget and 55 seconds below the planner target. Runner wait was median 19 seconds and maximum 801 seconds; eight of the twenty runs had median waits above 100 seconds. A large step margin therefore does not establish a short queue tier.

**Ruling:** lowering the twelve shard floor would not reduce runners in this sample. Every plan grew to thirteen through seventeen shards because its prediction at twelve exceeded 360 seconds. No CI task was filed to lower the floor. Actual slowest time was 0.70 to 0.86 of predicted, mean 0.79; the research proposed calibration of the prediction model as a follow up. Later calibration is recorded in pull request [5659](https://github.com/the-cloud-clockwork/agentihooks/pull/5659) and the [current planner settings](#how-the-plan-is-built). The historical sample alone does not justify changing today's settings.

#### Repeat the measurement without dispatching runs

Use authenticated `gh` with read access to repository Actions. Select the Tests merge group runs after the relevant merge, fixing an upper cutoff so later runs do not change the sample. This example reconstructs the research window; for a new measurement replace both timestamps and record the cutoff with its run list:

```bash
gh api --method GET repos/the-cloud-clockwork/agentihooks/actions/workflows/test.yml/runs \
  -f event=merge_group -f created='2026-10-20T16:52:04Z..2026-10-21T05:02:00Z' \
  -F per_page=20 --jq '.workflow_runs[] | {id, run_attempt, created_at, conclusion, html_url}'
```

For each returned run, record its attempt and read every jobs page. The following prints the shard, test step seconds, job seconds and runner wait seconds:

```bash
run="39543667755"
attempt="1"
gh api "repos/the-cloud-clockwork/agentihooks/actions/runs/$run/attempts/$attempt/jobs?per_page=100" --paginate \
  --jq '.jobs[] | select(.name | startswith("unit (3.12,")) |
    select(.status == "completed") |
    . as $job | .steps[] | select(.name == "Run tests") |
    select(.started_at != null and .completed_at != null) |
    [$job.name,
     ((.completed_at | fromdateiso8601) - (.started_at | fromdateiso8601)),
     (($job.completed_at | fromdateiso8601) - ($job.started_at | fromdateiso8601)),
     (($job.started_at | fromdateiso8601) - ($job.created_at | fromdateiso8601))] | @tsv'
split_job="<split job id>"
gh api --allow-escape-sequences "repos/the-cloud-clockwork/agentihooks/actions/jobs/$split_job/logs" \
  | rg 'Python 3\.12:'
```

Take the split job ID from the same jobs response and read its `Python 3.12: N queue shards, predicted slowest Xs of 360s` line; later planners may print a different target. For each run retain the shard count, slowest shard, median step, prediction, maximum and median wait, and subtract the slowest step from the workflow's timeout at that run's commit. Use one recorded attempt consistently; a rerun is a separate observation. Report missing steps, incomplete runs or expired logs as evidence gaps rather than zero durations. If fewer than twenty runs exist after the merge, report that sample size. These commands list runs, jobs and logs; they dispatch and rerun nothing.

### Concurrent merge groups on one pool

The shard cap keeps one merge group inside one wave, but the queue then built up to three entries at a time (`max_entries_to_build` 3) and every group sent its shards to the same `anton-oss-queue` pool. Two groups that reach their unit stage together ask for up to 60 runners, so the later group's shards wait for the earlier group's shards to finish. That wait, not the shard plan, is what pushed merge group tiers over 15 minutes on the night of 19 to 20 October.

Doctor finding `ci-tier-wall-time/39346819295-1` fired on merge group run [39346819295](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39346819295), which took 911 s: 201 s before the unit stage, 599 s in it and 111 s after it. Its 30 shards were created while 27 shards of merge group run 39346300411 were still waiting or running, a demand of 57 on the 30 runners the pool held then. Its shards waited a median 128 s and up to 293 s for a runner.

The cause task read every merge group Tests run from 18:00 to 01:30 UTC through the jobs API: 130 runs, 88 run attempts with unit shards. Each attempt ran 30 unit shards in 80 of 88 cases, plus three other queue jobs (the two `test-count` legs and `split`) that finished before the first shard was created, so no other queue job competed with the unit stage. Attempts are grouped by how many shards of other groups were waiting or running when their own unit stage started:

| Other groups' shards in flight | Attempts | Median shard wait | Worst shard wait, median and max | Unit stage median | Green first attempts over 15 minutes |
|---|---|---|---|---|---|
| Under 10, alone | 24 | 18 s | 119 s, 224 s | 373 s | 2 of 17 |
| 10 to 40, one other group | 42 | 124 s | 266 s, 471 s | 480 s | 9 of 31 |
| Over 40, two or more groups | 22 | 331 s | 518 s, 713 s | 702 s | 10 of 15 |

Two other ways of counting a group as concurrent, the peak of other shards during its own wait or any other queue job overlapping that wait, move attempts between rows but keep the same rise: the alone median shard wait is 18 s under all three, and two or more groups put 11 of 18 and 14 of 25 green first attempts over 15 minutes.

Across the night 27 to 30 queue runners were busy 57 percent of the time, and 67 percent of all queue job wait minutes (4181 of 6227) passed with 28 or more busy. Demand, waiting plus running, was over 30 for 63 percent of the time, over 60 for 14 percent and peaked at 90. On an idle pool a shard was picked up in a median 19 s. The queue built 17.4 groups an hour, of which 8.4 went green; 64 of the 130 runs were cancelled and used 2333 of the 10058 queue runner minutes. With a median green tier of 788 s for a group alone, one group at a time would serve about 4.6 groups an hour.

The cause is recorded in issue [5037](https://github.com/the-cloud-clockwork/agentihooks/issues/5037). The task was read only: it changed neither the pool nor `MAX_SHARDS`, and wrote the numbers above onto the operator's ledger follow up. The remedy among a bigger pool, one group building at a time, or a shard plan sized to the runners actually free stays with the operator.

To measure overlap for a window, list the merge group runs and then each run's unit shards with their creation and start times:

```bash
since="2026-10-19T18:00:00Z"
gh api "repos/the-cloud-clockwork/agentihooks/actions/runs?event=merge_group&created=>=$since&per_page=100" --paginate \
  --jq '.workflow_runs[] | select(.name == "Tests") | [.id, .run_attempt, .created_at, .conclusion] | @tsv'
run="<merge group run id>"
attempt="<attempt>"
gh api "repos/the-cloud-clockwork/agentihooks/actions/runs/$run/attempts/$attempt/jobs?per_page=100" --paginate \
  --jq '.jobs[] | select(.name | startswith("unit (")) | [.name, .created_at, .started_at, .completed_at] | @tsv'
```

For the finding run, the runs listing with `since` set to `2026-10-20T00:10:00Z` prints, among others:

```text
39346819295	1	2026-10-20T00:18:07Z	success
39346300411	1	2026-10-20T00:12:53Z	success
```

and the jobs listing for run `39346819295`, attempt `1`, prints 30 shard rows such as:

```text
unit (3.12, 2)	2026-10-20T00:21:28Z	2026-10-20T00:23:23Z	2026-10-20T00:28:45Z
unit (3.11, 5)	2026-10-20T00:21:28Z	2026-10-20T00:21:44Z	2026-10-20T00:25:36Z
```

That night's groups still ran Python 3.11 and 3.12 legs inside the same 30 shards; 3.11 left CI later.

A group's other shards in flight at its unit start is the number of other groups' unit shards whose `created_at` is before that group's first shard `created_at` and whose `completed_at` is after it. A group whose shards wait over a minute with that number over 10 is sharing the pool with another group; a wait with that number under 10 does not come from another merge group.

The queue pool changed after the finding: antoncore pull request [1036](https://github.com/the-cloud-clockwork/antoncore/pull/1036), merged 21 October, sets `anton-oss-queue` to `minRunners` 12 and `maxRunners` 18 in `values-oss-queue.yaml`; the scale set has since moved to `maxRunners` 48 (antoncore pull request [1245](https://github.com/the-cloud-clockwork/antoncore/pull/1245)), and `MAX_SHARDS` 40 leaves room for `split`, `test-count` and `collect`, the other merge group jobs on that pool. Compare the two before reading a shard wait against the numbers above.

### Troubleshooting queue shard sizing

| Symptom | Cause | Fix |
|---|---|---|
| `Queue plan exceeds 360s of the step timeout` | 40 shards cannot bring the slowest shard under half the step timeout, often one slow test or a slow serial group | Split or speed up the slow test file; the planner log names the predicted seconds |
| Shards wait minutes for a runner while each group plans 40 or fewer | Several merge groups build at once and share the 48 runners; the queue builds up to five entries at a time | Read the runner waits of every group running in the same minutes before changing the plan; see [Concurrent merge groups on one pool](#concurrent-merge-groups-on-one-pool) |
| More than 40 `unit` jobs in one run | `MAX_SHARDS` no longer matches the pool, or a second Python version was added without the capped path | Compare `MAX_SHARDS` with the antoncore scale set `maxRunners` |

### Delivery evidence

Delivered by pull request [4803](https://github.com/the-cloud-clockwork/agentihooks/pull/4803) for issue [4801](https://github.com/the-cloud-clockwork/agentihooks/issues/4801), which lowered `MAX_SHARDS` from 40 to 30. Before: merge group run [39249741419](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39249741419) planned 40 unit shards on the 30 runner pool, 10 waited for a second wave with runner waits up to 346 s, and the queue tier took 948 s. After: the first successful merge group run started after the merge, [39269601765](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39269601765), ran 30 unit shards in one wave, all started within 63 s, with a 308 s unit stage and a 574 s tier wall. Runner wait was median 29 s and worst 82 s; 8 of 30 shards still waited over 30 s, which overlapping merge groups explain. Later changes on the same planner balanced capped shards by predicted slowest shard ([4884](https://github.com/the-cloud-clockwork/agentihooks/pull/4884)), read the step timeout from the workflow ([5043](https://github.com/the-cloud-clockwork/agentihooks/pull/5043)), dropped Python 3.11 from CI ([5327](https://github.com/the-cloud-clockwork/agentihooks/pull/5327)) and calibrated `SLOWDOWN` ([5659](https://github.com/the-cloud-clockwork/agentihooks/pull/5659)).

## Step timeout limits

The queue shard planner and the shard budget grade shards against the time their test step may run. Both read that time from one source, the `timeout-minutes` of the step in `.github/workflows/test.yml`, so a timeout change in the workflow moves the planner target and the budget in the same commit.

| Reader | Job | Step | Timeout today | Limit it sets |
|---|---|---|---|---|
| `tests.queue_shards` (`STEP_SECONDS`) | `unit` | `Run tests` | 30 minutes | 1800 s, of which the planner leaves 1080 s free (`SLOW_NODE_SECONDS`) and plans with 720 s; it grows shards toward `TARGET_SECONDS`, 195 s, and a queue plan must predict its slowest shard under half of it, 360 s |
| `tests.shard_budget`, a unit shard | `unit` | `Run tests` | 30 minutes | 1800 s of elapsed test step time |

The 30 minutes come from gate [53037655219](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/53037655219) of 31 December 2026, which cut a leg at 20 minutes with 99 percent of its tests passed while the CI machines were full; its slowest green leg took 19.7 minutes. The limit only guards against a hang: a single test still ends after 60 seconds. The job has 38 minutes, the limits of the browser install and the test step plus 2, which leaves the other steps 8. The same gate cut the own rules scan of `semgrep.yml` at 300 s, so each scan worker has 480 s (`WORKER_SECONDS`), its step 9 minutes and its job 14, which holds the slowest measured setup of 261 s and the step. The guarded scans of `gates` have 420 s (`WORKER_SECONDS`) of their job's 9 minutes; of 116 such jobs the slowest passing scan took 315 s and everything beside it at most 79 s. A scan that ends at its limit without a finding, in `scan` or in `gates`, runs once more in `scan-again` or `gates-again`, and the gate takes that result; a finding is red at once.

### How a limit is read

`step_seconds(job)` in `tests/shard_budget.py` maps the job to its step name (`STEPS`: `unit` to `Run tests`), takes the workflow text from that job's header on, finds the first step of that name after it, keeps that step's text up to the next step, and returns the step's `timeout-minutes` times 60. A `timeout-minutes` line of a later step is never read. `tests.queue_shards` imports it and sets `STEP_SECONDS = step_seconds("unit") - SLOW_NODE_SECONDS` when the module loads, so the planner needs no YAML library.

The reader expects the plain form the workflow uses today:

```yaml
  unit:
    steps:
      - name: Run tests
        timeout-minutes: 30
```

A renamed job or step, a step without `timeout-minutes`, or a timeout written as an expression stops the read with a Python error: `IndexError: list index out of range` when the job or step name is not found, `TypeError: 'NoneType' object is not subscriptable` when the step holds no integer `timeout-minutes` line. For the planner that error happens at import, so the merge group `split` job fails before it plans. Rename the step and its entry in `STEPS` in the same pull request.

### Elapsed time records

The test step times pytest with the shell's `SECONDS` and writes `elapsed.json` next to `durations.json`, keeping pytest's exit status, so a failed shard still records its time:

| Job | `elapsed.json` | Uploaded in |
|---|---|---|
| `unit` | `{"seconds": <n>}` | `durations-<python>-<shard>`, with `durations.json` and `durations.sha256` |

The budget grades each shard on its `elapsed.json` seconds and picks the step from its `job` field, `unit` when the field is absent. A folder with `durations.json` and no `elapsed.json` is graded on the sum of its test durations against the `Run tests` limit.

### Running the shard budget

`shard-check` runs it as its last check, `Check every shard's test time fits the Run tests deadline`, on every event except `merge_group`, over every downloaded `durations-3.12-*` artifact:

```bash
python -m tests.shard_budget $REPORT shard-durations/*/durations.json
```

A unit leg that did not pass stops none of the job's checks: they grade the reports that exist, and the closing step `Require every planned shard to pass` ends the job red. On a gate run the step `Wait for every planned shard` names each leg its time limit cut as an error of its own, `unit (3.12, 4) was cut by its time limit: Run tests ran 1807 s of the 1800 s it may take, and its tests had not ended`. GitHub reports such a step as failed, so the check goes by the time the step ran.

| Event | `REPORT` | A shard over its limit |
|---|---|---|
| Gate run (`workflow_dispatch` on `dev`) | `--report` | `::warning::`, the step stays green |
| Full scope pull request, dispatch | empty | `::error::`, `shard-check` fails |
| `merge_group` | step skipped | Not graded; shard budgets never hold the queue |

A shard folder that holds no `durations.json` fails the step in both modes: `::error::No shard durations at <paths>, so those shards cannot be graded.`

The first line names the slowest shard and the limit of its own step; one line per shard follows, slowest first:

```text
2 shards, slowest 1811.0 s of test time against the 30 minute Run tests deadline of 1800 s
durations-3.12-1 1811.0 s over budget
durations-3.12-2 120.0 s
::error::1 of 2 shards passed the 1800 s budget.
```

When shards over budget have different limits, the last line joins them with `or`. `--budget <seconds>` replaces every step limit with one number, and the first line then reads `against a budget of <seconds> s`.

### Tests that pin the limits

| Test | Pins |
|---|---|
| `test_the_planner_keeps_eighteen_minutes_of_the_unit_run_tests_step_free` in `tests/test_queue_shards.py` | `STEP_SECONDS` equals the `Run tests` timeout less 1080 s |
| `test_the_default_budget_is_the_run_tests_step_deadline` in `tests/test_shard_budget.py` | A unit shard is graded against the `Run tests` timeout |
| `test_unit_step_records_elapsed_time_and_preserves_pytest_status` in `tests/test_ci_workflow.py` | The unit step writes `elapsed.json` and keeps pytest's exit status |

### Troubleshooting step timeout limits

| Symptom | Cause | Fix |
|---|---|---|
| `split` fails with `IndexError: list index out of range` from `step_seconds` | The `unit` job or its `Run tests` step was renamed | Update `STEPS` in `tests/shard_budget.py` with the new name |
| `TypeError: 'NoneType' object is not subscriptable` from `step_seconds` | The step's `timeout-minutes` was removed or written as an expression | Keep a plain integer `timeout-minutes` on the step |
| The queue plans more shards than the step timeout needs | An older planner with a fixed timeout; before pull request 5043 it assumed 420 s while the step allowed 720 s | Merge `origin/dev`; the `split` log prints `of 195s` while the timeout is 30 minutes |
| `KeyError` from `tests.shard_budget` | An `elapsed.json` names a job other than `unit` | Add the job and its step to `STEPS` |

### Delivery evidence

Delivered by pull request [5043](https://github.com/the-cloud-clockwork/agentihooks/pull/5043) for issue [5041](https://github.com/the-cloud-clockwork/agentihooks/issues/5041). Before it, the planner held a fixed 420 s timeout while `Run tests` stopped at 720 s, and the budget graded every shard, selected legs included, against a fixed twelve minutes of summed test time, though `Run the selected tests` stops at seven minutes and recorded no elapsed time. Red: Tests run [39357706899](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39357706899), on the test only commit, failed exactly the six new or changed tests. Green: Tests run [39358460209](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39358460209).

Measured over completed merge group Tests runs, counting Python 3.12 unit shards per group and the slowest `Run tests` step: the last ten groups before the merge ran 20 shards each, slowest 388 s; the ten groups after 06:01 UTC on 20 October ran a mean of 13.3 shards (13 or 14), slowest 305 s, and no shard reached 720 s. Calibrating `SLOWDOWN` from 1.5 to 1.15 in pull request [5659](https://github.com/the-cloud-clockwork/agentihooks/pull/5659) later changed the plan again. Pull request [6707](https://github.com/the-cloud-clockwork/agentihooks/pull/6707) for issue [6703](https://github.com/the-cloud-clockwork/agentihooks/issues/6703) dropped the slowest of five durations and set `SLOWDOWN` to 1.85 on median durations, calibrated on merge group runs [40084693315](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40084693315), [40085105981](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40085105981), [40085828452](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40085828452), [40086486432](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40086486432), [40087075078](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40087075078), [40087870160](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40087870160), [40088540093](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40088540093), [40089176680](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40089176680), [40089783935](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40089783935), [40090459054](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40090459054): at 17 shards they predicted 346 to 353 s against a measured slowest `Run tests` step of 299 to 378 s, 8 of 10 within 15 %; on median durations the same groups predict 331 to 338 s, all 10 within 15 %.

## Grouped test files in the unit shard planner

The unit shard planner, `assign_nodes` in `tests/shards.py`, places the measured tests of one test file that carries an `xdist_group` mark on one shard, as one unit, and charges their summed time to that shard. Inside the shard, the group's tests run on one worker in collection order. Every other test is still placed on its own by its stored duration.

A group's later tests reuse what its first test built: a module scoped fixture, a cached build or a warmed import. Split across shards, each shard builds it again; reordered by duration, a later test can run before the test that builds what it needs. The remote control mutation baseline file is the case that needed it: it runs as two tests in the `remote_control_mutation` group, one that collects the statistics baseline and one that feeds it to mutant grading, so the costly baseline is built once and stays under the one minute test watchdog.

The same planner serves every sharded unit run:

| Caller | Runs on | What it plans |
|---|---|---|
| `--shard N/M` collection, `_shard_files` and `pytest_collection_modifyitems` in `tests/conftest.py` | Each `unit (<python>, <shard>)` job, with `--dist loadgroup` and one worker per usable CPU (`scripts.ci_cpu_quota`), capped on merge groups at the CPU request rounded up; a merge group shard plans with that capped count, every other sharded run with four | Which test files the shard collects and which collected tests it keeps |
| `tests.queue_shards` | The merge group `split` job | The predicted slowest shard used for [queue shard sizing](#queue-shard-sizing) |

### How a grouped file is placed

1. `grouped_files` parses every test file and records the files that call `xdist_group` anywhere, as a module `pytestmark` or on a single test. The value is the group name, or the sorted names joined by `_` when a file names several. The planner treats every test in such a file as part of its group, marked or not.
2. `assign_nodes` computes an even shard share: the total stored duration of every test it plans, divided by the shard count.
3. A grouped file whose summed duration is at or under that share becomes one unit holding all its measured tests in stored order. A grouped file over the share is split test by test, since no shard can hold it; each of its tests still counts against its shard's group load.
4. Units are placed slowest first on the shard whose predicted time grows least. A shard's predicted time is the largest of its summed time over the workers, its heaviest group, and the receiving group's load plus the new unit, plus the source size cost of each file it collects for the first time. A grouped unit therefore adds its whole summed time to the group load of one shard, which models the one worker that `--dist loadgroup` gives the group.
5. Files in `FIRST_SHARD_FILES` (today `tests/routing/test_codex_api.py`) are left out of the plan and always run on shard 1.

Inside each worker, `slowest_first` orders the collected tests slowest first, with tests under 0.1 s after them in collection order. Every test of a group takes the group's slowest duration, and the sort is stable, so the group keeps collection order at the place of its slowest test. xdist appends `@<group>` to a grouped test id; the planner strips it before reading stored durations, including ids whose parameters hold an `@`.

Tests with no stored duration follow their file. A test id the plan does not name goes to a shard that already holds measured tests of its file, chosen by a CRC32 of the test id; a grouped file kept whole has exactly one such shard, so its new tests join it. A test file with no measured test at all is collected by every shard and each of its tests is hashed across all shards, so a new grouped file can split until the next gate run records its durations. Since the split job prices every collected test before planning (see [stored duration coverage](#stored-duration-coverage)), this fallback only catches a test id missing from the split job's `.test_durations`.

### Grouped file example

The planner contract test `test_one_files_xdist_group_stays_on_one_shard_with_its_summed_time` in `tests/test_shards.py` pins the behaviour with two shards and four workers:

```python
durations = {
    "tests/test_g.py::test_builds": 5.0,
    "tests/test_g.py::test_reuses": 30.0,
    "tests/test_a.py::test_x": 20.0,
    "tests/test_b.py::test_y": 20.0,
}
assign_nodes(durations, 2, {"tests/test_g.py": "g"}, 4)
# [["tests/test_g.py::test_builds", "tests/test_g.py::test_reuses"],
#  ["tests/test_a.py::test_x", "tests/test_b.py::test_y"]]
```

The share is 37.5 s, so the 35 s group stays whole on one shard in collection order and the two 20 s tests share the other. Before the change the planner placed each test alone by duration and put the 30 s `test_reuses` on one shard and the 5 s `test_builds` on the other. `test_a_grouped_file_longer_than_an_even_shard_share_still_splits` pins the cap: four 30 s tests of one group on two shards have a 60 s share against a 120 s file, so they split two and two.

### Grouped file configuration

The planner has no setting of its own. Its inputs are:

| Input | Where it comes from |
|---|---|
| Group membership | Any `pytest.mark.xdist_group(...)` call in a test file, read from source with `ast` |
| Stored durations | `.test_durations` at the repository root, which each unit job rewrites from the latest dev durations of its Python version (`tests.dev_durations.adopt`: the shared file overlaid with `.test_durations-<version>`) when a dev durations cache exists |
| Shard count | `--shard N/M`: 20 for the 3.12 unit job, or the queue plan's `total` on merge groups |
| Workers | `scripts.ci_cpu_quota.request_workers`, the queue runner's CPU request rounded up (2 for 1850 millicores), in `tests/queue_shards.py` and in `tests/conftest.py` for a shard of a queue plan (`QUEUE_SHARDS` set); 4 for every other sharded run and for a plan without a CPU request (`WORKERS`) |
| Source size cost | `SECONDS_PER_SOURCE_BYTE` in `scripts/shard_sizing.py` |

To keep a set of tests together, put them in one file with one group:

```python
import pytest

pytestmark = pytest.mark.xdist_group("remote_control_mutation")
```

Keep the mark off test modules on the store double; the [suite speed checks](#suite-speed-checks-on-pull-requests) refuse it there. Files in different modules that share a group name are separate units: the planner may place them on different shards, and on one shard their times add to the same group load.

### Checking a grouped file placement

The planner is plain Python and runs without pytest. From a checkout, this prints the even share and the shard of every test in one grouped file, the same way the 3.12 unit jobs plan it:

```bash
python - tests/test_remote_control_mutation_baseline.py <<'EOF'
import json, sys
from pathlib import Path
from scripts.shard_sizing import FIRST_SHARD_FILES, source_sizes
from tests.shards import assign_nodes, discover_test_files, grouped_files

root, target, shards = Path("."), sys.argv[1], 20
durations = {**json.loads((root / ".test_durations").read_text()), **json.loads((root / ".test_durations-3.12").read_text())}
files = [p for p in discover_test_files(root) if p not in FIRST_SHARD_FILES]
measured = {n: s for n, s in durations.items() if n.split("::", 1)[0] in files}
parts = assign_nodes(measured, shards, grouped_files(root, files), 4, sizes=source_sizes(root, files))
print(f"share {sum(measured.values()) / shards:.1f}s")
for i, part in enumerate(parts, 1):
    for node in part:
        if node.startswith(target + "::"):
            print(i, f"{measured[node]:.1f}s", node)
EOF
```

On `dev` at `eef49b2f30` this reported a 280.4 s share over 5607.4 s of stored 3.12 time, 17 grouped files, 10 of them with stored durations, the largest 41.7 s (`tests/inbox/test_channel_server.py`), and no grouped file on more than one shard. The remote control mutation file sat whole on shard 2 at 40.0 s. Its stored id still named the single test that existed before the split, so its two current tests are unmeasured and follow it there.

To see what a CI shard ran, read the `unit (3.12, <shard>)` job log: the Run tests step prints each test id with `-v`, and every grouped test id ends in `@<group>`.

### Troubleshooting grouped files

| Symptom | Cause | Fix |
|---|---|---|
| Tests of one group appear in two unit shard logs | The file's summed duration is over the even shard share, or none of its tests has a stored duration yet | Compare the file's stored total with the share using the command above; a new file settles after the next gate run stores its durations |
| A group's later test fails because what its first test builds is missing | The tests sit in different files, or the group was split over the share | Move the tests into one file with one group, and keep the file under the share by moving unrelated tests out |
| One shard runs long while carrying a grouped file | The group runs on one worker, so its summed time is that shard's floor | Split the file's work so that it reuses less, or move tests that need no shared state out of the file |
| `shard-check` reports a test run more than once or not at all | A change to the planner's placement or fallback rules broke the exactly once rule | Read `tests/test_shards.py` and the shard check log; the planner returns every planned test exactly once |

### Delivery evidence

Delivered by pull request [5032](https://github.com/the-cloud-clockwork/agentihooks/pull/5032) for issue [5031](https://github.com/the-cloud-clockwork/agentihooks/issues/5031), after pull request [4909](https://github.com/the-cloud-clockwork/agentihooks/pull/4909) split the remote control mutation baseline test into two tests of one group and made `slowest_first` keep a group in collection order. Red: Tests run [39353180256](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39353180256), test only, failed the new contract test on both Python versions. Run [39353833681](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39353833681), on a first fix that kept every grouped file whole, failed the queue sizing tests and the exactly once shard test, which the share cap fixed. Green: Tests run [39355391107](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39355391107), with every unit shard and `shard-check` passing.

Shard balance before the change, read on the first dev push Tests run after 4909 merged, [39338932046](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39338932046), with all unit shards green: on Python 3.11, shard 1 took 184 s against 174 to 294 s for the other eleven, median 187 s; on Python 3.12, 390 s against 358 to 530 s, median 388 s. Shard 1, which held the remote control pair then, was not an outlier. The change targets placement, not shard wall time, and no matching after window on the same twelve shard layout exists: Python 3.11 left CI and the 3.12 unit job moved to 20 shards later.

## Stored duration coverage

Every test the unit shard planner sees has a stored duration. Two writers fill the gaps with the median of the map they write, so a test that no run has timed yet is priced at a typical test's cost. Before this, the planner left such a test out of `assign_nodes` and placed it by the CRC32 fallback without weighing it.

| Writer | Runs in | Fills |
|---|---|---|
| `tests.refresh_durations` | The `Refresh measured durations` step of the gate run's refresh job: `python -m tests.refresh_durations --samples ~/durations-samples --ci-run "$GITHUB_RUN_ID" --ci 5` | Each map it writes (`.test_durations` and `.test_durations-<version>`) gets every collected test it lacks, priced at that map's own median. The maps go out as the `durations-merged` artifact and the `durations-merged-<sha>` cache |
| `tests.dev_durations` | The split job's `Adopt latest dev durations` step | After choosing which durations to use, every collected test still missing from `.test_durations` gets the median of that file. The completed file goes out as the `split-<version>` artifact, and the unit shards plan from it |

### How a push picks and completes its durations

1. The split job collects the head's tests (`tests.duration_coverage.collected_tests`), or reads `collected.json` from the selection on pull request and merge group events.
2. `_choose` in `tests.dev_durations` takes the restored dev cache (`.test_durations` overlaid with `.test_durations-<version>`). `validate_coverage` refuses a map that lacks more than one collected test in ten; the step then prints `Refusing the restored dev durations: <n> of <m> tests have no stored duration` and tries the committed `.test_durations-<version>`, then `.test_durations`. When neither file covers nine tests in ten, every collected test without a committed duration is priced at the committed median and the step warns `Splitting tests without a committed duration evenly`.
3. `main` fills each collected test that the chosen map lacks with the median of that map, rewrites `.test_durations`, and writes its sha256 to `durations.sha256`.
4. Each `unit (3.12, <shard>)` job downloads `split-3.12`, and `_shard_files` in `tests/conftest.py` passes every collected test to `assign_nodes` with its stored or median price.

On the gate run's refresh the same one in ten check runs first, and the step fails with `::error::refresh durations: <n> of <m> tests have no stored duration` when a written map would lack more than that. When the run's own shard samples are incomplete, the line ends `; run <id> kept no samples from durations-3.12-<shard>`. A run that reused every test uploads only empty samples; the stored history then gives the durations. A run that uploaded no sample file is refused. Within that limit the fill gives a new test the median until a later gate run times it; `ci_medians` then replaces the estimate with a measured value.

The median is small. On the dev push Tests run [39992377126](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39992377126) at `94dcb486bf`, each `durations-merged` map held 43558 tests; the median was 0.0529 s in `.test_durations` and `.test_durations-3.12`.

### Measured effect

The Doctor measured both numbers over ten completed, non cancelled dev push Tests runs on each side of the fix (ledger tasks t553 and t618), from the run artifacts:

- **Unknown duration share**: collected tests in `collected-3.12` that the `.test_durations` in `split-3.12` does not name, over all collected tests.
- **Shard spread**: the slowest Python 3.12 unit shard's `elapsed.json` seconds minus the median shard's, per run, then the median over the ten runs.

| Window | Runs | Shards | Unknown share | Spread median (range) | Slowest shard median | Median shard median |
|---|---|---|---|---|---|---|
| Before: 20 October, 17:12 to 19:40 UTC, ending run [39485406636](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39485406636) | 10 | 12 | 274 of 398884 (0.069%) | 27.25 s (5 to 58) | 325 s | 294.25 s |
| After: 21 October, 00:38 to 03:41 UTC, runs [39522581705](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39522581705) to [39539929506](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39539929506) | 10 | 20 | 0 of 403194 (0%) | 19.0 s (6.5 to 36) | 214.5 s | 195.5 s |

The after window starts with the first dev push Tests run created after the fix was applied, at 00:22 UTC on 21 October. Nine runs before and five after ended in failure; their shards still wrote `elapsed.json`, so they count.

Read the spread with the shard count beside it. Pull request [5342](https://github.com/the-cloud-clockwork/agentihooks/pull/5342) moved the 3.12 unit job from 12 to 20 shards at 21:46 UTC on 20 October, between the two windows, and every shard got shorter. Measured against the median shard, the spread did not change: 9.6% before and 9.9% after (the median of each run's spread over its median shard). The unknown share is the number the fix moved. Each `durations-merged` per version map covered every collected test in both windows; the 274 gaps before the fix were tests that the map the split job adopted did not name yet.

### Measuring a window

This reads the two numbers for any gate run whose artifacts are still kept: `split-<version>` for 7 days, `collected-<version>` and the shard `durations-*` artifacts for 14. It downloads through `gh api`, so it also works with a `gh` that has no `run download --pattern`:

```bash
cat > coverage_spread.py <<'EOF'
import io, json, re, statistics, subprocess, sys, zipfile

REPO = "repos/the-cloud-clockwork/agentihooks"

def api(path):
    return subprocess.run(["gh", "api", path], check=True, capture_output=True).stdout

def member(archive, suffix):
    return json.loads(archive.read(next(n for n in archive.namelist() if n.endswith(suffix))))

for run in sys.argv[1:]:
    artifacts = json.loads(api(f"{REPO}/actions/runs/{run}/artifacts?per_page=100"))["artifacts"]
    wanted = {a["name"]: a for a in artifacts if re.fullmatch(r"collected-3\.12|split-3\.12|durations-3\.12-\d+", a["name"])}
    files = {name: zipfile.ZipFile(io.BytesIO(api(f"{REPO}/actions/artifacts/{a['id']}/zip"))) for name, a in wanted.items()}
    collected = member(files["collected-3.12"], "collected.json")
    planned = member(files["split-3.12"], ".test_durations")
    elapsed = [member(f, "elapsed.json")["seconds"] for name, f in files.items() if name.startswith("durations-")]
    missing = sum(node not in planned for node in collected)
    median = statistics.median(elapsed)
    print(run, f"missing {missing}/{len(collected)}", f"shards {len(elapsed)}",
          f"slowest {max(elapsed)}", f"median {median}", f"spread {max(elapsed) - median}")
EOF
runs=$(gh api 'repos/the-cloud-clockwork/agentihooks/actions/workflows/test.yml/runs?branch=dev&event=workflow_dispatch&status=completed&per_page=100' \
  --jq '[.workflow_runs[] | select(.conclusion != "cancelled" and .conclusion != "skipped")][:10][].id')
python coverage_spread.py $runs
```

Run on two runs of the after window it printed:

```text
39539929506 missing 0/40380 shards 20 slowest 203 median 191.0 spread 12.0
39522581705 missing 0/40250 shards 20 slowest 251 median 215.0 spread 36.0
```

Take the median of the `spread` column over the ten runs, and divide the total `missing` by the total collected. A run without a `split-3.12` artifact (a run that reused a queue split, or one past its retention) stops the script with `KeyError: 'split-3.12'`; leave that run out of the window and take the next one.

### Troubleshooting stored durations

| Symptom | Cause | Fix |
|---|---|---|
| The refresh job fails with `::error::refresh durations: <n> of <m> tests have no stored duration` | A written map lacks more than one collected test in ten | Read the rest of the line: `kept no samples from` names the shards whose `durations-3.12-<shard>` artifacts the run lost, which leaves their tests unmeasured |
| The split step prints `Refusing the restored dev durations` | The dev cache predates more than a tenth of the suite, for example after a large test move | The committed durations are used instead; the next green gate run's refresh restores the cache |
| `Splitting tests without a committed duration evenly` | Neither the cache nor a committed file covers nine tests in ten | Tests without a committed duration are planned at the committed median for this run; the next green gate run's refresh restores the cache |
| A new slow test makes one shard run long | It was planned at the median until a gate run timed it | Wait for the next gate run's refresh, or check that the test's file appears in that run's `durations-3.12-*` artifacts |
| The measuring script reports missing tests after the fix | The split job did not run `tests.dev_durations` for this run, or read another collection | Read the `Adopt latest dev durations` step log of the split job and compare its `collected.json` with the shards' |

### Delivery evidence

Delivered by pull request [5358](https://github.com/the-cloud-clockwork/agentihooks/pull/5358) for issue [5354](https://github.com/the-cloud-clockwork/agentihooks/issues/5354). Red: refresh proof [39489162638](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39489162638) left out a collected test, and planner proof [39489803250](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39489803250) failed both cache paths. Green: [39490102685](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39490102685) passed all 181 focused checks. `test_refresh_records_every_collected_test_with_a_measured_default` in `tests/test_refresh_durations_errors.py` and `test_planner_prices_every_new_case_from_the_measured_median` in `tests/test_dev_durations.py` pin the two writers.

## Lost unit shard rerun

A merge group unit shard that loses its runner gets one recovery inside the same Tests run. The early `Gate — Required` verifies the planned originals and their replacements before the queue can merge.

| Workflow job key | Actions job name on `merge_group` | Role |
|---|---|---|
| `queue-fail-fast` | `Gate — Required` | Early required check; runs `scripts.ci_gate_queue` from the merge group's base revision |
| `unit-lost` | `unit-lost` | Classifies failed or cancelled originals after the `unit` matrix finishes |
| `unit-rerun` | `unit rerun (<python>, <shard>)` | Runs each lost leg once using the original unit steps and queue plan |
| `gate-required` | `Queue gate summary` | Later dependency summary; it does not own the required check name on this event |

1. The early verifier reads this attempt's jobs with the App token. An original `unit (3.12, <shard>)` must succeed or end `failure` or `cancelled` with a log classified as runner loss. A nonzero process exit proving a real failure, without a runner loss signature, rejects the original; a timed out original also rejects it. Missing logs alone do not prove a test failure. [The shared runner loss reader](#the-shared-runner-loss-reader) gives the full rule.
2. `unit-lost` runs `Name the unit shards that lost their runner`, invoking `python3 -m scripts.ci_unit_rerun` against the attempt's jobs and the queue plan. A real failure, timed out original or lost leg outside that plan fails classification.
3. `unit rerun (3.12, <shard>)` replaces each lost original once and overwrites its durations, flake and coverage artifacts. `shard-check (3.12)` grades completeness using the recovered results.
4. With no lost originals, `unit-lost` and the unexpanded `unit rerun` matrix must be skipped. With lost originals, classification and every matching recovery must succeed. Duplicate, unplanned or extra recovery jobs reject the run; an incomplete inventory waits rather than passing. A failed recovery, including a second runner loss, rejects it. Queue retry refuses a failed `unit rerun` with `failed again on its in-run rerun`.

The early verifier also waits for the other required queue jobs, including `shard-check (3.12)`, `test-count` and `collect`, and verifies that jobs outside the queue set are skipped. Passing the unit matrix alone cannot make the required check green.

## Lost fail fast watcher

The workflow key remains `queue-fail-fast`, but its merge group Actions name is now `Gate — Required`. It starts after queue planning and holds a light runner while `Verify every queue gate while the units finish` runs `python3 -m scripts.ci_gate_queue`. The verifier waits only for the required queue jobs and the planned unit shards, so a red check outside them never holds a green group. It checks the queue ref and this attempt's job inventory every five seconds, with a forty minute verification deadline. It checks the ref again before accepting a complete inventory.

This job now owns the required status. A lost or cancelled early gate cannot authorize a merge even if every unit passed. The later `Queue gate summary` still permits a failed or cancelled watcher with an empty `failed` output when its graded dependencies passed; that summary does not replace a successful `Gate — Required` check.

A pull request cannot rewrite either job's name or the summary's needs: `Gate — Protected` pins both names and checks the needs against the reviewed inventory, which also admits the announced needs, as [Protected grading of the early gate pair](#protected-grading-of-the-early-gate-pair) describes.

### What the watcher reports

A successful verification returns without a success message and skips `Cancel a rejected queue run`. A verifier error writes `failed=queue verification`, exits nonzero and runs that cancel step. Read the verifier's error for the cause; the output no longer names a failed shard.

| Verifier output | Meaning and action |
|---|---|
| `Original shard did not pass: unit (3.12, <shard>)` | The original did not pass and was not accepted as a recoverable runner loss. Read that shard's logs |
| `Unexpected queue result: <job>` | A completed job has the wrong conclusion. Check the named job, including classification and recovery jobs |
| `Unplanned original shard`, `Unplanned recovery shard` or `Duplicate queue job` | The observed inventory disagrees with the queue plan. Inspect the plan and all job names |
| `::error::queue group is no longer current` | The queue ref no longer matches the run's commit. This verifier rejects the stale group; it does not write the old queue rebuild record |
| `Queue verification timed out before every expected job completed` | The forty minute verification deadline expired. Find the missing or unfinished jobs |

The old `Watch for the first failed graded job` step, fifteen second poll, ten read fallback and `<job> failed, so Gate Required cannot pass; cancelling this queue run.` line describe the replaced watcher. They are not the current early gate's output.

### The shared runner loss reader

`scripts.ci_queue_fail_fast` is no longer a job step. Since [pull request 7136](https://github.com/the-cloud-clockwork/agentihooks/pull/7136) it keeps `logged_loss`, which the early verifier and the rerun classifier share, plus two names that the module and the tests use:

| Name | Use |
|---|---|
| `SELF` | The workflow job key `queue-fail-fast`. Contract tests pin `scripts.ci_reuse.WATCHER` and the tiers workflow to it |
| `EXITED` | The pattern `##[error]Process completed with exit code <1 to 127>.` or a `##[error]` step timeout line, used only inside `logged_loss` |
| `logged_loss(repo, job, seen)` | Answers whether a failed or cancelled job lost its runner |

`scripts.ci_gate_queue` calls `logged_loss` on every poll for each completed original unit shard that concluded `failure` or `cancelled`; a `timed_out` original is rejected before any read. `scripts.ci_unit_rerun` calls it in `unit-lost` for each `failure` or `cancelled` unit shard, never for a `timed_out` one. Each caller passes one `seen` dictionary for its whole run.

`logged_loss` reads the job's log and keeps only `##[error]` lines and pytest result lines. The job lost its runner when that text carries a runner loss signature with no failed pytest result and no step timeout. It also lost its runner when the text carries no failed pytest result and no `EXITED` line. The runner loss signatures are `The runner has received a shutdown signal`, `lost communication with the server`, `The job was not acquired by Runner` and `The job log could not be read`. Exit codes 128 and above, such as 137 or 143 from a killed process, prove nothing alone.

| Log read | Annotations read | Answer | Cached in `seen` |
|---|---|---|---|
| succeeds | not read | the rule above on the log lines | yes, so the log is read once per job |
| fails | succeeds | the same rule on the annotations, with the exit line matched anywhere in a message | no, read again on the next poll |
| fails | fails | lost | no |

A lost answer is not a pass: the verifier still requires a successful `unit rerun` for that shard, as [Lost unit shard rerun](#lost-unit-shard-rerun) describes. The module's old `failed`, `settled`, `verdict` and `main` are gone and it has no `__main__` block, so `python -m scripts.ci_queue_fail_fast` judges nothing and no workflow calls it. List the callers that remain:

```bash
git grep -n "ci_queue_fail_fast" -- '*.py' .github
```

The expected output is the `logged_loss` imports in `scripts/ci_gate_queue.py` and `scripts/ci_unit_rerun.py`, the module import in `tests/test_ci_queue_fail_fast.py`, the `SELF` import in `tests/contracts/ci_tiers/test_workflow.py`, and the module import, `ci_queue_fail_fast.SELF` comparison and `SELF` import in `tests/test_ci_reuse.py`. A hit under `.github` means a workflow runs the removed entry point again.

### Checking a watcher run

List the early gate, recovery and later summary jobs, including jobs beyond the first page:

```bash
R=repos/the-cloud-clockwork/agentihooks
RUN=<merge group Tests run id>
gh api --paginate "$R/actions/runs/$RUN/jobs?per_page=100" \
  --jq '.jobs[] | select(.name == "Gate — Required" or .name == "Queue gate summary" or .name == "unit-lost" or (.name | startswith("unit rerun ("))) | [.id, .name, .conclusion, .started_at, .completed_at] | @tsv'
```

Set `JOB` to the returned `Gate — Required` id. Inspect its steps, annotations and error output:

```bash
JOB=<early Gate Required job id>
gh api "$R/actions/jobs/$JOB" --jq '.steps[] | [.name, .conclusion] | @tsv'
gh api "$R/check-runs/$JOB/annotations" --jq '.[].message'
gh api --allow-escape-sequences "$R/actions/jobs/$JOB/logs" \
  | grep -E 'Original shard|Unexpected queue result|Unplanned|Duplicate queue job|no longer current|Queue verification timed out|Process completed|cancel workflow'
```

The API step conclusions distinguish a silent successful verification from a failed or interrupted verifier. A lost runner can leave the annotation `The self-hosted runner lost communication with the server.` without a verifier error.

### Troubleshooting

| Symptom | Action |
|---|---|
| Early `Gate — Required` lost its runner or was cancelled, later summary passed | Inspect the early gate's annotation and the queue state. A green summary cannot satisfy the required context |
| Verifier failed, cancel step succeeded and the run ended `cancelled` | Read the verifier error and the named shard or job; cancellation does not mean the run had no failing check |
| Units passed but the early gate still runs | Check `shard-check`, `test-count`, `collect`, classification, recovery and required skips. The verifier waits for the complete inventory |
| Gate reports a stale queue group | Inspect the queue ref and entry state; this run can no longer merge |

### Evidence read from merge group runs

In [run 40184270168](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40184270168) on 25 October, `Gate — Required` job `121142017118` ran `Verify every queue gate while the units finish` from 10:21:09 to 10:26:16 UTC and succeeded without a success log line. `Cancel a rejected queue run` was skipped, both recovery jobs were skipped, and `Queue gate summary` succeeded. This confirms the current names and normal path; it is not a live lost runner recovery proof.

In the planted failure [run 40180532352](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40180532352), `Gate — Required` job `121130720995` printed:

```text
2026-10-25T09:29:22.6766330Z ValueError: Original shard did not pass: unit (3.12, 14)
2026-10-25T09:29:22.6814915Z ##[error]Process completed with exit code 1.
2026-10-25T09:29:23.7527220Z ✓ Request to cancel workflow 40180532352 submitted.
```

The verifier step failed, `Cancel a rejected queue run` succeeded, the early gate ended `cancelled`, and `Queue gate summary` failed. Read a cancelled run's failed steps before treating it as a runner outage.

### Cancelled watcher after the gate change: 19 October 2026

[Issue 5456](https://github.com/the-cloud-clockwork/agentihooks/issues/5456) investigated [run 39342371515](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39342371515), created at 23:34:06 UTC after the watcher gate change tracked in [issue 4812](https://github.com/the-cloud-clockwork/agentihooks/issues/4812). The cancelled watcher had reported a stale queue group before cancelling its own run. The gate rejected that reported failure as designed.

The job names below are historical: `queue-fail-fast` was the watcher and `Gate — Required` was the later dependency gate. In the current workflow, the early verifier owns `Gate — Required` and the later job is `Queue gate summary`, as described above.

| Evidence | Observed result |
|---|---|
| Watcher job `118366748470`, runner `anton-oss-light-cpwxt-runner-8wszp` | Job concluded `cancelled`, but both `Watch for the first failed graded job` and `Cancel this queue run so the queue drops the entry` succeeded |
| Watcher log at 23:47:55 UTC | Recorded `queue-rebuild-39342371515-1`, reported `queue group is no longer current`, and submitted cancellation at 23:47:56 UTC |
| Watcher annotations | Named `@tcc-main-ci[bot]` as the cancelling actor; no lost communication annotation appeared |
| Gate job `118371386861`, `Require every gate to succeed` | Its `NEEDS` contained `queue-fail-fast.result = cancelled` and a nonempty `queue-fail-fast.outputs.failed` containing the stale group report; the predicate returned `false` |
| Entry ahead: [run 39342004261](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39342004261) for pull request 4917 | `unit (3.12, 3)` failed at 23:46:04 UTC; the pull request left the queue at 23:47:48 UTC. The investigation identifies its removal reason as `failed_checks` |
| Replacement group for pull request 4960 | [Run 39343768001](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39343768001) succeeded; [pull request 4960](https://github.com/the-cloud-clockwork/agentihooks/pull/4960) merged at 00:04:41 UTC on 20 October |

The investigated group's base was the head of the group ahead. Removing that failed entry required rebuilding the dependent group. The watcher's thirteen minute lifetime and `cancelled` conclusion did not establish runner loss. Its successful cancel step, explicit stale group report and the gate's nonempty failure output explain the red result.

The historical gate accepted a watcher conclusion of `success`, `failure` or `cancelled` only when `outputs.failed` was empty and the graded dependencies passed. Allowing an interrupted watcher did not allow it to report a failure and still pass. The current later summary retains that empty output condition; it cannot replace today's early required verifier.

#### Read the historical evidence

These commands require authenticated GitHub CLI access to Actions logs and check annotations. They only read repository data. List all jobs first, because the watcher and gate names changed after this incident:

```bash
R=repos/the-cloud-clockwork/agentihooks
RUN=39342371515
gh api --paginate "$R/actions/runs/$RUN/jobs?per_page=100" \
  --jq '.jobs[] | select(.name == "queue-fail-fast" or .name == "Gate — Required" or .name == "Queue gate summary") | [.id, .name, .conclusion, .runner_name] | @tsv'
gh api "$R/check-runs/118366748470/annotations" --jq '.[].message'
gh api --allow-escape-sequences "$R/actions/jobs/118366748470/logs" \
  | grep -E 'queue-rebuild|no longer current|Request to cancel'
gh api --allow-escape-sequences "$R/actions/jobs/118371386861/logs" \
  | grep -A8 -B3 -E '"queue-fail-fast"|Every gate required'
```

Correlate a stale group report with the entry ahead and the replacement run:

```bash
gh api --paginate "$R/actions/runs/39342004261/jobs?per_page=100" \
  --jq '.jobs[] | select(.name == "unit (3.12, 3)") | {name, conclusion, completed_at}'
gh api --paginate "$R/issues/4917/timeline?per_page=100" \
  --jq '.[] | select(.event == "removed_from_merge_queue") | {event, created_at}'
gh api "$R/actions/runs/39343768001" --jq '{conclusion, created_at, updated_at}'
gh api "$R/pulls/4960" --jq '{merged, merged_at}'
```

The timeline endpoint confirms removal times; it need not expose the removal reason. Use the dated investigation for that reason rather than deriving it from cancellation alone.

For a new suspected runner outage, also preserve the runner Pod's events while they remain available. Set the namespace to the runner's actual namespace and the Pod to the name returned by the jobs API:

```bash
RUNNER_NAMESPACE='<runner namespace>'
RUNNER_POD='<runner pod name>'
kubectl get pod "$RUNNER_POD" -n "$RUNNER_NAMESPACE" -o wide
kubectl get events -n "$RUNNER_NAMESPACE" \
  --field-selector "involvedObject.kind=Pod,involvedObject.name=$RUNNER_POD" \
  --sort-by=.metadata.creationTimestamp
```

No retained runner Pod events are included in the source investigation. Missing events after retention or Pod deletion cannot prove a healthy runner or a runner loss; this diagnosis rests on the job, gate and queue evidence.

#### Configuration and remaining evidence gaps

The watcher output and gate predicate are committed CI workflow behavior, with no operator environment switch to forgive a reported failure. Change them through a reviewed workflow change. To reproduce the historical configuration, read the workflow at the investigated run's commit:

```bash
gh api "$R/contents/.github/workflows/test.yml?ref=b9a1dba09ae702b67f0372a7f9a274342d728843" \
  --jq '.content' | base64 --decode
```

Issue 5456 also records two diagnostic gaps: the rebuild cause reader reported `unknown` because it missed the removed entry ahead, and the watcher drop counter classified by job names without excluding reported rebuilds. These are the investigation's filed findings, not evidence of a gate fix delivered by that task. An `unknown` rebuild cause requires queue history correlation; a watcher-only drop count requires checking the failure output before classifying it as runner loss.

## Protected grading of the early gate pair

`Gate — Protected` (`.github/workflows/gate-protected.yml`) grades every pull request into `dev` with the base branch's own `scripts.gate_protected`. It checks out the base branch, fetches the head only as git data, and runs `python -m scripts.gate_protected --head "$HEAD_SHA"` followed by `python -m scripts.ci_tests_start` in one step. It posts that step's outcome as the `Gate — Required` commit status on the head. The `dev` rules require no check (see `.github/rulesets/README.md`), so the status reports a refused head and does not block a direct push. Part of that grade covers the early queue gate pair described in [Lost unit shard rerun](#lost-unit-shard-rerun) and [Lost fail fast watcher](#lost-fail-fast-watcher). The grader pins the names of both jobs, then checks the required gate's needs against the reviewed inventory. A head therefore cannot change what the required gate depends on by rewriting the job names. [Pull request 11446](https://github.com/the-cloud-clockwork/agentihooks/pull/11446) delivered the name pin.

### The pinned names

`.github/workflows/test.yml` writes both names as expressions, so each job carries one name on `merge_group` and another on every other event:

{% raw %}
| Job key | `name:` in `test.yml` | Constant in `scripts.ci_gate_queue` | Name on `merge_group` | Name on other events |
|---|---|---|---|---|
| `queue-fail-fast` | <code>${{ github.event_name == 'merge_group' && 'Gate — Required' &#124;&#124; 'queue-fail-fast' }}</code> | `GATE_NAME` | `Gate — Required` | `queue-fail-fast` |
| `gate-required` | <code>${{ github.event_name == 'merge_group' && 'Queue gate summary' &#124;&#124; 'Gate — Required' }}</code> | `SUMMARY_NAME` | `Queue gate summary` | `Gate — Required` |
{% endraw %}

`gate_protected.grade` first runs `_pinned_names`. For every base workflow job whose `name` equals `GATE_NAME` or `SUMMARY_NAME`, the head job with the same workflow file and job key must carry the same `name` string, character for character. Each job that differs adds one problem:

```text
The head changes or removes the reviewed name of test.yml/<job key>; the protected branch pins it.
```

A plain text name, an edited expression, a renamed job key, a deleted job and a deleted workflow file all count as a change. The pin reads the head as written, before normalization. It pins the base's own names, so a base that writes neither expression pins nothing. A pull request that renames either job is refused even when it also changes the constants, because the base's grader does the pinning.

### The queue needs inventory check

After the pin, `scripts.ci_gate_queue.normalize` checks the early gate in each workflow of the base and of the head. It selects a workflow by the expression form: a job whose name contains `Gate — Required` without being exactly `Gate — Required`. It does not check a workflow with no such job. In a selected workflow:

| Check | Refusal |
|---|---|
| Exactly two jobs carry the expression form, `gate-required` is named `SUMMARY_NAME`, and `queue-fail-fast` equals `scripts.ci_gate_queue.watcher` rendered with `gate-required`'s `runs-on`, with or without `deferred=True` | `The early queue gate must use the exact reviewed context pair and verifier` |
| The `reuse` job's `if` is `github.event_name != 'merge_group' && github.event_name != 'pull_request'` | `The early queue gate requires the existing whole queue reuse exclusion` |
| `gate-required`'s `needs`, ignoring `lab-verdict`, equal the reviewed inventory, the reviewed inventory plus `ANNOUNCED`, or that plus `SPLIT` | `The early queue gate must preserve the reviewed graded inventory` |

The reviewed inventory joins `REQUIRED`, `SKIPPED` and four unit and watcher jobs:

| Set | Jobs |
|---|---|
| `REQUIRED` | `select`, `split`, `test-count`, `shard-check` |
| `SKIPPED` | `unit-selected`, `coverage-ratchet`, `lint`, `docs`, `sonar`, `mutation-plan`, `mutation-stats`, `mutation`, `swarm-image`, `worker-image`, `brain-smoke`, `writer-lock`, `install-smoke`, `kind-due`, `helm-kind`, `semgrep`, `ledger-load`, `stage-budget`, `reuse`, `dep-manifest` |
| Unit and watcher jobs | `unit`, `unit-lost`, `unit-rerun`, `queue-fail-fast` |
| `ANNOUNCED` | `install-smoke`, `dep-manifest`, `type-gate` |
| `SPLIT` | `collect`, `lint-actions` |
| `LAB_VERDICT` | `lab-verdict`, ignored in the comparison |

The comparison is between sets, so need order does not matter, and a missing need is refused like an added one. `install-smoke` and `dep-manifest` already belong to the inventory, so `type-gate` is the one need that `ANNOUNCED` adds. `dev`'s `gate-required` already lists `type-gate` and grades green only because `ANNOUNCED` admits it.

`SPLIT` names the two jobs split out of `test-count` and `lint`: `collect`, which holds the early collection and the test plan, and `lint-actions`, which holds the lint steps only Actions can run. The needs are accepted with both or with neither, never with one, and the protected grader refuses a head that names one of them whatever its steps. A head whose needs name both must also render its aggregation with `scripts.ci_reuse.split_required`, which requires both jobs to succeed on pull requests, `collect` to succeed and `lint-actions` to be skipped on merge groups, and lets both be skipped on a `dev` push. `split_required` raises unless the aggregation holds the pull request, merge group and `dev` push job lists once each, so a rendering without those lists has no split form and is refused for such a head.

When every check passes, `normalize` renames the pair to plain `Gate — Required` and `queue-fail-fast` in its copy, so the rest of the grade sees one job named `Gate — Required`. A refusal from `normalize` ends the grade: the result is the pin problems followed by that refusal.

### Why the names are pinned

Before pull request 11446, `grade` started with `normalize`. If a head wrote both names as plain text, its workflow had no expression-named job, so `normalize` skipped it and never compared `gate-required`'s needs with the reviewed inventory. The normalized base carried the same plain names, and the rest of the grade did not compare the needs list. A head could therefore add any job to the required gate's needs and still grade green. The red [Tests run 43792558997](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/43792558997) on the pull request's tests only commit showed the old grader accepting such a head. The pin now refuses plain names, so a head passes only with the expression names, and with them `normalize` always runs the inventory check.

### Examples

These results come from calling `gate_protected.grade` against the `dev` workflows, with each head changed only as listed:

| Head | Problems returned |
|---|---|
| Unchanged | none |
| Expression names kept, `new-required-check` added to `gate-required`'s `needs` | `The early queue gate must preserve the reviewed graded inventory` |
| Both names written as plain text, `new-required-check` added | The pin problem for `test.yml/queue-fail-fast`, then the one for `test.yml/gate-required` |
| Both names written as plain text, `needs` unchanged | The same two pin problems |
| Only `gate-required` written as plain text | The pin problem for `test.yml/gate-required`, then `The early queue gate must use the exact reviewed context pair and verifier` |

Pin problems follow the base's job order, and `queue-fail-fast` comes before `gate-required` in `test.yml`. The third head returns only the two pin problems: the pin alone refuses it.

The accepted form, as `dev` writes it:

{% raw %}
```yaml
  queue-fail-fast:
    name: ${{ github.event_name == 'merge_group' && 'Gate — Required' || 'queue-fail-fast' }}
  gate-required:
    name: ${{ github.event_name == 'merge_group' && 'Queue gate summary' || 'Gate — Required' }}
```
{% endraw %}

A refused head, with the names as plain text and one need added:

```yaml
  queue-fail-fast:
    name: queue-fail-fast
  gate-required:
    name: Gate — Required
    needs: [select, split, test-count, shard-check, new-required-check]
```

The `needs` list is shortened here; the real list holds the whole inventory.

To repeat the third example, save this as `grade_head.py` and run it from the root of a `dev` checkout with `PYTHONPATH=. python grade_head.py`:

```python
import copy
import json
from pathlib import Path

from scripts import ci_runner_trust, ci_wiring, gate_protected

root = Path(".")
policy = json.loads((root / ci_runner_trust.ACTORS).read_text())
workflows = ci_wiring.load(root)
config = json.loads((root / ci_wiring.CONFIG).read_text())
head = copy.deepcopy(workflows)
jobs = head["test.yml"]["jobs"]
jobs["gate-required"]["name"] = "Gate — Required"
jobs["queue-fail-fast"]["name"] = "queue-fail-fast"
jobs["gate-required"]["needs"].append("new-required-check")
for problem in gate_protected.grade(workflows, config, head, config, policy):
    print(problem)
```

It prints the two pin problems.

### Running the grader by hand

Grade a pull request head the way `Gate — Protected` does, from a checkout whose files match `dev`, such as a `wt.sh tmp` checkout, so the grader code is the same as CI's:

```bash
git fetch origin dev
git fetch origin "refs/pull/<number>/head"
python -m scripts.gate_protected --base origin/dev --head FETCH_HEAD
```

| Option | Default | Meaning |
|---|---|---|
| `--head` | required | The revision to grade |
| `--base` | `HEAD` | The protected branch revision. The base workflows come from the merge base of `--base` and `--head`. The `not_gates` and `outside_gate` entries of `.github/gate-wiring.json` merge from that merge base and from `--base`, the `--base` entries winning. The runner trust policy comes from `--base`'s `.github/workflows/trusted-actors.json`; when that file is absent at `--base`, the runner trust check is skipped |
| `--root` | `.` | The git checkout to read revisions from |

The first output line is `graded <first 12 characters of --head> against merge base <first 12 characters>: <n> protected gate problems`, followed by one `::error::<problem>` line per problem. The exit code is 1 when there are problems and 0 otherwise. The command adds the workflow preflight, equivalence, frozen file, branch lane and runner trust checks to the `grade` result, so its count can exceed what `grade` returns. On the unchanged head:

```text
$ python -m scripts.gate_protected --base origin/dev --head HEAD
graded HEAD against merge base fad7e9be3aac: 0 protected gate problems
```

The Tests `lint` job runs `python -m scripts.gate_protected --head <pull request head>` with no `--base`, from its grader checkout at the first parent of the pull request merge commit, the `dev` head that merge was built on, so `--base` is that checkout's `HEAD`. [Protected gate step in lint](grader-gate-steps.md#protected-gate-step-in-lint) describes that step.

### Changing the pinned names or the inventory

There is no setting or environment variable. The pinned names are whatever the base writes for the jobs whose names equal `GATE_NAME` and `SUMMARY_NAME`. The inventory is `REQUIRED`, `SKIPPED`, `ANNOUNCED` and `LAB_VERDICT` in `scripts.ci_gate_queue`. Because `Gate — Protected` runs the base branch's grader, a need the base does not know is refused in the pull request that adds it. `ANNOUNCED` lists promotion gates that the base accepts before the pull request that adds them lands. To add a need, first land a grader pull request that adds the job to `ANNOUNCED`, then add the need to `gate-required` in a later pull request.

The grader code comes from the base branch checkout, so a change to `scripts.gate_protected` or `scripts.ci_gate_queue` grades pull requests as soon as it merges into `dev`. The workflow file is different: GitHub runs `pull_request_target` from the default branch's copy of `gate-protected.yml`, so a change to that file acts only once a release carries it to `main`.

### Troubleshooting the protected gate pair

| Symptom | Cause | Action |
|---|---|---|
| `The head changes or removes the reviewed name of test.yml/<job key>; the protected branch pins it.` | The head's `name:` for that job differs from the base's: plain text, an edited expression, or a renamed or deleted job | Copy the line back from the base: `git show origin/dev:.github/workflows/test.yml \| grep -nE -A1 '^  (gate-required\|queue-fail-fast):'` |
| `The early queue gate must preserve the reviewed graded inventory` | `gate-required`'s `needs` gained or lost a job | Restore the needs list, or announce the new job in a grader pull request first, as [Changing the pinned names or the inventory](#changing-the-pinned-names-or-the-inventory) describes |
| `The early queue gate must use the exact reviewed context pair and verifier` | Only one of the pair carries the expression form, `gate-required` carries another expression, or `queue-fail-fast` differs from the `watcher` rendering | Restore both jobs from the base, and render `queue-fail-fast` from `scripts.ci_gate_queue.watcher` |
| `The early queue gate requires the existing whole queue reuse exclusion` | The `reuse` job's `if` changed | Restore it from the base |
| `The base holds <n> jobs named Gate — Required; nothing protected can grade.` or `The head holds <n> jobs named Gate — Required; exactly one must be.`, with no pin problem listed | These two refusals return without the pin problems | Fix the job count and push again; the next grade lists any pin problems |

### Delivery evidence

- [Pull request 11446](https://github.com/the-cloud-clockwork/agentihooks/pull/11446) merged on 16 November 2026 and closed issue 11445.
- `tests/test_ci_gate_queue.py::test_protected_grading_refuses_an_added_gate_need_whatever_form_the_gate_names_take` runs in two parametrized cases, expression names and plain names. Each case checks that the canonical head grades green against itself, then adds `new-required-check` to `gate-required`'s `needs`. It expects an `inventory` problem in the expression names case and a `pins it` problem in the plain names case. Its feature map entry is `protected-grader-pins-gate-names`, with seam `gate_protected.grade`.
- On 18 November 2026, `gate_protected.grade` was run on the `dev` workflows at commit `fad7e9be3a` and produced the examples table. `python -m scripts.gate_protected --base origin/dev --head HEAD` on that checkout printed the zero problem line above and exited 0.

## Lost runner requeue

A merge group whose unit shard loses its runner fails `Gate — Required`, and GitHub removes the pull request from the queue. The Queue retry workflow, `.github/workflows/queue-retry.yml`, puts it back once, so a lost runner costs neither a queue slot nor an agent round trip. A real test failure is never requeued.

### When it runs

Queue retry runs on `workflow_run` when a Tests run completes. Its job starts only when that run:

- ran on the `merge_group` event,
- ended `failure` or `cancelled`, and
- is the first attempt of the run (`run_attempt` 1).

Queue retry also runs on `pull_request_target` with type `dequeued`. That entry passes the pull request number to the same classifier. Both entries check out the default branch and never execute pull request code. The job timeout is five minutes.

GitHub runs these workflows from the default branch, `main`. A change to `queue-retry.yml` or `scripts/ci_queue_retry.py` merged on `dev` takes effect only after it is [promoted](promotion.md) to `main`. Until then the queue keeps the behaviour of the last promoted release.

### How a failed run is classified

`python -m scripts.ci_queue_retry --repo <owner>/<repo> --run-id <id>` reads the run and its latest failed jobs, then decides:

1. Every failed job must be a `unit` shard or a job that depends on the `unit` jobs, directly or through other jobs, in `.github/workflows/test.yml` (for example `shard-check`, `refresh-durations` and `Gate — Required`). A failure in any other job, such as `lint` or `test-count`, refuses the requeue. So does a run with more than 100 jobs, since the jobs beyond the first page are counted as unclassified failures.
2. At least one `unit` shard must have failed. A `cancelled` shard counts as failed only when it carries a runner loss signature; other cancelled jobs are ignored.
3. Every failed `unit` shard must carry a runner loss signature in its check annotations or in the `##[error]` lines of its job log:
   - `The runner has received a shutdown signal`
   - `lost communication with the server`
   - `The job was not acquired by Runner`
   - `The job log could not be read`

   The last is recorded when the job log API refuses the read, as it does for a shard lost before it uploaded a log, unless an annotation shows a step exited nonzero. One red shard beside a lost one refuses the requeue.
4. The pull request number comes from the merge group branch, `gh-readonly-queue/<base>/pr-<number>-<sha>`.
5. The classifier reads the pull request once. While it remains in the queue, the step writes `requeue=false` and `waiting=true` and ends immediately, releasing its runner and shared hosted lane. The dequeued event resumes classification with `python -m scripts.ci_queue_retry --repo <owner>/<repo> --pull <number>`. It finds the newest Tests merge group run for that pull since its head commit and applies the same first attempt and failed run guards once. A newer successful run, unfinished run or rerun prevents an older loss from being retried. If dequeue arrives before the run finishes, the later run completion performs classification instead. Run inventory reads are bounded to ten pages of one hundred runs; no matching run means no retry.
6. The pull request must be open and outside the queue. If it left the queue since its head commit, the newest removal must be for failed checks, and there must be at most one failed checks removal. A head that already failed in the queue twice, or that last left the queue for another reason, is not requeued. Pushing a new head starts the count again.

The step prints one JSON line with the decision and writes `requeue`, `waiting`, `pull`, and, on a requeue, the pull request `node` id and `head` commit to the step outputs:

```json
{"run": 1234567890, "pull": 4321, "requeue": true, "waiting": false, "reason": "runner lost on unit (3.12, 4); first failed checks removal of this head"}
```

### Enforcement

The repository variable `QUEUE_RETRY_ENFORCE` controls what happens when the decision is `requeue: true`:

| `QUEUE_RETRY_ENFORCE` | Behaviour |
|---|---|
| unset, or any value other than `false` | The workflow mints a token for the TCC Main CI GitHub App (`TCC_CI_CLIENT_ID`, `TCC_CI_APP_PRIVATE_KEY`, with contents and pull request write) and calls the GraphQL `enqueuePullRequest` mutation with the classified head as `expectedHeadOid`, which adds the pull request back to the queue. A push after classification makes the head differ and GitHub refuses the requeue. The `Requeue the pull request once` step shows the result. |
| `false` | Log only. The workflow writes the notice `Log only, runner loss would requeue pull request <number> once` and leaves the pull request out of the queue. |

Enforcement is on by default. To return to log only, without a code change:

```bash
gh variable set QUEUE_RETRY_ENFORCE --body false --repo the-cloud-clockwork/agentihooks
```

To turn enforcement back on, delete the variable:

```bash
gh variable delete QUEUE_RETRY_ENFORCE --repo the-cloud-clockwork/agentihooks
```

The variable is read at run time, so it applies to the next failed merge group run. A pull request requeued this way merges only on its own passing run, like any other queue entry.

### Checking a requeue

```bash
gh run list --workflow queue-retry.yml --limit 5
gh run view <run id> --log | grep -E '"requeue"|Log only'
```

| What you see | Cause | Action |
|---|---|---|
| The Queue retry job is skipped | The Tests run was not a merge group, did not fail, or was a rerun attempt. | None. Only first attempt merge group failures are classified. |
| `"requeue": false` with `failed outside the unit shards: <jobs>` | A job other than the unit shards and their dependents failed. | Fix that job; the pull request needs a new queue entry once its checks pass. |
| `"requeue": false` with `failed without a runner loss signature: <shards>` | A shard failed on a test, or its loss left none of the three signatures. | Read the shard log. Fix a real failure; queue again by hand for an unrecognised runner loss. |
| `"requeue": false` with `head already left the queue 2 times on failed checks` | The same head was already requeued once and failed again. | Treat it as a real failure until the shard logs show otherwise. |
| `"requeue": false` with `"waiting": true` | The pull request remains queued. | The step ends immediately; the dequeued event resumes classification. |
| `"requeue": false` with `pull request is not open outside the queue` and `"waiting": false` | The pull request was closed or merged. | None. |
| `"requeue": false` with `failed again on its in-run rerun: <jobs>` | A shard lost its runner, was rerun inside the run, and the rerun failed. | Read the rerun log; queue again by hand once the cause is fixed. |
| `"requeue": false` with `no unit shard failed` | The run failed or was cancelled with no unit shard carrying a failure or a runner loss signature. | Read the failed job; queue again by hand once it is fixed. |
| `Classify the failed jobs` fails with `gh: HTTP 404` on `actions/jobs/<id>/logs` | GitHub kept no log for a shard, which can happen when its runner was lost. No decision is printed and nothing is requeued. | Queue the pull request by hand. |
| The `Log only` notice | `QUEUE_RETRY_ENFORCE` is `false`. | Queue the pull request by hand, or delete the variable to turn enforcement on. |
| A change to the retry rules has no effect | It is merged on `dev` but not promoted to `main`. | Wait for the next green promotion; see [Promotion and releases](promotion.md). |

`tests/test_ci_queue_retry.py` pins the classification and the once per head guard against recorded shard logs in `tests/fixtures/queue_retry/`. Enforcement by default was delivered by pull request [3511](https://github.com/the-cloud-clockwork/agentihooks/pull/3511) under issue [3508](https://github.com/the-cloud-clockwork/agentihooks/issues/3508). Later pull requests made the classifier wait for the queue to drop the pull request ([4166](https://github.com/the-cloud-clockwork/agentihooks/pull/4166), [4206](https://github.com/the-cloud-clockwork/agentihooks/pull/4206)), requeue through `enqueuePullRequest` ([4241](https://github.com/the-cloud-clockwork/agentihooks/pull/4241)) and count a cancelled shard that lost its runner ([4271](https://github.com/the-cloud-clockwork/agentihooks/pull/4271)).

### Stalled runs

A job whose runner pod or node vanished can stay `in_progress` with no failure, so its Tests run never completes and Queue retry never sees it. The Lost runner workflow, `.github/workflows/lost-runner.yml`, is scheduled every ten minutes (GitHub can start scheduled runs late) on the light home runner set, queues on a shared hosted lane, and runs `python -m scripts.ci_lost_runner --repo <owner>/<repo>` with the TCC Main CI app token. It examines every unfinished run (in progress, queued, pending, waiting or requested) of Tests, whatever its event, of the mutation proofs and of the Dev push rounds. A run is stalled when:

- a job started at least ten minutes ago and runs on a self-hosted runner that is absent from or offline in the organization runner list,
- no other job is running on a live runner,
- every other unfinished job waits on a lost job, and
- the same holds on the second read.

A stalled run is cancelled, then force cancelled if a plain cancel does not end it. Its failed jobs are rerun once only when it is a first attempt and no job failed or timed out on its own; a run that failed on its own is never rerun, and a second loss ends cancelled. A gate run on `dev` is rerun at its second attempt too and ends cancelled at its third, because its first attempt may be a skipped one that only held its place. A gate run on `dev` is not rerun while a newer gate run is unfinished, because the rerun would take its waiting place. A Dev push round is not rerun when a newer round exists that was not cancelled, because the rerun would take that round's waiting place or move an image tag back. Every suspect run is confirmed on a second read at least two minutes after the first, and one tick waits only once. Each examined run prints one JSON line with its action, `none`, `cancel`, `rerun` or `error`, and the reason. A refused API call reports `error` for that run, the other runs are still examined, and the job fails. Like Queue retry, a scheduled workflow runs from `main`, so a change takes effect after promotion.

GitHub can list a dead runner online for over a minute, and the scheduled workflow starts at most every ten minutes, so the swarm tick also runs the watchdog with `--cluster` on the tick host, where `kubectl` can read the cluster; CI runners cannot. The tick step `lost_runner.sweep` starts it at most once a minute per repository, only where `kubectl` exists and the repository has the Tests workflow, and a file lock under the AgentiHooks home keeps one watchdog acting at a time; a later tick finding it held exits and the next free minute looks again. The watchdog runs isolated (`python -I`), so it imports the installed AgentiHooks package, and a change to it reaches the tick when the installed checkout pulls `dev`. In cluster mode a runner is lost when its pod ended (phase Failed or Succeeded, or its `runner` container terminated), sits on a node NotReady for at least sixty seconds or on a node the cluster no longer lists, is in phase Unknown on a Ready node, or is missing from a scale set the cluster lists. There is no job age grace and the second read comes thirty seconds after the first. The only reads are `kubectl get autoscalingrunnersets --all-namespaces`, `kubectl get pods --all-namespaces -l actions.github.com/scale-set-name` and `kubectl get nodes`, so the tick host's kubeconfig needs list rights on those three. A refused cluster read reports `error` and never counts as a loss, and a runner whose scale set the cluster does not list is never counted lost. Its output goes to `lost-runner.log` under the AgentiHooks home.

#### Recovery timestamps

Recovery records include the following ISO 8601 UTC times, delivered by [pull request 5389](https://github.com/the-cloud-clockwork/agentihooks/pull/5389). Recording needs no extra setting and applies to both the scheduled workflow and the tick's cluster watchdog.

| Field | Meaning |
|---|---|
| `run`, `attempt` | GitHub run ID and the attempt examined; keep both when comparing recoveries. |
| `detected_at` | Time the second assessment confirms the stall, before the run attempt is checked again. It is not the first suspicion or the time the runner disappeared. |
| `cancel_requested_at` | Time immediately before the plain cancel API request. It records an attempted request, including one GitHub refuses. |
| `force_cancel_requested_at` | Time immediately before the force cancel API request; `null` when that request was not attempted. |
| `completed_observed_at` | Time of the first poll, or follow-up read after a cancel API error, that reports the run `completed`; `null` when completion was not observed. |

For example, this illustrative recovery attempted both cancellation methods and then reran failed jobs:

```json
{"run":123456,"attempt":1,"action":"rerun","reason":"lost runner; first attempt without an independent job failure","detected_at":"2026-10-20T12:00:00+00:00","cancel_requested_at":"2026-10-20T12:00:01+00:00","force_cancel_requested_at":"2026-10-20T12:03:01+00:00","completed_observed_at":"2026-10-20T12:03:11+00:00"}
```

After each cancellation request, the watchdog sleeps ten seconds before each of up to eighteen status reads. If plain cancel ends the run, force cancel is skipped. Otherwise force cancel gets the same polling budget. API time adds to these waits. The completion observation can therefore lag GitHub's state change by the polling interval and API time. GitHub's workflow run REST response supplies no `completed_at`; `updated_at` is not a completion time.

Read retained tick recovery records without triggering cancellation:

```bash
jq -c 'select(.detected_at != null) |
  {run, attempt, action, reason, detected_at, cancel_requested_at,
   force_cancel_requested_at, completed_observed_at}' \
  "${AGENTIHOOKS_HOME:-$HOME/.agentihooks}/lost-runner.log"
```

For the scheduled workflow, read the JSON lines in the **Cancel stalled Tests runs and rerun their failed jobs once** step of the Lost runner run. The tick writes its output to the log above; the workflow writes to its job log.

To calculate observed seconds after each request, pipe the selected JSON records above into this command. It accepts fractional seconds as well as the example's whole seconds:

```bash
python3 -c '
import json
import sys
from datetime import datetime

for line in sys.stdin:
    row = json.loads(line)
    end = row.get("completed_observed_at")
    if not end:
        continue
    elapsed = {
        field: (datetime.fromisoformat(end) - datetime.fromisoformat(row[field])).total_seconds()
        for field in ("detected_at", "cancel_requested_at", "force_cancel_requested_at")
        if row.get(field)
    }
    print(json.dumps({"run": row["run"], "attempt": row["attempt"], "seconds_since": elapsed}))
'
```

The example gives 191 seconds since detection, 190 since plain cancel and 10 since force cancel. A record with both requests includes the plain cancel wait before force cancel; it cannot prove how fast force cancel alone would have ended the run. Compare complete records over a named window, retain records without completion as unmeasured, and keep error outcomes separate.

#### Running and configuring recovery

The timestamp fields need no environment flag. To run recovery manually from a checkout with dependencies installed, use an authenticated `gh` with Actions write access and organization self-hosted runner read access. `GH_TOKEN` can supply the token; keep its value outside commands and logs. This command can cancel the selected run and rerun its failed jobs under the policy above:

```bash
python -m scripts.ci_lost_runner \
  --repo The-Cloud-Clockwork/agentihooks \
  --workflow test.yml --run-id 123456 --grace-minutes 10
```

Replace the example run ID with the intended run. Repeat `--run-id` to select several runs; omit it to examine all unfinished runs of `--workflow`, or of every watched workflow without that flag. With `--run-id` the workflow defaults to `test.yml`. The workflow file is read from the checkout to resolve job dependencies. `--grace-minutes` sets the minimum job age, default ten minutes, or zero with `--cluster`. Cluster mode also switches to the cluster evidence and thirty second confirmation described above. `--lock <path>` optionally holds a file lock for the invocation; a held lock prints `action: none` and exits successfully. Cancellation polling has no CLI override.

| Observation | Interpretation and action |
|---|---|
| Force cancel time is `null`, completion is present | The run completed before force cancel was attempted. Read `action` and `reason` to distinguish a rerun, cancellation or a run that completed meanwhile. |
| Completion is `null`, reason says the run did not end after force cancel | Both polling budgets expired without observing completion. Read the run's current status before treating it as freed. |
| `action: error` with timestamps | Recovery began and an API operation failed. Attempted cancel times and any observed completion survive the error, including a failed rerun request. Read `reason`; a request timestamp does not prove GitHub accepted it. |
| No timing fields | Older records and decisions made before recovery, including early read errors, have no recovery timings. A run rerun meanwhile is also left alone without these fields. Do not fill gaps with zero or `updated_at`. |

### Stale queued runs

GitHub can leave a run queued for months with no jobs and no update: on 19 November agentihooks held 64 such runs, 61 of them created on 11 November between 20:28 and 20:52 UTC. They take no runner, because every ARC listener scaled on zero assigned jobs while they stayed queued, but they stay in every queued run listing until something removes them. GitHub refuses `cancel` and `force-cancel` on such a run with HTTP 409, "Cannot cancel a workflow run that has not been queued yet.", while `DELETE` of the run answers 204. Before its watch, the Lost runner workflow runs `python -m scripts.ci_stale_runs --repo <owner>/<repo>` with the same App token. A queued run is stale once its `updated_at` is at least 24 hours old, the time GitHub lets a job wait in the queue, so a rerun of an old run is never stale. For each stale run the sweep prints its workflow, branch, times and job states by runner labels, then deletes the run when it holds no job and posts `cancel` when it holds one. A stale run still queued thirty seconds later gets a `::warning::` annotation without failing the step. The watch step runs whenever the token minted, so a sweep that fails on a GitHub read still leaves the watch running.

## Queue rebuild records

GitHub rebuilds a merge group whenever an entry ahead of it changes: an enqueue or priority insertion ahead, a dequeue, a requeue, a removal ahead or a push to the base. The rebuilt group gets a new head commit, and the Tests run still building the old head is cancelled. On 16 October a priority insertion rebuilt three group chains and cancelled 195.550 runner minutes, and no record named the action that caused it ([issue 4282](https://github.com/the-cloud-clockwork/agentihooks/issues/4282)). The **queue journal**, written on the machine running the swarm tooling for every queue mutation that tooling performs, keeps that link. It does not change what the queue does. It was delivered by [pull request 4355](https://github.com/the-cloud-clockwork/agentihooks/pull/4355).

### The queue journal

Every record is one JSON line appended to `merge-queue-events.jsonl` in the AgentiHooks home (`$AGENTIHOOKS_HOME`, else `~/.agentihooks`). Nothing needs to be enabled. A write that fails prints `merge queue record not written: <error>` on stderr, and the queue operation still completes.

| Action | Written by | Queue read before and after |
|---|---|---|
| `queue` | `agentihooks swarm <slug> merge queue <url>`, the `ready` merge pass and the requeue sweep `python -m scripts.ci_requeue` | yes |
| `dequeue` | `agentihooks swarm <slug> merge dequeue <url>` and the `ready` merge pass | yes |
| `priority` | `agentihooks swarm <slug> merge priority <url>` once the pull request passes every [refusal](#merge-priority), even when a queue step then fails, and the [automatic priority](#automatic-priority-on-queue-entry) a new queue entry of an urgent or focused task gets | yes |
| `priority-lift` | `merge priority --lift`, before the reorder that also dequeues the groups under test, which writes its own `priority` record | no |
| `priority-requeue` | `merge priority` after a failed step, and the swarm refresh job the tick starts, requeuing an entry an interrupted priority left out | no |
| `priority-requeue-skipped` | The same two writers leaving such an entry out because it became a draft, its head moved or it conflicts with `dev` | no |

`merge state` writes nothing. A `queue` for a pull request already in the queue writes nothing, and neither does a `queue` into a repository with no `dev` merge queue, which squash merges instead.

Each record carries:

| Field | Meaning |
|---|---|
| `id`, `at` | A random hex identifier and the UTC write time |
| `action` | One of the actions above |
| `token_actor` | The GitHub login of the token that read the queue, which is the actor GitHub records for the mutation; `null` when no queue read succeeded |
| `agent` | `AGENTIHOOKS_AGENT_NAME` of the calling session; `null` outside a swarm session |
| `pull`, `expected_head` | The pull request URL, always set, and the head it was queued or dequeued at; `expected_head` is empty for `priority-lift` |
| `old_groups`, `new_groups` | Every `dev` queue entry, all pages, in queue order, read just before and just after the mutation; `null` when not read or unreadable |
| `observed_between` | The times of the first and last queue reads |
| `rebuilt` | Each pull request in both reads whose group head changed, with `old_head`, `new_head`, `old_base` and `new_base` |
| `removed`, `added` | Pull requests only in the first read, or only in the second |
| `gaps` | Why a queue read failed, as `queue unreadable: <error>` |
| `errors` | The GitHub errors the mutation returned; the after read still runs when the mutation fails |
| `steps` | `priority` only: each `["dequeue", url]`, `["queue", url]` and `["restore", url]` in the order sent |
| `lab` | `priority` only: the [CI lab](ci-lab.md#control-routes) reply to the hotfix mark on the pull request head, or `{"error": why}` when the lab could not be told |

Each queue group lists `pull`, `pull_head`, `position`, `state`, `jump`, `enqueued_at`, `enqueuer`, `head` (the merge group commit) and `base`. An entry still waiting for its group has a `null` head. `rebuilt`, `removed` and `added` appear only when both reads succeeded. Records from the `ready` merge pass also carry `swarm`, `task`, `timer` (the tick process ID) and `by: "merge watcher"`. A `queue` the master seat makes carries `route` and `task`: `spawn stall` while a spawn stall finding is open for a focused urgent task, or `focused urgent` for a pull request whose open, urgent task sits inside the open focus; without either route the master is refused. `priority-requeue-skipped` carries `reason`.

`rebuilt` shows only what changed between two reads taken seconds apart. GitHub rebuilds groups after the mutation returns, so most records show no rebuild, and an entry that gained its first group head counts as rebuilt from `null`. To find the mutation behind a rebuild, search by time, as below.

Count records by action:

```bash
jq -r .action ~/.agentihooks/merge-queue-events.jsonl | sort | uniq -c
```

Read the last priority insertion and the order it sent:

```bash
jq -c 'select(.action == "priority") | {at, token_actor, agent, pull, steps, errors}' \
  ~/.agentihooks/merge-queue-events.jsonl | tail -1
```

List the queues the master seat made through a route, with the task each one served (see
[How the master queues a pull request](../pillars/swarm.md#how-the-master-queues-a-pull-request)):

```bash
jq -c 'select(.action == "queue" and .route != null) | {at, agent, pull, route, task}' \
  ~/.agentihooks/merge-queue-events.jsonl
```

List every swarm mutation inside a cancelled run's window, taking `<started>` and `<at>` from the run's start and completion times:

```bash
jq -c --arg from "<started>" --arg to "<at>" \
  'select(.at[0:19] >= $from[0:19] and .at[0:19] <= $to[0:19]) | {at, action, agent, pull, steps}' \
  ~/.agentihooks/merge-queue-events.jsonl
```

An empty result means no swarm tooling on this machine changed the queue while the run built.

### Limits

- A native enqueue, jump or dequeue made outside the swarm tooling, from the GitHub interface or a plain `gh` call, is journaled by nothing.
- The journal lives only on the machine that ran the tooling.
- Journal records are not deduplicated against GitHub events: each mutation call writes one record.
- `merge priority` reorders with dequeue and requeue, never GitHub's native `jump`, so its insertions appear as `steps`, not as `jump: true` entries.

### The removed rebuild cause reader

The old `queue-fail-fast` watch loop wrote a `queue-rebuild-<run>-<attempt>` record whenever it found its group stale, until [pull request 6984](https://github.com/the-cloud-clockwork/agentihooks/pull/6984) removed that call, and `scripts.ci_queue_rebuild` linked that record to a cause. [Pull request 5706](https://github.com/the-cloud-clockwork/agentihooks/pull/5706) taught it to read the entry ahead: it took the parent of the stale group's commit, found the merge group run built at that parent, read the pull request number from its `gh-readonly-queue/dev/pr-<number>-<sha>` branch, and recorded `removed_ahead` with that pull request, actor, reason and event when the pull request left the queue while the stale group ran. The group's own dequeue or requeue still ranked first. Over the 72 records of 19 October, replaying the reader moved 26 of 65 `unknown` causes to `removed_ahead`.

[Pull request 7136](https://github.com/the-cloud-clockwork/agentihooks/pull/7136) then deleted the record and the reader, since the early `Gate — Required` verifier had replaced the watch loop: `scripts.ci_queue_rebuild`, its tests, the `tests/fixtures/ci_queue_legacy_watch.json` fixture and the fail fast module's own verdict code, leaving the [shared runner loss reader](#the-shared-runner-loss-reader). The record was not moved to the stale group path either, because the verifier fails that run from the queue ref alone and `Cancel a rejected queue run` takes no record input. `git grep "ci_queue_rebuild\|ci_queue_legacy_watch"` outside `changelog.d` and this page returns nothing. The verifier rejects a stale group with `::error::queue group is no longer current` and writes no record; see [What the watcher reports](#what-the-watcher-reports). Name the entry ahead of a stale group by hand with these commands:

```bash
R=repos/the-cloud-clockwork/agentihooks
HEAD_SHA=<stale merge group commit, from the cancelled run's head_sha>
PARENT=$(gh api "$R/git/commits/$HEAD_SHA" --jq '.parents[0].sha')
gh api "$R/actions/runs?event=merge_group&head_sha=$PARENT" --jq '.workflow_runs[].head_branch'
```

A `gh-readonly-queue/dev/pr-<number>-<sha>` branch names the pull request ahead; read its removal events with the timeline query under [Repeat the measurement](#repeat-the-measurement) and keep the removal inside the stale run's window. When no `gh-readonly-queue/` branch is listed, no queue run was built at the parent and no entry ahead can be named this way. An enqueue ahead, a base push or a ruleset change leaves no removal event; search the [queue journal](#the-queue-journal) for an enqueue inside the run's window.

## Merge queue churn measurement

On 20 October one pull request took 109 minutes from enqueue to merge while its merge group was cancelled and rebuilt six times, and 17 of the last 30 finished merge group Tests runs had been cancelled with none failed. A read only measurement over one day of `dev` merge groups counted every cancelled run, named what cancelled it and summed what it cost ([issue 5401](https://github.com/the-cloud-clockwork/agentihooks/issues/5401), ledger task t584). It changed nothing; the fixes it led to are listed below.

### Window and queue settings

The window ran from 2026-10-20T02:00Z to 2026-10-21T02:00Z. It held 301 merge group Tests runs: 170 `success`, 126 `cancelled`, 5 still queued and none `failure`. The `dev` merge queue then built up to five entries at once (`max_entries_to_build` 5), merged up to five, grouped `ALLGREEN`, waited one minute for entries and timed checks out after 45 minutes. `.github/rulesets/dev-no-delete.json` set `max_entries_to_build` to 1 after this window and back to 5 on 25 October; the other values are unchanged.

### How each cancelled run was attributed

Every cancelled run falls into one of two kinds:

- **Ejection of the entry itself.** A job of the run itself concluded `failure`, `timed_out` or `startup_failure`, and the run's `queue-fail-fast` job cancelled it; or the queue timed the entry out (`checks_timed_out`). This split is read from job conclusions, not from removal reasons: GitHub can give `failed_checks` even when every own run was cancelled clean. In that window's workflow the fail fast job logged the failed job before cancelling: `<job> failed, so Gate Required cannot pass; cancelling this queue run.` The current early verifier logs the errors listed under [What the watcher reports](#what-the-watcher-reports) instead.
- **Rebuild caused by another entry.** No job of the run failed; GitHub rebuilt the group because an entry ahead of it left the queue, and cancelled the run building the old head. The trigger is the removal event of the entry ahead whose time falls inside the run: `failed_checks`, a removal by hand or a priority move (`manual`), or `checks_timed_out`.

A cancelled run with no failed job and no removal ahead inside its window stays unattributed: an enqueue ahead, a base push or a ruleset change leaves no queue event that names it. Wall minutes are the run's own duration; runner minutes are the sum of its jobs' durations.

### Counts and costs

| Kind | Trigger | Runs | Wall minutes | Runner minutes | Example runs |
|---|---|---|---|---|---|
| Ejection of the entry | A job of its own failed | 36 | 430 | 3424 | [39506054106](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39506054106) |
| Ejection of the entry | Checks timed out | 1 | 48 | 133 | [39506046726](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39506046726) |
| Rebuild by another entry | Entry ahead failed checks | 38 | 298 | 1627 | [39505435816](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39505435816) |
| Rebuild by another entry | Entry ahead removed by hand or moved by priority | 16 | 86 | 124 | [39507217466](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39507217466) |
| Rebuild by another entry | Entry ahead timed out | 4 | 102 | 216 | [39510499547](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39510499547) |
| Rebuild by another entry | No queue event names it | 31 | 349 | 2344 | [39519081840](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39519081840) |
| Total | | 126 | 1311 | 7867 | |

Row minutes are rounded per run, so they can differ from the totals by a minute. Ejections of the entry itself came to 37 runs and 3557 runner minutes; rebuilds caused by another entry came to 89 runs and 4310 runner minutes.

The leading trigger was an entry failing in the queue. Its own ejections plus the rebuilds it caused behind it came to 74 runs and 5051 of the 7867 cancelled runner minutes. Removals by hand were frequent, 125 in the window and every one queued again (median 38 seconds later), but cost little: their 16 attributed rebuilds came to 124 runner minutes.

Passing groups in a sample of 100 successful runs took 14.8 minutes median and 40.0 at most.

### Rebuilds per merged pull request

| Rebuilds before merging | Pull requests |
|---|---|
| 0 | 111 |
| 1 | 25 |
| 2 | 14 |
| 3 | 7 |
| 4 | 3 |
| 5 | 1 |

Across the 161 merged pull requests, enqueue to merge took 88.8 minutes median and 185.6 at the 90th percentile: 77.7 minutes median with no rebuild and 102.5 with one or more. Builds discarded on pull requests that later merged came to 864 wall minutes.

### Why entries kept failing

Of the 36 own job failures, 15 failed in `Run tests` and 11 in `Install dependencies`. Most test failures were deterministic. Counted per test, so one run can appear under more than one test: the code owner test failed nine times on one pull request, the CI script inventory test three times and the ledger cutover test four times. The install failures were PyPI answering 502 on `setuptools` between 21:34Z and 22:06Z, which `uv` gave up on within eight seconds.

The queue timelines, a separate count from the run table above, recorded 20 removals with reason `failed_checks`; 19 of them were queued again at an unchanged head. Pull request 5129 entered at head `527d01a7` and was queued again six times with no new commit. Eight merge group runs at that head failed the same code owner test after those requeues: runs [39396055512](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39396055512), [39404264587](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39404264587), [39408630475](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39408630475), [39412887866](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39412887866), [39413818395](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39413818395), [39427751037](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39427751037), [39436310682](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39436310682) and [39448639696](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39448639696). These re-failures cost 809 runner minutes, and the 10 rebuilds they caused behind them another 216.

The cause was in the swarm's queue exit judgment. `queue-fail-fast` cancels its own run on the first failed job, so a failing entry's run usually ends `cancelled`, and it can also end `failure`. In the [post merge testing](../research/post-merge-testing.md) window 4 merge group runs ended `failure`. In three of them, runs [42404741735](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/42404741735), [42403236647](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/42403236647) and [42396908025](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/42396908025), a unit shard failed while `Gate — Required`, by then the queue verifier, passed and skipped `Cancel a rejected queue run`. The merge pass counted a `cancelled` run as clean, read the exit as having no failure of its own and queued the same head again.

### Fixes it led to

| Fix | Pull request |
|---|---|
| A cancelled merge group run with a failed, timed out or startup failed job counts as the entry's own failure, and `agentihooks swarm <slug> merge queue <url>` refuses a head whose last merge group run failed until a new commit lands; see [Ready merge pass queue exits](../pillars/swarm.md#ready-merge-pass-queue-exits) | [5466](https://github.com/the-cloud-clockwork/agentihooks/pull/5466) |
| The code owner and script inventory tests run on pull requests that add, remove or move files, so they fail before the queue | [5470](https://github.com/the-cloud-clockwork/agentihooks/pull/5470) |
| The unit dependency install retries through a short PyPI outage | [5633](https://github.com/the-cloud-clockwork/agentihooks/pull/5633) |
| The mutation and test planner dependency installs retry the same way | [5665](https://github.com/the-cloud-clockwork/agentihooks/pull/5665) |

### Repeat the measurement

All reads go through `gh` with read access to the repository. List the window's merge group Tests runs with their conclusion and wall minutes:

```bash
gh api --paginate "repos/<owner>/<repo>/actions/runs?event=merge_group&created=<from>..<to>&per_page=100" \
  --jq '.workflow_runs[] | select(.name == "Tests")
        | [.id, .conclusion, .head_branch,
           (((.updated_at | fromdate) - (.run_started_at | fromdate)) / 60 | floor)] | @tsv'
```

`<from>` and `<to>` are UTC times such as `2026-10-20T02:00:00Z`. The branch `gh-readonly-queue/dev/pr-<number>-<sha>` names the entry. For each cancelled run, sum its runner minutes and list any failed job:

```bash
gh api --paginate "repos/<owner>/<repo>/actions/runs/<run id>/jobs?per_page=100" \
  --jq '.jobs[] | select(.started_at and .completed_at)
        | [.name, .conclusion, (((.completed_at | fromdate) - (.started_at | fromdate)) / 60)] | @tsv'
```

A job concluded `failure`, `timed_out` or `startup_failure` makes the run an ejection of the entry itself. Otherwise read the queue removals of the entries that were ahead of it, and keep the ones inside the run's window:

```bash
gh api graphql -f query='query($url: URI!) { resource(url: $url) { ... on PullRequest {
  timelineItems(last: 100, itemTypes: [ADDED_TO_MERGE_QUEUE_EVENT, REMOVED_FROM_MERGE_QUEUE_EVENT]) { nodes {
    __typename
    ... on AddedToMergeQueueEvent { createdAt actor { login } }
    ... on RemovedFromMergeQueueEvent { createdAt actor { login } reason }
  } } } } }' -f url="https://github.com/<owner>/<repo>/pull/<number>"
```

An added event after a removal with no commit between them is a requeue at an unchanged head.

### Watcher drop count

A merge group run whose only red jobs are the queue gate looks like a lost watcher runner, but the gate also goes red when it rejects a stale group. `scripts.ci_watcher_drops` separates the two for one day of `dev` merge groups. It was delivered by [pull request 5706](https://github.com/the-cloud-clockwork/agentihooks/pull/5706) and is read only.

```bash
python -m scripts.ci_watcher_drops 2026-10-19
```

```json
{"day": "2026-10-19", "drops": [39276074347, 39209314551], "rebuilds": [39342371515, 39276078948]}
```

The argument is passed to GitHub's `created` filter, so a `YYYY-MM-DD` day counts runs created that UTC day. The repository is fixed to `the-cloud-clockwork/agentihooks`, and every read goes through `gh api`, so the shell needs `gh` authenticated with read access to Actions.

1. It lists every `merge_group` run of the Tests workflow created that day, all pages, and keeps the runs whose conclusion is not `success`.
2. For each run it reads all jobs and treats a job as red when its conclusion is anything but `success` or `skipped`, an unfinished job included.
3. A run with a `Queue gate summary` job uses the current workflow, in place since [pull request 6984](https://github.com/the-cloud-clockwork/agentihooks/pull/6984) on 25 October: it counts only when `Gate — Required` is red and no job other than `Gate — Required` and `Queue gate summary` is red. An earlier run has no such job and uses the old workflow: its red jobs must be exactly `queue-fail-fast` and `Gate — Required`.
4. A counted run reads the annotations of its watcher job, `Gate — Required` in the current workflow and `queue-fail-fast` in the old one. An annotation containing `queue group is no longer current` lists the run under `rebuilds`; otherwise it is listed under `drops`.

A run with any other red job, such as a failed unit shard, is in neither list: that is the entry's own failure. A `drops` run is the one to inspect for runner loss, as in [Checking a watcher run](#checking-a-watcher-run).

On 19 October the earlier counter, which read only the red job names, reported four drops. Two of them, [run 39342371515](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39342371515) and run 39276078948, carried the stale group report and are rebuilds. This counter reports two drops and two rebuilds for that day, so its misread drops fell from two to none.

| Symptom | Action |
|---|---|
| Both lists empty on a busy day | Check that the day is UTC and that the runs were Tests merge group runs |
| `GitHub API rate limit reached; waiting <n> seconds for the reset` on stderr | The counter waits for the reset and continues; the JSON prints when it finishes |
| A traceback and no JSON | A `gh api` read failed, or rate limit waits passed their 900 second budget; check `gh auth status` and rerun |
| A run is missing from both lists | It has another red job, or `Gate — Required` passed; read its jobs with the commands above |
| Fewer runs than the day held | [The runs endpoint](https://docs.github.com/en/rest/actions/workflow-runs#list-workflow-runs-for-a-workflow) returns up to 1,000 results for each search filtered by `created` or `event`. Run `python -m scripts.ci_watcher_drops` for `2026-10-19T00:00:00Z..2026-10-19T11:59:59Z` and again for `2026-10-19T12:00:00Z..2026-10-19T23:59:59Z`, then join the `drops` and `rebuilds` lists |

### Measurement limits

- The measurement covers one day and one repository, before the fixes above merged; it has not been repeated after them.
- 31 of the 126 cancelled runs could not be attributed from queue events.
- The pass sample for passing group duration is 100 of the 170 successful runs.

## Coverage grading

The coverage ratchet fails a run when a line the base tree ran is no longer run by any test. It runs in every merge group on the full unit suite's results, so a change that stops testing a line is refused in the queue before it merges, and on dispatched Tests runs, the gate's included. A merge group grades against the baseline of its base commit, or of that commit's nearest measured first parent ancestor when the base's own run has not published one yet, so a queue entry never waits on the run of the entry ahead of it.

| Tests workflow event | `coverage-ratchet` | `coverage-baseline` |
|---|---|---|
| `pull_request` | skipped | skipped |
| `merge_group` | runs when every unit shard passed | skipped |
| `workflow_dispatch` on `dev` (the gate) | runs when every unit shard passed, and [beside a red one](#beside-a-red-unit-shard), where it never passes; takes the queue verdict when the gate copied a queue run's units | runs when every unit shard and `coverage-ratchet` passed |
| `workflow_dispatch` elsewhere | runs against the dispatched base, beside a red unit shard too | skipped |

In a merge group `Gate — Required` waits for `coverage-ratchet` and refuses the entry when it fails. The gate run copies a queue run's unit results only when that run's `coverage-ratchet` passed, and then takes that verdict for the same tree instead of grading again. A gate run that copied nothing grades as before, and a red ratchet there fails the promotion run.

### Where the baseline comes from

- **Publishing.** Every gate run whose unit shards and `coverage-ratchet` pass runs `coverage-baseline`, even when another gate of that run is red. It restores the history of the previous dev tree from the Actions cache, falling back to the newest saved `coverage-baseline-` entry when the exact tree has none, and computes `baseline.json` with `python -m tests.coverage_baseline --previous`. It saves the result under `coverage-baseline-<tree>` and uploads it as the `coverage-baseline` artifact, kept 90 days.
- **Grading on the gate run.** The ratchet takes the gate's dispatched `base` input, the `Graded dev revision`, as its base and resolves its baseline in this order:
  1. the cache entry for the base tree, `coverage-baseline-<tree>`;
  2. the newest `coverage-baseline-` cache entry, used only when the commit recorded in its `baseline.json` is an ancestor of the graded head. This covers a base whose own gate run was replaced by a newer gate run before it published. The log line reads `Grading from the newest dev baseline at <commit>`, and the ratchet checks out that commit as its base;
  3. the live `coverage-baseline` artifact of a gate run on the base commit whose unit shards and baseline publishing steps passed, even if another gate of that run was red, found through the API with the `tcc main ci` App token, when the cache has no usable entry;
  4. the live `coverage-baseline` artifact of the base's nearest first parent ancestor whose gate run passed the same checks, read from one page of the repository's newest `coverage-baseline` artifacts, when no run of the base kept one. This covers a base whose own gate run was replaced before it published while the cache holds no usable entry. The log line reads `Restoring the coverage baseline of base <sha> from measured run <id> of its nearest measured first parent ancestor <commit>`, and the ratchet checks out that ancestor as its base. The hold then covers the lines that ancestor ran, so a line first run by the unmeasured commits after it is not held for this gate run. A base older than the newest hundred published baselines, such as a rerun of an old gate run, finds no ancestor this way.
- **Grading on a dispatch.** The `select` job finds the measured gate run of the dispatched base and republishes its baseline as `queue-coverage-baseline`; the ratchet grades against that. On a branch, a base without a measured run gives way to its newest measured `dev` ancestor. When none is found, `select` ends red with `No ancestor of it has one either, so no test shard starts.` and the `unit` matrix is empty, so that job is red without a runner. The gate on `dev` takes no ancestor here and its shards do not depend on `select`.

Only `tests/coverage_ratchet.py` from the base checkout can pass the ratchet, never the head under test, and the job uploads its findings as the `coverage-ratchet` artifact (`report.txt`, kept 7 days).

The disabled `queue-baseline` job is gone: pull request [3517](https://github.com/the-cloud-clockwork/agentihooks/pull/3517) removed it from the workflow, from the `needs` of `coverage-ratchet`, `stage-budget` and `Gate — Required`, from the `ci_budget` stage budgets and from `.github/runner-classes.json`. Two references stay for runs made before the removal: the ratchet's baseline lookup still reads the `queue-baseline` steps of an older non-push run, and the `Gate — Required` step that `scripts.ci_reuse.gate_steps` renders still accepts a skipped `queue-baseline` outside a merge group.

### Beside a red unit shard

One gate run lists every failure, so a dispatched run whose unit shard failed still grades its coverage. The job then always ends red, so the head's own `tests/coverage_ratchet.py` may answer.

- A shard whose tests failed uploads the lines its tests ran as `red-executed-lines-3.12-<shard>`. The name differs from `executed-lines-3.12-<shard>`, so nothing takes the shard for a passed one. A shard that lost its runner uploads neither.
- The measured base run's `dep-manifest-packed` artifact, kept 7 days, records the lines each test ran.
- A lost line is named, as in a green run, when the base recorded a test that ran it and no test of a red shard ran it there.
- Every other lost line stands in `report.txt` as `not judged`: a test of a red shard ran it on the base, or the base recorded no test for it, such as a line only a child process ran. Without the base's record no line is named.

A job that names no line is a consequence of the red shard: `scripts.swarm.promotion_watch` folds it into that shard's failed test or outage. A job that names one files its own fixer.

### Troubleshooting

| Message in the `coverage-ratchet` log | Cause | Action |
|---|---|---|
| `No measured Tests run on base <sha> kept a live coverage-baseline artifact with successful measuring and publishing jobs.` | No cache entry fit, no gate run of the base kept a live artifact with passed unit shards and publishing steps, and no first parent ancestor on the newest page of live `coverage-baseline` artifacts had such a run. | Rerun the failed jobs once the next gate run publishes a baseline, or dispatch the Tests workflow against a measured base. |
| `Base <sha> is outside dev history.` | The base commit is not on `dev`. | Dispatch the Tests workflow with a `base` on `dev`. |
| `The base carries no tests/coverage_ratchet.py, so nothing trusted can grade.` | The base predates the ratchet. | Dispatch the Tests workflow with a newer `base` input. |
| `<n> lines the base ran are no longer run by any head test; see the coverage-ratchet report.` | A merged change removed or rerouted the only test reaching those lines, listed by file and line in `report.txt`, so promotion is red while the queue keeps merging. | Follow [Clearing a lost line](#clearing-a-lost-line); never lower the ratchet or exclude the line. |
| `No lost line is proven beside the red shards <shards> and <n> lines are not judged.` | A unit shard failed, and every line the head lost needs that shard's answer. | Repair the shard; the next gate run judges the lines. |
| `No per test record of base <sha> was found, so no lost line can be proven.` | The base run's `dep-manifest-packed` artifact expired or belongs to another commit. | Repair the shard; the next gate run judges the lines. |

### Clearing a lost line

The ratchet grades a base line only through its place in the head file. `tests/coverage_grade.py` maps each line the base ran onto the head source with a line diff. A renamed file is mapped line by line, and a file whose definitions moved into several files is mapped definition by definition. A base line with no unchanged match in the head, because the change deleted or rewrote it or deleted its file, is not graded. A base line that still exists in the head is graded whether its callers changed or not.

Read `report.txt` first. Each lost line has its own line, and the number in it is the line's number in the base file, as the first line of the report says; `line_map` in `tests/coverage_grade.py` gives its place in the head file, which is the line a new test must run:

```text
scripts/swarm/ledger_probe.py:42 ran on base dff4aa25a502d1b98bb625828cc77c96d47ec8a1 and no head test runs it
```

```bash
gh run download <run id> --repo the-cloud-clockwork/agentihooks \
  --name coverage-ratchet --dir coverage-ratchet
grep "no head test runs it" coverage-ratchet/report.txt
```

Then decide per line:

| What the line is now | Fix |
|---|---|
| Code the change left without callers | Delete it. Confirm first that nothing calls it, for example `git grep "\.took()" origin/dev -- scripts tests hooks` returns nothing. The deleted line drops out of grading. |
| Code still reached in production, which the base's tests only reached indirectly | Add a unit test that calls it directly and asserts what it does. |
| Code the change's own tests stopped reaching | Restore or add the test that reaches it. |

Every fix is pushed straight to `dev`, with no pull request. The promotion fixer task is closed by the next green gate run, which passes `coverage-ratchet`.

#### The 18 October ledger probe loss

Pull request [4266](https://github.com/the-cloud-clockwork/agentihooks/pull/4266) moved the ledger probe notices onto the retained pass summaries. Its dev push, commit `740ce511`, failed `coverage-ratchet` in [run 39091332968](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39091332968), graded against base `dff4aa25`. `report.txt` listed three lines:

- `scripts/swarm/ledger_probe.py:42` and `:43`, the body of `Sample.took`. Pull request 4266 had replaced every caller, so the method was left with none.
- `scripts/swarm_ledger/ledger_server.py:875`, the `return None` in `Handler.put_swarm` when `refused(slug)` is true. Neither the server nor its tests changed in that range; the base reached the line only indirectly.

Pull request [4374](https://github.com/the-cloud-clockwork/agentihooks/pull/4374), merged on 18 October 2026, applied the first two rows of the table above:

- It deleted `Sample.took`.
- It added `test_the_swarm_route_stops_at_a_refused_request` in `tests/test_swarm_lifecycle.py`. The test calls `Handler.put_swarm` with `refused` returning true and asserts it returns `None`, sends no reply and never calls `lifecycle_control`.

The dev push of its merge, commit `75b9649d`, in [run 39099281007](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39099281007), no longer listed any of the three lines. That run still failed the ratchet on one other line, `scripts/inbox/store.py:714`, which pull request 4374 did not touch. The dev push run on commit `96fa76fe`, [run 39101112212](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39101112212), passed `coverage-ratchet` against the same base.

# Tests workflow timing

## Helm kind registration to readiness

The promotion Helm chart proof checks recovery as well as initial readiness.
Its measured interval starts at `ledger and swarm kind-proof registered, no
lease bound` and ends at `controller readiness probe passed`. This includes a
deliberate controller freeze, liveness restart and release upgrade enabling the
control API. Image preparation, cluster creation and subsequent worker and
terminal proofs are outside the interval.

### Preserved checks and reduced waiting

After the initial release installation and chart tests, a background job
prepares the signing Secret, controller service account and RBAC, worker pod
policy ConfigMap and terminal CA Secrets. Setup overlaps the controller lease
and recovery checks. The proof waits for setup to succeed before the upgrade;
an error still fails the proof.

One Python process in the ledger Pod watches the lease every 0.2 seconds.
Acquisition requires the deployment's `SWARM_HIVE_ID` as owner; renewal requires
the same owner with a later `expires_at`. Each wait has a 180 second deadline.
Previously each read started a cold `kubectl exec` process, with a one second
sleep between reads. The separate post restart lease retake loop is unchanged.

The proof retains this sequence:

1. Restart the controller after registration and wait for rollout.
2. Require lease acquisition, renewal and zero controller restarts.
3. Freeze the controller in the isolated kind node, require exactly one
   liveness restart and verify lease retake.
4. Require successful background setup, upgrade with control API and worker
   settings, wait for rollout and require the Kubernetes runtime build log.
5. Verify startup and liveness are wired to `agentihooks controller live` and
   readiness to `agentihooks controller ready`. Execute all three commands in
   parallel, wait for every process and fail if any command fails.
6. Require the Pod's Kubernetes Ready condition and zero restarts on the
   upgraded controller before continuing with the remaining chart proofs.

Probe results print in startup, liveness, readiness order after all commands
finish. Printed order is not execution order. A passed readiness command alone
does not establish the subsequent Ready assertion or completion of the proof.

### Kind configuration

The checked in `deploy/helm/agentihooks-swarm/ci/kind-values.yaml` supplies this
controller timing excerpt to both release operations:

```yaml
controller:
  startupProbe:
    periodSeconds: 1
  readinessProbe:
    periodSeconds: 1
  livenessProbe:
    initialDelaySeconds: 5
    periodSeconds: 1
    timeoutSeconds: 5
    failureThreshold: 6
  terminationGracePeriodSeconds: 30
  env:
    AGENTIHOOKS_CONTROLLER_TICK_SECONDS: "5"
```

Liveness initial delay fell from ten to five seconds and its period from two
to one second. The startup probe already gates liveness with the same live
command. These are kind overrides: chart default liveness settings remain a
sixty second initial delay, ten second period, eight second timeout and failure
threshold three. This excerpt is not a complete cluster configuration.

There is no new flag or environment setting for the 0.2 second lease watch or
parallel execution. Change those through reviewed proof code; change fixture
probe cadence through kind values. This optimization requires no production
configuration change.

### Run and inspect in CI

Push the branch and dispatch the chart proof on that revision:

```bash
gh workflow run proofs.yml \
  --ref <branch> \
  -f proof=helm-kind
gh run list \
  --workflow proofs.yml \
  --branch <branch> \
  --limit 5
gh run view <run-id> \
  --log
```

The standalone workflow also accepts a dispatch:

```bash
gh workflow run helm-kind.yml \
  --ref <branch>
```

Both routes use the declared Helm input key. Inspect `Key the declared inputs`
first: a cache hit skips chart execution and supplies no new timing sample.
See [Helm kind proof input keys](reference/ci-result-cache.md#helm-kind-proof-input-keys)
for cache scope and due decisions. Run proofs in CI, not on the shared host.

For a fresh execution, subtract the registration marker timestamp from the
`controller readiness probe passed` timestamp in the raw Actions job log. Keep
the run link and revision. Separately require the later `controller with the
control API on is Ready under the health probes, restarts: 0` and final `Helm
chart kind proof passed` markers. Queue time and whole job duration measure
different intervals.

| Failure | Inspection |
|---|---|
| Lease acquisition or renewal times out | Read the last lease diagnostic, compare owner with `SWARM_HIVE_ID` and check whether expiry advanced. |
| Frozen controller does not restart exactly once | Inspect liveness settings, restart count and previous controller logs from failure cleanup. |
| Setup objects were not created | Inspect the earlier background setup command error; upgrade is refused on setup failure. |
| Runtime build log is absent | Inspect controller startup and worker settings after upgrade; rollout alone does not establish runtime construction. |
| Probe fails or uses an unexpected command | Inspect the named diagnostic and deployed probe wiring; all three commands remain mandatory. |
| Ready times out or restarts are nonzero | Inspect Pod state and controller logs; retain these assertions even when the explicit readiness command passed. |

### Delivery measurements

[Pull request #4391](https://github.com/the-cloud-clockwork/agentihooks/pull/4391)
and its [source issue](https://github.com/the-cloud-clockwork/agentihooks/issues/4389)
record intervals of 25.86 and 26.79 seconds before the change. The delivered
revision is `57c433590b7c82d7a45174eabbd8c6ec3aa5c05f`. After the change:

| Branch proof | Registration to readiness | Recorded result |
|---|---|---|
| [39099421881](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39099421881) | 20.41 seconds | Every check passed |
| [39099734177](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39099734177) | 21.05 seconds | Every check passed |

These branch samples demonstrate the delivered reduction. They are not a fixed
runtime guarantee or a post merge promotion measurement; runner load and later
proof changes can affect the interval.

## Doctor CI speed reads across busy windows

The [Doctor timer](pillars/swarm.md#doctor-timer-pass) reads Actions runs and
jobs every tick. An incomplete read preserves its window and the completed
runs already read, so a window with more runs than the per pass API budget
can finish over later passes. Runner wait and tier time findings therefore
retain the jobs collected earlier instead of repeatedly spending the entire
budget on the same finished runs.

### Completed jobs and retry behavior

Discovery still reads workflow metadata. Saved jobs are reused only when both
the saved run and the newly discovered run are `completed`, with the same
`run_attempt`. New runs, active runs and reruns fetch jobs again with
`filter=latest`. Reuse does not freeze the status of an active workflow or
carry an earlier attempt's jobs into a rerun.

After an incomplete read, the timer merges every successfully read completed
run into its `known` state in Redis, including successes from the same batch
as a failed jobs request. It retains only job identifiers, names, status,
labels and creation, start and completion timestamps. Job steps and other
unused response fields are not saved. Another failed pass preserves that
progress. The timer advances its window only after a successful snapshot,
then clears the saved completed jobs for that snapshot and keeps unfinished
run identifiers for later reads. This is retry state, not a permanent cache
of every Actions run.

For example, the delivered regression fixture discovers 100 completed runs.
Its first pass reads 54 before exhausting the budget. An intervening API
outage leaves those 54 saved. The next successful pass fetches the remaining
46 jobs responses and reports all 100 runs and jobs with 52 API calls. The
fixture's counts depend on its discovery pages; they are not a fixed jobs
allowance for a live pass.

### Budgets and configuration

No new operator flag or environment variable enables reuse. It is automatic
in the Doctor timer and uses the existing Redis state. The reader's current
code defaults are:

| Reader input | Default | Meaning |
|---|---|---|
| `budget` | `(60, 25)` | At most 60 API calls and a 25 second deadline per read |
| Jobs pool | Six workers | Concurrent requests share the call and time budget |
| `known` | `None` | Completed run records supplied by the timer on retries |
| `pending` | `None` | Previously unfinished runs to look up if discovery missed them |

For a reviewed reader integration, `read(since_ms, now_ms,
known=previous_completed, pending=unfinished_ids, budget=(60, 25))` preserves
these defaults explicitly. `known` is keyed by string run id, for example:

```json
{
  "123456": {
    "status": "completed",
    "run_attempt": 1,
    "jobs": [{
      "id": 987654,
      "name": "lint",
      "status": "completed",
      "labels": ["ubuntu-latest"],
      "created_at": "2026-10-18T12:00:00Z",
      "started_at": "2026-10-18T12:00:01Z",
      "completed_at": "2026-10-18T12:00:10Z"
    }]
  }
}
```

This illustrates the internal input; operators should let the timer manage
it. Changing the default budget or pool requires a code change through CI.
Discovery, pagination, pending lookups and fresh jobs requests all consume
calls. A cold window can still be incomplete, and continuous arrivals or
active jobs can consume the budget faster than retry progress accumulates.
Reuse makes a bounded backlog converge when enough capacity remains; it does
not guarantee completion for unbounded traffic or an unavailable API.

### Long gaps read in bounded slices

The timer keeps the end of its last complete read as `last` in the Doctor's
`ci-speed` Redis record. Each tick reads one slice, from `last` to whichever
comes first: ten minutes after `last` (`SPEED_SLICE_MINUTES`) or the present.
A Doctor with no saved `last` starts one minute before the present. A long
gap, such as a tick outage overnight, is therefore never read as one window
that grows with every pass: each pass discovers at most the runs created in
one ten minute slice, plus pending runs and, once the slice reaches the
present, the runs listed by active status.

| Slice read | `last` afterwards | `pending` afterwards | Saved completed jobs | Action line status |
|---|---|---|---|---|
| Complete, slice ends before the present | Slice end | Unfinished runs of this slice | Cleared | `catching up` |
| Complete, slice reaches the present | The present | Unfinished runs of this slice | Cleared | `complete` |
| Incomplete, any slice | Unchanged | Unchanged | Merged with this pass's completed runs | `incomplete: Actions API read failed: ...` |

A slice that ends before the present lists only its `created` window. The
active status lists and their settle reads run only on the slice that reaches
the present, because an earlier slice cannot see runs that are active now.
Unfinished runs of a complete slice become `pending` and are looked up by id
on the next pass.

Every pass moves the slice ten minutes while the present moves one tick, so a
gap of N minutes reaches the present after about N / 9 complete passes at the
minute cadence. The delivered regression starts 200 minutes behind with five
runs a minute and 42 active runs: the first pass reports `catching up`, every
pass discovers at most one slice's 51 runs plus the 42 active runs, and the
test requires `complete` on every read from a start tick below 35 through the
last tick, a looser bound than the 22 passes the estimate gives.

A slice whose own runs exceed the call budget still finishes when the budget
runs out during the jobs requests: the completed jobs already read are saved, as
described above, and the next pass reuses them. When the budget runs out while
the slice's run lists or pending lookups are still being read, no jobs were
read and nothing is saved, so the next pass repeats the same slice from the
start.

API failures keep their existing text and behavior: the read reports
`incomplete`, raises the `CI speed API read is incomplete` finding unless a
[GitHub incident holds findings](#github-incident-holds-and-grouped-findings), and retries the same slice. A `catching up`
line is a successful read and raises no read failure finding. The record
reports `complete` as true only on a complete read that reaches the present.

Runner wait and tier time crossings are judged on every slice, including
`catching up` slices. The timer groups them into the detection window that
contains the present, not the window in which the runs were created, so a
catch up after an outage can notify both masters of findings about runs
created hours earlier. Their evidence names the runs, so compare each run's
creation time with the outage before acting on such a finding.

Once a master gives a runner wait or tier time finding a verdict, new runs in
the same pool or tier stay silent while the worst finished run is at or under
the judged worst plus 20 percent (`GROWTH_MARGIN` in the CI speed detector).
A worse run past that margin, or the end of the verdict cooldown, sends the
finding once per verdict; later runs stay silent until a new verdict.

The ten minute slice is a module constant in the Doctor loop. No flag or
environment variable changes it; a change goes through code and CI.

### Active run lists whose count lags

Besides the `created` window list, a read that reaches the present also lists
runs by each active status: `queued`, `in_progress`, `waiting`, `pending` and
`requested`. GitHub's status filtered `total_count` can lag the list rows by a
few seconds. It still counts a run that already left the status, for example a
Tests run that moved from `queued` to `completed`, while the rows no longer
return it. Read only probes on 19 October 2026 showed the count matching the
rows again within one to five seconds of re-reading.

The reader therefore re-reads a short active status list before it reports
incomplete:

1. The first read returns fewer rows than `total_count` on a single page.
2. The reader retries at once from page 1.
3. If the list is still short, it makes up to `SETTLE_READS` (4) more reads,
   pausing one second before each.
4. The read completes as soon as one read returns as many rows as its count.
   A list still short after the last read raises the pagination error with
   the endpoint, page, rows and total of that last read.

A single short status list therefore costs at most six API calls and four
seconds of waiting, both counted against the read's call and time budget.
Settle reads apply only where the count is known to lag:

| List | Retries when short |
|---|---|
| Active status list, single page | One immediate retry, then up to four reads one second apart |
| Active status list, more than one page | One immediate retry, no settle reads |
| `created` window list | One immediate retry, no settle reads |
| Jobs of a run (`filter=latest`) and one run attempt's jobs | One immediate retry, no settle reads |

A settle read is skipped when two seconds or less of the read's deadline
remain; the read then reports incomplete instead of exhausting its budget on
pauses. Historical slices, the windows the timer reads while `catching up`,
and Doctor measure windows do not list active statuses, so they make no settle
reads.

An earlier rule from
[pull request 4448](https://github.com/the-cloud-clockwork/agentihooks/pull/4448)
still applies inside every read: when `total_count` changes between pages of
one read, the list is accepted once its last page is short, and rows are
deduplicated by id.

`SETTLE_READS`, the one second pause and the two second margin are module
constants in the Doctor CI speed reader. No flag or environment variable
changes them; a change goes through code and CI. A lagging count
that settles leaves no trace in the action line: the read reports
`complete` with the same counts as any other complete read.

### Which runs count toward tier wall time

The `ci tier wall time` finding measures how long a workflow run took on the
pull request tier (`pull_request` event) or the queue tier (`merge_group`
event). Runs of other events are not measured. A pull request run is measured
only when it has a `Gate — Required` job or runs
`.github/workflows/test.yml`.

A run is judged once, after GitHub reports its status as `completed`, and
only when its conclusion is `success` or `failure`:

| Run status and conclusion | Tier wall time finding |
|---|---|
| `completed`, `success` | Judged |
| `completed`, `failure` | Judged |
| `completed`, `cancelled`, including a run cancelled because a newer push superseded it | Skipped |
| `completed`, `skipped`, `neutral`, `timed_out`, `startup_failure`, `action_required`, `stale` or no conclusion | Skipped |
| `queued`, `in_progress` or any other unfinished status | Not judged yet; the run stays pending and is judged when a later pass reads it completed |

A cancelled run's elapsed time measures how long it ran before the newer push
replaced it, not how long the tier takes, so it raises no finding. The
`ci runner wait` finding follows the same rule: started jobs of a completed
run count toward it only when the run's conclusion is `success` or
`failure`. The `ci queue age unconfirmed` finding, for jobs with no confirmed
start, does not use the run conclusion.

Wall time runs from the earliest job creation in the run to the latest
`Gate — Required` completion. A completed run with no completed gate job ends
at its latest job completion instead. A completed run with no completed gate
job and no job completion time at all has no wall time: the detector raises
no finding for it and never substitutes the read time as its end. A finding
needs more than 15 minutes (`WALL_MS`, 900000 milliseconds); exactly 15
minutes raises none.

The detector checks these in order, and the first that applies decides:

| Order | Run shape | Wall time |
|---|---|---|
| 1 | Event other than `pull_request` or `merge_group`, or no jobs | None |
| 2 | Completed with a conclusion outside `success` and `failure` | None |
| 3 | Pull request run with no `Gate — Required` job that does not run `.github/workflows/test.yml` | None |
| 4 | At least one completed `Gate — Required` job | Earliest job creation to latest gate completion |
| 5 | Completed, no completed gate, at least one completed job | Earliest job creation to latest job completion |
| 6 | Completed, no completed gate, no completed job | None |

Each judged run over 15 minutes adds one evidence line naming its conclusion:

```text
run 39788224362, tier pull_request, conclusion success, wall time 1223 seconds
```

The timer groups the runs of each tier into one finding per detection window,
`ci-tier-wall-time/pull_request` or `ci-tier-wall-time/merge_group`. A notice
to the masters reads, for example:

```text
- ci-tier-wall-time/pull_request: pull request tier took up to 20.38 minutes in 1 run. Evidence: 1 run, pull request, worst 1223 seconds, median 1223 seconds, runs 39788224362; run 39788224362, tier pull_request, conclusion success, wall time 1223 seconds
```

The counted conclusions (`COUNTED`) and the threshold are module constants in
the Doctor CI speed detector. No flag or environment variable changes them; a
change goes through code and CI.

To check a run named in a finding, read its status and conclusion:

```bash
gh api repos/the-cloud-clockwork/agentihooks/actions/runs/<run id> \
  --jq '{event, status, conclusion, created_at, updated_at}'
```

| Symptom | Interpretation and action |
|---|---|
| A finding's evidence names a run whose conclusion is now `cancelled` | Read the conclusion the evidence states. A notice written before the detector judged only completed runs could name a run as `in_progress` or `queued` that was cancelled later; a current notice names only `success` or `failure`. |
| A superseded pull request run raises no finding though it ran over 15 minutes | Expected: its conclusion is `cancelled`. Measure the run that replaced it. |
| A run over 15 minutes raises no finding yet | Check its status. An unfinished run is judged when a later pass reads it completed. |
| A pull request run over 15 minutes never raises a finding | Check that it has a `Gate — Required` job or runs the `.github/workflows/test.yml` workflow. |
| A completed `success` or `failure` run raises no finding though its jobs were created long ago | Check that some job carries `completed_at`. With none, row 6 of the order above applies and the run has no wall time. |

#### Test coverage of the wall time order

Each row of the order above has a test in the Doctor CI speed detector tests
(`tests/doctor/test_ci_speed.py`) that reaches it on every run. The test for
a run reaching a later row must give the run a conclusion that passes the
earlier rows. A completed run with no conclusion stops at row 2 and never
reaches rows 4 to 6, so a fixture that leaves the conclusion out tests row 2
whatever its name says.

| Test | Run it builds | Row it reaches |
|---|---|---|
| `test_a_completed_run_without_any_completion_has_no_invented_wall_time`, once with `success` and once with `failure` | Completed `merge_group` run, one job created 901 seconds before the read, no completion time | 6: no wall time, no finding |
| `test_a_completed_gate_stops_wall_time_before_later_jobs_finish` | Completed `success` pull request run; a job created 1200 seconds before the read that completes at the read; a gate created 400 seconds before the read that completes 300 seconds before it | 4: 900 seconds from first creation to gate end, not over 15 minutes, no finding |

[Pull request 4760](https://github.com/the-cloud-clockwork/agentihooks/pull/4760)
added row 2. Both tests above then built their run without a conclusion, so
they returned at row 2. Other tests still reached row 4; no test reached
row 6's return. The dev push of pull request 4760, commit
`aa718a83`, failed `coverage-ratchet` in
[run 39258465406](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39258465406)
with one line its base `6b99f008` ran and no head test ran: the row 6 return
in `scripts/doctor/ci_speed.py`. The next dev push,
[run 39287154187](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39287154187)
on commit `47913605`, failed the ratchet on the same line. The loss followed
from the fixtures, not from test timing: every run of the suite after pull
request 4760 skipped that line.

[Pull request 4816](https://github.com/the-cloud-clockwork/agentihooks/pull/4816)
merged on 19 October 2026 and changed only the tests: the row 6 test now runs
once per counted conclusion, `success` and `failure`, and the gate test
carries `success`, so the gate end is again what keeps it under budget. The
detector is unchanged. The dev push of its merge, commit `3f70666b`, passed
`coverage-ratchet` in
[run 39293539609](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39293539609).

When the ratchet names a line in the Doctor CI speed detector, read
`report.txt` in the run's `coverage-ratchet` artifact for the file and line,
then find the test meant to reach it and check that its run passes every
earlier check of the order:

```bash
gh run download <run id> --repo the-cloud-clockwork/agentihooks \
  --name coverage-ratchet --dir coverage-ratchet
cat coverage-ratchet/report.txt
```

Fix it by giving that test's run the fields the earlier rows need, through a
normal pull request; never exclude the line. The ratchet's messages and
baseline lookup are described in
[Coverage grading](reference/delivery-tiers.md#coverage-grading).

### Measure a CI run and its class over a window

`agentihooks doctor <slug> measure FINDING` reads CI speed data directly for
`ci-tier-wall-time`, `ci-runner-wait` and `ci-queue-age-unconfirmed` targets.
Use the watched swarm or its linked Doctor ledger as `<slug>`. The command
requires that Doctor pairing and access to the repository's Actions API
through the existing authenticated `gh` installation.

A run target prints that attempt's own value in whole seconds, followed by
its class summary. It reads the named attempt even when that run falls
outside the summary window:

```bash
agentihooks doctor rig-grade-swarm measure \
  ci-tier-wall-time/39356970006-1
agentihooks doctor rig-grade-swarm measure \
  'ci-runner-wait/39280699907-1-["anton-oss-light"]'
```

The delivery proof recorded first lines of
`ci-tier-wall-time/39356970006-1 952` and
`ci-runner-wait/39280699907-1-["anton-oss-light"] 26`.
These are historical readings, not expected values for current traffic. A
runner wait target reports the longest confirmed wait among jobs on that
exact label set. Without labels, a run target reports its longest wait and
prints summaries for every label set in the window. Quote JSON label sets
so the shell preserves the double quotes. For a run target, copy the sorted
label set from the finding.

Use a grouped target to measure one tier or label set, or a bare class name
to print every scope present in the window:

```bash
agentihooks doctor rig-grade-swarm measure ci-tier-wall-time/pull_request
agentihooks doctor rig-grade-swarm measure ci-tier-wall-time/merge_group
agentihooks doctor rig-grade-swarm measure \
  'ci-runner-wait/["anton-oss-light"]'
agentihooks doctor rig-grade-swarm measure ci-tier-wall-time
agentihooks doctor rig-grade-swarm measure ci-runner-wait
agentihooks doctor rig-grade-swarm measure ci-queue-age-unconfirmed
```

Tier names in targets are `pull_request` and `merge_group`; output names them
`pull request` and `queue`. Grouped runner targets sort and deduplicate labels
and require an exact label set, not a match on one label within a larger set.

Notices sent before pull request 5715 named grouped findings with the window
start in milliseconds ahead of the scope. Measure accepts those ids as written
and reads the same label set or tier as the stable id, over the same default
or `--since`/`--until` window; the window start in the id selects nothing:

```bash
agentihooks doctor rig-grade-swarm measure \
  'ci-runner-wait/1792617600000-["anton-oss"]'
agentihooks doctor rig-grade-swarm measure \
  ci-tier-wall-time/1792617600000-merge_group
```

Both print the same class line as the stable ids
`ci-runner-wait/["anton-oss"]` and `ci-tier-wall-time/merge_group`, which
begin `ci-runner-wait anton-oss, window ...` and
`ci-tier-wall-time queue, window ...`. The parser tries the target forms in this
order:

| Target subject | Read as | Example |
|---|---|---|
| Empty | Every scope of the class | `ci-runner-wait` |
| Tier name, wall time class only | That tier | `ci-tier-wall-time/pull_request` |
| JSON list of label names, runner and queue age classes only | That exact label set; `[]` is `unassigned` | `ci-queue-age-unconfirmed/[]` |
| Digits, a dash, then one of the two forms above | The same tier or label set; the leading number is ignored | `ci-tier-wall-time/1792617600000-merge_group` |
| `<run>-<attempt>`, optionally `-<label set>` | That run attempt's own value, then its class summary | `ci-tier-wall-time/39356970006-1` |

#### Window and summary rules

The default summary covers the hour ending when the command starts. Set both
`--since` and `--until` to compare two equal windows around a fix's application:

```bash
agentihooks doctor rig-grade-swarm measure ci-tier-wall-time/merge_group \
  --since 2026-10-20T08:00:00Z --until 2026-10-20T09:00:00Z
agentihooks doctor rig-grade-swarm measure ci-tier-wall-time/merge_group \
  --since 2026-10-20T11:00:00Z --until 2026-10-20T12:00:00Z
```

These illustrate equal one hour bounds; choose bounds around the actual
application and retain both commands and outputs with the task proof. Times
must parse as ISO timestamps, the start must precede the end and the end
must not be in the future. Use an explicit UTC zone as above.

A class line has this form; the numbers here illustrate the format:

```text
ci-tier-wall-time queue, window 2026-10-20T08:00:00Z to 2026-10-20T09:00:00Z: 2 of 3 runs over 900 seconds, median 952 seconds, worst 1100 seconds
```

The window selects runs by creation time through the CI speed reader. The
measure read uses `active=False`: it does not add older active runs through
the timer's active status discovery. It reads the discovered runs' current
state, so an unfinished run can change when the same window is read later.
This is a window count, not a count of stored findings or an automatically
normalized per hour rate.

| Class | One sample per run and scope | Over threshold |
|---|---|---|
| `ci-tier-wall-time` | Wall time for the run's eligible tier | Strictly more than 900 seconds |
| `ci-runner-wait` | Longest creation to confirmed start wait for each exact label set | Strictly more than 300 seconds |
| `ci-queue-age-unconfirmed` | Longest age for jobs without a confirmed start on each exact label set; ends at job completion if present, otherwise the command's read time | Strictly more than 900 seconds |

All measurable samples contribute to the denominator, median and worst,
including values below threshold. Counts compare milliseconds before display
rounding. Seconds are truncated; for an even sample count the median is the
lower middle sample. Multiple jobs on one label set in one run contribute
one longest wait, not one sample per job. Thus a run can contribute once to
each of several label set summaries.

Wall time uses the eligibility and endpoints described in
[Which runs count toward tier wall time](#which-runs-count-toward-tier-wall-time).
Explicit measure also permits provisional wall time for unfinished runs,
ending at the current time if there is no completed gate. The detector waits
until completion before judging a wall time finding. Wait measurement reads
job timing directly; it does not apply the detector's completed run conclusion
filter to confirmed waits.

A finished run's recorded duration cannot improve after a fix. Its value
checks the original evidence. Compare the same class and scope over equal
before and after windows to assess the fix, and retain sample counts so a
quiet window is distinguishable from faster CI.

#### Configuration, refusals and delivery proof

No new environment variable enables measurement. Bounds are command options;
thresholds come from the CI speed detector constants. The measure's window
read budget is `WINDOW_BUDGET = (2000, 600)`: at most 2000 API calls and a
600 second deadline. This differs from the timer's per pass budget above;
changing either requires a reviewed code change.

| Result | Meaning and action |
|---|---|
| `has no tier wall time` | The attempt has no eligible wall time, for example a completed cancelled run or missing timing data. Check the run's event, conclusion and job endpoints. |
| `unreadable` | The attempt lookup failed. Check Actions API access and availability; do not record zero. |
| `has no job on runner labels` or `match no job in the window` | The requested set has no matching measurable jobs for the run, or no matching jobs in the window. Use the reported known label sets and check the bounds. |
| Window read error or incomplete snapshot | The command refuses the class result. A run value may already have printed; it does not establish a complete class read. |
| `0 of 0 runs over ...` | No measurable samples for the selected tier or label set, or no scopes for a bare class. A label set can have jobs but no confirmed waits for `ci-runner-wait`, or no unconfirmed jobs for `ci-queue-age-unconfirmed`. Median and worst are omitted. This is no exposure, not evidence of improvement. |
| `<finding> names no run attempt, runner label set or tier: ...` | The subject matches none of the target forms, and the command exits 1 before reading CI. A tier under a runner class (`ci-runner-wait/pull_request`), a label set under the wall time class, an event other than the two tiers (`ci-tier-wall-time/1792617600000-push`) and unbalanced JSON are refused this way. Copy the id from the notice. |
| `<finding> names no run attempt, runner label set or tier: runner labels [1, "a"] are not a list of names` | The JSON list holds something other than label strings. Quote the label set exactly as the notice prints it. |

[Pull request 5076](https://github.com/the-cloud-clockwork/agentihooks/pull/5076)
delivered this measurement path. Its source proof reported 818 of 818 recorded
CI speed findings printing zero under the old generic detector collection.
The [red CI run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39365602865)
failed on that behavior; the
[green CI run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39367721363)
passed the fix and mutation checks. The two historical run readings above
verify the new path; they do not claim a reduction in CI duration. An
unreadable or unmeasurable run is refused instead of becoming a false zero.

### Confirmed runner waits and unconfirmed queue age

The Doctor checks old queued job snapshots before calling them runner waits.
A job has a confirmed start when it has `started_at` and either its status is
`in_progress` or `completed`, or it has a nonempty `runner_name`. A queued
status with both a runner name and a start timestamp therefore counts as
started. A timestamp alone on a queued job does not confirm pickup.

For active jobs without a confirmed start, the reader requests the single
job endpoint once their age exceeds five minutes. A successful response
replaces the snapshot row before findings are calculated. Up to 20 jobs are
reread per pass, sharing the reader's API and time budget. Failed requests
and candidates beyond that cap contribute to `queued jobs not reread` in
the timer status line. That count describes missing rereads, not runner
shortage; a successful reread can still leave a job unconfirmed.

| Evidence | Result |
|---|---|
| Confirmed start within five minutes of creation | No runner wait |
| Confirmed start more than five minutes after creation | Eligible for `ci runner wait`, once the run completes with `success` or `failure` |
| No confirmed start, age at most 15 minutes | No queue age finding |
| No confirmed start, age more than 15 minutes | Eligible for `ci queue age unconfirmed`; elapsed time ends at the read time |

Exactly five minutes is below the runner wait trigger; exactly 15 minutes is
below the unconfirmed age trigger. Unconfirmed age does not establish a
runner supply problem. When the same run attempt and label set already has
a confirmed long wait, that wait takes precedence over its unconfirmed age.
The timer aggregates findings across runs; evidence names the runs, label
sets, affected jobs, longest wait and median wait.

#### One finding per wait

A run attempt and label set yields at most one CI speed finding for a slow
pickup. When any of its jobs has a confirmed start more than five minutes
after creation, the detector raises no `ci queue age unconfirmed` finding for
that run attempt and label set, however old its still queued siblings are.
The confirmed wait alone stands for the group, so the masters judge one
finding for one wait.

The suppression holds whenever the confirmed wait is present in the read,
including while the run is still in progress and the `ci runner wait`
finding itself is not yet judged. Such a group raises nothing until the run
completes with `success` or `failure`, then raises the runner wait. A
confirmed wait on one label set does not suppress queue age on another label
set or another run attempt.

The 15 minute unconfirmed threshold (`UNCONFIRMED_WAIT_MS`) is the five
minute runner wait trigger (`SHORT_WAIT_MS`) plus a fixed ten minute
allowance for one default Doctor pass.
A queued job that the next pass reads as started therefore raises a runner
wait, or nothing, instead of a queue age finding that the Doctor retracts
minutes later.

| Jobs in one run attempt and label set at the read | Findings |
|---|---|
| One job confirmed after 304 seconds, one still queued at 936 seconds, run completed `success` | `ci runner wait` only |
| The same jobs, run still `in_progress` | None yet |
| One job still queued at 900 seconds or less, nothing confirmed | None |
| One job still queued at 901 seconds, nothing confirmed | `ci queue age unconfirmed`, measure 901 |

The first row comes from the regression fixture: run `39278021878`, label
set `anton-oss-light`, read at `15:37:32Z`. The late job was created at
`15:31:56Z` and started at `15:37:00Z`; the sibling was created at
`15:21:56Z` and is still queued.

A queue age finding raised before a sibling confirmed is retracted on the
pass that reads the confirmation. When any job of the run attempt and label
set has a confirmed start over five minutes, the timer removes that run
attempt from the `ci-queue-age-unconfirmed/<labels>` group and keeps the
runner wait. The group finding is retracted, with the notice described
below, once no run is left in it.

#### Inspect a named job

From the watched repository, replace the example numbers with the run and
job identifiers in the finding:

```bash
run_id=39278021878
job_id=123456789
repo=the-cloud-clockwork/agentihooks
gh api "repos/$repo/actions/runs/$run_id/jobs?filter=latest" \
  --jq '.jobs[] | {id, name, status, runner_name, labels, created_at, started_at}'
gh api "repos/$repo/actions/jobs/$job_id" \
  --jq '{id, status, runner_name, created_at, started_at, completed_at}'
```

For example, a queued snapshot created at `12:00:00Z` reread at `12:06:00Z`
may return `started_at=12:00:06Z` and a runner name. Its pickup took six
seconds, so it raises no runner wait. If the reread still has no confirmed
start, it remains unconfirmed; after `12:15:00Z` its queue age can qualify
without asserting a runner wait.

A workflow concurrency hold can leave a run `pending` with an empty jobs
response. The recorded boundary in [pull request 4835](https://github.com/the-cloud-clockwork/agentihooks/pull/4835)
was run `39287956231`, held by `promotion-dev`, whose jobs API returned
`{"jobs":[],"total_count":0}`. With no job, the detector raises no runner
wait. It does not label workflow or job concurrency holds or diagnose their
cause; inspect the workflow's concurrency configuration and Actions state.
Runner lane limits are unchanged by this confirmation behavior.

#### Retractions, configuration and troubleshooting

A corrected read can supersede an earlier finding. All jobs in a run attempt
and label set confirmed within five minutes clear its runner wait and
unconfirmed age entries. A confirmed long wait supersedes its unconfirmed
age entry while preserving the real wait. The timer prunes corrected members
from its aggregates and retracts stored findings that no longer apply. It
removes their finding detail, adds `retracted_at` to an existing verdict and
sends an FYI notice to both the watched master and the Doctor master:

```text
Retracted Doctor findings on the swarm rig-grade-swarm: a corrected read of their jobs supersedes them.
```

The status line reports the number actually retracted. Historical notices
remain historical evidence; use the corrected finding and retraction notice
when judging the current state.

Confirmation is automatic. There is no enable switch or environment override.
`SHORT_WAIT_MS` is 300000, `UNCONFIRMED_WAIT_MS` is 900000 and `REREADS` is 20;
these are code constants changed through CI. The existing
[reader budgets](#budgets-and-configuration) apply to rereads too.

| Symptom | Check and action |
|---|---|
| A queued snapshot suggests a long wait | Read the single job endpoint and compare creation, start and runner assignment before attributing it to runners. |
| `queued jobs not reread` is nonzero | Check the read error and API budget; later passes can reread candidates. Do not interpret the count as confirmed waits. |
| Queue age appears without a runner wait | Expected when pickup is unconfirmed; inspect current Actions state and concurrency configuration. |
| A corrected fast start still has an older notice | Check the later retraction notice and current finding; a grouped finding can remain while other members still qualify. |

#### Delivery evidence

[Pull request 4835](https://github.com/the-cloud-clockwork/agentihooks/pull/4835)
merged on 19 October 2026 and was applied at 20:40:31 UTC. Its recorded stale
snapshot regression failed in [red Proofs run 39289504095](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39289504095):
a job started in seconds had raised a 336 second runner wait. The fix passed
[Tests run 39292565892](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39292565892)
and [mutation run 39292554608](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39292554608).

The [source task's measurement](https://github.com/the-cloud-clockwork/agentihooks/issues/4834)
compared two hour windows on 19 October. From 15:00 to 17:00 UTC, 114 of 124
runner wait findings referred to job groups whose every job started within
60 seconds by the jobs API: 57 false findings per hour. From 20:41 to 22:41 UTC,
after application, eight runner wait findings remained and zero were in that
false class: 0 per hour. The eight retained findings had confirmed waits of
306 to 696 seconds. This measures removal of false findings, not increased
runner capacity.

[Pull request 5112](https://github.com/the-cloud-clockwork/agentihooks/pull/5112),
for [issue 5109](https://github.com/the-cloud-clockwork/agentihooks/issues/5109),
merged on 20 October 2026 at 06:48 UTC and was applied at 07:37 UTC. It added
the confirmed wait precedence and raised the unconfirmed threshold from five
to 15 minutes. Before it, in the hour from 20:41 UTC on 19 October, five
unconfirmed queue age findings were raised and all five retracted within
about five minutes once their jobs started: runs 39323176234, 39323181003,
39325949794, 39328650183 and 39328654494. Four of those runs also carried a
confirmed runner wait for the same jobs. With only the new tests pushed, the
regression tests failed in
[red Proofs run 39370571622](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39370571622):
a confirmed wait with a queued sibling raised both findings, and a 336 second
unconfirmed job raised queue age. The fix passed
[Tests run 39373027273](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39373027273)
and [mutation run 39373022081](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39373022081).
The source task targeted zero retracted queue age findings per hour; no after
window count was recorded on it.

### GitHub incident holds and grouped findings

Two rules keep CI speed findings to judgments a master can act on. While GitHub
itself reports an unresolved incident affecting Actions, the CI speed pass
reads runs but raises no findings. Outside an incident, crossings of the same
class on the same label set or tier within one Doctor pass window arrive as one
finding that names every run, instead of one finding per run.

#### Which incidents hold findings

Every pass reads GitHub's status page,
`https://www.githubstatus.com/api/v2/incidents/unresolved.json`, with a ten
second timeout. An unresolved incident holds findings when one of its
components is named exactly `Actions`, or when its name contains the word
`Actions`; some Actions incidents list no component and name Actions only in
their title. An incident that affects only Pages, Webhooks or another component
holds nothing. The incident's start is its `started_at`, or its `created_at`
when GitHub gives no start.

The timer records each incident in the `incidents` field of the Doctor's
`ci-speed` Redis record. An incident is open while every successful read lists
it, and closes, with an end time of that pass, on the first successful read
that no longer lists it. Closed incidents are kept for 24 hours (`KEEP_MS`) so
later runs can still be labelled against their window. An incident that GitHub
lists again after it closed reopens under the same id and holds again.

A status page read that fails, for a network error, a timeout or a body that is
not the expected JSON, never holds findings and changes no recorded incident:
open incidents stay open and none is closed. The pass then raises findings as
if no incident were open.

#### What a hold does

While at least one open incident is listed by the current read:

| Part of the pass | During the hold |
|---|---|
| Actions run and jobs read | Unchanged: runs, jobs and API calls are read and counted, and the window advances |
| `ci runner wait`, `ci queue age unconfirmed`, `ci tier wall time` | Not raised; this pass's crossings are not added to any group |
| `ci skipped record lag` | Not raised |
| `CI speed API read is incomplete` | Not raised, even when the read fails |
| Retractions of earlier findings | Unchanged: a corrected read still retracts a superseded finding |
| Notice to the masters | One FYI notice per incident, to both masters |

The notice reaches the watched swarm's master and the Doctor master once per
incident, as an FYI notice that needs no reply. On the 19 October incident it
read:

```text
Doctor CI speed findings on the swarm rig-grade-swarm are held: GitHub reports an unresolved incident affecting Actions, Degraded availability for GitHub Actions, GitHub Pages and Webhooks, since 19 October 15:49 UTC. https://stspg.io/nrv2k8s68bwn Runs are still read and counted; findings resume when it resolves, and runs with jobs created during it are labelled.
```

An incident that reopens is not announced again. Each held pass ends its
action line with one suffix per open incident, and reports 0 crossings:

```text
doctor CI speed: complete; 20 runs read of 20 discovered, ... 0 crossings, ... queued jobs not reread; findings held during GitHub incident Degraded availability for GitHub Actions, GitHub Pages and Webhooks
```

Crossings of runs that finished during the hold are dropped, not stored for
later. A run still unfinished when its slice completes stays pending and is
read again, so a run queued during the incident and judged after it resolves
can still raise a finding.

#### After an incident resolves

The first pass whose successful read no longer lists the incident raises
findings again. A grouped finding with members whose jobs were created between
an incident's start and its end, or the present while it is open, carries an
extra evidence line naming how many runs and which incidents:

```text
5 of these runs had jobs created during the GitHub incident Degraded availability for GitHub Actions, GitHub Pages and Webhooks
```

Weigh such runs against the incident before reading them as a runner or tier
problem.

#### One finding per class and label set or tier per pass

Runner wait and queue age crossings are grouped by their runner label set, tier
wall time crossings by their tier, pull request or queue. Each group is one
finding per Doctor pass window. The window is `AGENTIHOOKS_DOCTOR_INTERVAL_MINUTES`
wide (default 10, see
[Doctor timer pass](pillars/swarm.md#doctor-timer-pass)) and aligned to
multiples of that width in UTC. Finding ids name the class and the scope only:

| Class | Grouped by | Example id |
|---|---|---|
| `ci runner wait` | Runner label set | `ci-runner-wait/["anton-oss", "self-hosted"]` |
| `ci queue age unconfirmed` | Runner label set | `ci-queue-age-unconfirmed/["anton-oss", "self-hosted"]` |
| `ci tier wall time` | Tier | `ci-tier-wall-time/pull_request`, `ci-tier-wall-time/merge_group` |

The summary names the scope, the worst measure in minutes and the run count.
The first evidence line names the run count, the scope, the worst and median
measure in seconds and every run id, ordered by run id and attempt. One line per
run follows, after the incident line when there is one. Ten queued runs on one
label set in one pass give, for example:

```text
- ci-queue-age-unconfirmed/["anton-oss", "self-hosted"]: anton-oss, self-hosted jobs read as queued up to 8.00 minutes in 10 runs. Evidence: 10 runs, anton-oss, self-hosted, worst 480 seconds, median 330.0 seconds, runs 1, 2, 3, 4, 5, 6, 7, 8, 9, 10; ...
```

A rerun appears as `<run id> attempt <n>`. The finding's measure is the worst
member's measure. A later run that crosses in the same window joins the group
and grows its evidence without another notice. A new window starts the group
afresh under the same id, so one wait that spans a window boundary stays one
finding with one notice. Once a master gives the finding a verdict, the growth
margin described in [Long gaps read in bounded slices](#long-gaps-read-in-bounded-slices)
decides whether it is sent again. A corrected read removes a superseded run
from its group, and the group is retracted once no run is left; see
[Retractions, configuration and troubleshooting](#retractions-configuration-and-troubleshooting).

#### One id across windows and verdicts

The timer keeps one group per id in the `groups` field of the Doctor's
`ci-speed` Redis record, together with the window it was last filled in, and
drops groups more than one window old. When a crossing arrives in a later
window, the group under that id is replaced: its members from the earlier
window are dropped and the new window's runs start it again. Only groups filled
in the current window are raised. The id itself does
not change, so a verdict a master gives in one window still names the finding
the next window raises.

A verdict of any value (`false-positive`, `early-real`, `established`,
`insufficient-evidence` or `resolved`) covers every finding of the same class
and label set or tier. The comparison drops a leading window start, so a
verdict recorded on an id such as `ci-runner-wait/1792617600000-["anton-oss"]`,
sent before pull request 5715, still covers `ci-runner-wait/["anton-oss"]`. It
does not cover another tier or another label set: a verdict on
`ci-tier-wall-time/merge_group` leaves `ci-tier-wall-time/pull_request`
unjudged, and a verdict on `["a"]` leaves `["a", "b"]` unjudged.

Within the verdict cooldown, a covered finding is dropped from the pass's
recorded findings and keyed notices while its worst settled measure stays at or
under the judged worst plus the growth margin. The judged worst is the largest
measure among the verdicts of any value on the same scope given no earlier than
24 hours before this verdict (`JUDGED_SPAN_MS` in the CI speed detector), later
verdicts and old window ids included. Members count as settled or open:

| Member | State | Counts toward the settled worst |
|---|---|---|
| `ci runner wait` crossing | Settled: the job started, so its wait no longer changes | Yes |
| `ci tier wall time` crossing of a completed run | Settled | Yes |
| `ci tier wall time` crossing of a run that is not completed and has no completed `Gate — Required` job | Open | No |
| `ci queue age unconfirmed` crossing | Open: its age grows with every pass until a job starts | No |

The tier wall time detector raises only completed runs, so its members are
settled in practice; the open rule covers a group kept from code that raised
running tiers. A group holding only open members has a settled worst of zero.
A queue age finding a master has judged therefore stays silent while only
its clock grows. When the queued job starts, the run joins a
`ci-runner-wait` group, a different class that the queue age verdict does not
cover.

Notices follow two paths:

| Class | What is sent to each master |
|---|---|
| `ci-runner-wait`, `ci-tier-wall-time` | Once per run: each pass sends the groups raised this pass, naming only the runs not sent to that master before. A run whose crossing joins a judged group is still sent, alone in its notice. A run already sent is never sent again, however its measure grows. |
| `ci-queue-age-unconfirmed` and the other Doctor CI speed findings | Once per notice key. Without a verdict on the exact id the key is the id; with one it is the id and the verdict's time, so a new verdict opens a new key. A verdict on an older window id still covers the stable id, but never keys its notice, because the key reads the verdict on the exact id. |

A corrected read that removes every run from a group, followed by a new
crossing that refills the group in the same pass, leaves the finding standing:
the timer retracts only ids missing from the current window's groups.

To see the groups the timer holds and their windows, read the record, a JSON
string under `<prefix>:swarm:<doctor>:ci-speed`, where the prefix is
`AGENTIHOOKS_SWARM_KEY_PREFIX` or `agentihooks`. The command needs `jq`:

```bash
doctor=rig-grade-swarm-doctor
agentihooks swarm-key "${AGENTIHOOKS_SWARM_KEY_PREFIX:-agentihooks}:swarm:$doctor:ci-speed" \
  | jq '.groups | to_entries[] | {id: .key, window: .value.window, runs: [.value.members[].run]}'
```

#### Configuration

The hold and the grouping are automatic. No flag or environment variable turns
either off. The status page address, the `Actions` component name and the 24
hour retention of closed incidents are module constants in the Doctor GitHub
status reader; the summary wording is a module constant in the Doctor CI speed
detector. A change goes through code and CI. Only the window width
follows `AGENTIHOOKS_DOCTOR_INTERVAL_MINUTES`, which also sets the time between
detection passes.

#### Inspect a hold

Read what the status page lists now and which incidents would hold:

```bash
curl -s https://www.githubstatus.com/api/v2/incidents/unresolved.json \
  | jq '.incidents[] | {id, name, status, started_at, created_at, components: [.components[].name]}'
```

Find the passes that held findings:

```bash
TZ=UTC journalctl --user -u agentihooks-swarm.service --since '-6 hours' --until now --no-pager -o cat \
  | grep --line-buffered 'rig-grade-swarm-doctor' \
  | grep --line-buffered 'findings held during GitHub incident'
```

| Symptom | Check and action |
|---|---|
| No CI speed findings during visibly slow CI | Look for the held suffix in the action line. If present, read the incident on the status page; findings resume on the first pass after GitHub resolves it. |
| A hold continues after GitHub shows the incident resolved | The unresolved list still names it, or the last reads failed. A failed read neither holds nor closes, so the next successful read that omits it ends the hold. |
| A slow CI hour raised findings although GitHub had an incident | The incident names neither an `Actions` component nor Actions in its title, or the status page could not be read. Both hold nothing by design. |
| A finding carries the incident evidence line | Some of its runs had jobs created inside the incident window. Compare those runs with the rest before acting. |
| Ten slow runs raised one finding | Expected: one finding per class and label set or tier per pass. Read the run ids in the first evidence line. |
| A second notice for the same group | For runner wait and tier wall time, a run not sent before joined the group; the notice names only that run. For queue age, a new verdict or the cooldown ending opened a new notice key. |
| A verdict was given on an id with a window start and the stable id still arrives | Check that the stable id names the same class and the same exact label set or tier; a verdict on one tier or label set never covers another. Then compare its settled worst with the judged worst plus the growth margin. |
| `measure` refuses an id copied from an old notice | Copy the whole id, quotes included, and compare it with the target forms in [Measure a CI run and its class over a window](#measure-a-ci-run-and-its-class-over-a-window). |

#### Delivery evidence

[Pull request 5080](https://github.com/the-cloud-clockwork/agentihooks/pull/5080)
merged on 20 October 2026 for
[issue 5078](https://github.com/the-cloud-clockwork/agentihooks/issues/5078).
Its source was the 19 October GitHub incident that degraded Actions, Pages and
Webhooks from 15:49 UTC: the runner wait and tier wall time detectors raised
one finding per run and label, over twenty per ten minute pass, to both
masters, about one hundred twenty CI speed findings in the incident hour. The
watched master judged thirty five of them and the Doctor master about fifty.

The [red Proofs run 39366548682](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39366548682)
ran the new tests on dev code: a recorded fixture of that incident raised
twenty per run findings, and ten runs on one label raised ten findings. The
[green Proofs run 39366593106](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39366593106)
passed with no findings during the incident and one grouped finding after it,
and [Tests run 39369093533](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39369093533)
passed every check and mutation shard. No live hour under a later Actions
incident has been measured since the merge.

Later pull requests changed the grouping:
[5715](https://github.com/the-cloud-clockwork/agentihooks/pull/5715) took the
window out of the finding id, so a group keeps its id from one window to the
next, and [5707](https://github.com/the-cloud-clockwork/agentihooks/pull/5707)
sent the hold notice as an FYI notice.

Pull request 5715 merged on 22 October 2026 for [issue
5710](https://github.com/the-cloud-clockwork/agentihooks/issues/5710). Before
it, each ten minute window minted a new runner wait or tier wall time id, so a
verdict never held into the next window and the watched master received the
same evidence two or three times in thirty minutes. The [red Proofs run
39715758369](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39715758369)
ran the new id tests on a test only branch without the fix and failed 11 tests
and 4 collections; the [green Proofs run
39717401266](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39717401266)
ran them on the pull request's branch and passed. The tests assert that two
windows with the same tier and label set yield one id, and run detector emitted
ids, stable and window prefixed, through the measure entry point.

The source task's recorded proof counted distinct runner wait and tier wall
time ids in Doctor timer notices to the masters over equal six hour windows.
The after window ran from 06:39:52 to 12:39:52 UTC on 22 October, starting with
the first tick after the watched master applied the change at 06:39:51 UTC:

| Window | Notice items | Distinct ids | Ids per hour |
|---|---|---|---|
| Six hours before the task started | 280 | 101 | 16.83 |
| Six hours after the change was applied | 76 | 5 | 0.83 |

The five ids after the change were one per runner label set or tier:
`anton-oss`, `anton-oss-batch`, `anton-oss-queue`, `merge_group` and
`pull_request`. Repeats of judged findings whose only growth was a running
clock still occurred in that window; this change did not remove them.

### Inspect and diagnose a read

Read the existing timer actions without starting another timer:

```bash
TZ=UTC journalctl --user -u agentihooks-swarm.service \
  --since '2026-10-18 12:53:00 UTC' \
  --until '2026-10-18 13:23:00 UTC' --no-pager -o cat \
  | grep --line-buffered 'rig-grade-swarm-doctor' \
  | grep --line-buffered 'doctor CI speed:'
```

Replace the Doctor swarm name and both UTC boundaries for a new measurement.
Keep the raw lines and report the number of reads as well as the number
containing the budget error. Use equal thirty minute windows and start the
after window only once the fix is applied to the running Doctor. A zero count
with no retained action lines does not demonstrate successful reads.

Actions report `runs read of ... discovered`, jobs, crossings and API calls.
Reused jobs count as read jobs even though they consumed no new jobs request.
Current actions also report retractions and queued jobs not reread. Current
window slicing can report `catching up`: that snapshot succeeded, but the
reader has not yet reached the present. It is distinct from an API failure;
see [Long gaps read in bounded slices](#long-gaps-read-in-bounded-slices).
For example, on 19 October 2026 at 11:09 UTC, after pull request 4729 merged
at 09:57 UTC and introduced the `catching up` status, the Doctor logged a
backlog slice in that day's shorter action line format, before the retraction
and reread counts were added:

```text
rig-grade-swarm-doctor: doctor CI speed: catching up; 90 runs read of 90 discovered, 1028 jobs, 3 crossings, 47 API calls
```

| Symptom | Interpretation and action |
|---|---|
| `incomplete: Actions API read failed: RuntimeError: Actions API request or time budget exhausted` | The call or time budget was reached. Compare successive run counts; completed successes remain available for retry. |
| Another `Actions API read failed: ...` error | Inspect the named request, authentication, timeout or pagination failure. Successful completed jobs remain saved; the read still reports incomplete. |
| `Actions API pagination ended before the full count: endpoint=...?status=...; page=1; rows=N; total=N+1` | A single page active list stayed one or more runs short through all six reads, or the deadline left no room for a settle read. Re-read that endpoint by hand and compare `total_count` with the rows; a count that never settles points at the Actions API, not the reader. |
| `Actions API pagination ended before the full count: ...; page=2` or higher | A multi page list stayed short after its retry. It is not settled; check whether runs arrived or left during the read and compare the next pass. |
| Rerun or active workflow fetches jobs again | Expected: reuse requires completed status and the same attempt. |
| `catching up` | A historical slice completed; later ticks continue toward the present. |
| `catching up` for more than N / 9 ticks, where N is the gap in minutes | Check the tick cadence first: slices advance one per tick, so a stalled or slow tick stretches the catch up. Then look for incomplete reads between the `catching up` lines; each one retries the same slice. |
| `runs ... discovered` keeps rising pass after pass while `catching up` | Not expected from slicing, which bounds discovery to one slice. Compare with the number of runs actually created in ten minutes of that period before suspecting the reader. |
| Backlog never clears | Compare discovery and new or active workload with remaining request capacity; do not infer completion from a large saved count. |

### Delivered proof and measurement limits

[Pull request 4547](https://github.com/the-cloud-clockwork/agentihooks/pull/4547)
merged on 18 October 2026. Its
[red run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39138882973)
showed that a second pass over 100 completed runs remained incomplete; its
[green run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39139392387)
passed with carryover. The regression checks also cover changed attempts,
active runs and preservation of successful jobs when another request fails.

[Pull request 4640](https://github.com/the-cloud-clockwork/agentihooks/pull/4640)
merged on 19 October 2026 and added the settle reads. Its
[red run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39204844366)
failed the observed shape, a `status=queued` list of six rows with a count of
seven, on the old code; its
[green run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39208181014)
passed on the merged head. The regression checks cover counts that settle
after one, two and five stale reads, a count still stale after six reads,
the deadline margin, and short multi page and job lists that are not settled.
Its source task recorded 4 pagination incomplete reads out of 17 during
18 October 2026, 12:53–13:23 UTC, after pull request 4448 applied. That is
the historical before measurement for the settle reads.

The source task recorded 13 budget exhausted reads out of 17 during
18 October 2026, 12:53–13:23 UTC. That is the historical before measurement.
The regression proves convergence for its controlled backlog; it does not
supply a comparable live thirty minute after count.

[Pull request 4729](https://github.com/the-cloud-clockwork/agentihooks/pull/4729)
merged on 19 October 2026 and added the bounded slices. Its
[red run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39224134631)
failed the 200 minute gap regression on the old code; its
[green run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39225901866)
passed on the final head. Its source task recorded the live before shape after
an overnight tick outage from `agentihooks-swarm.service` journal lines matching
`doctor CI speed`, 19 October 2026, 05:40–06:15 UTC: 9 of 15 reads
exhausted the budget and 6 failed pagination, while discovered runs grew
49, 96, 108, 189, 202, 208, 229, 301 and 305 and runs read rose only from 47
to 249 per pass. The journal command in
[Inspect and diagnose a read](#inspect-and-diagnose-a-read), with its
boundaries set to 22 October 2026, 15:00–15:30 UTC, against the running
Doctor after the merge, returned 10 reads, all `complete`, none with the budget error, the
largest discovering 16 runs. That window had no gap to catch up and is not an
equal-load comparison with the outage window.

[Pull request 4760](https://github.com/the-cloud-clockwork/agentihooks/pull/4760)
merged on 19 October 2026 and added the conclusion rule. Its source report was
pull request run 39166378179, which ended cancelled with 22 jobs cancelled
after a newer push, yet was raised as a 15.3 minute pull request tier time. Its
[red run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39237322057)
failed 22 new assertions on the old code, covering each excluded conclusion,
the missing conclusion in the evidence and a 22 job superseded run fixture;
its [green run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39237817270)
passed on the merged head.
[Pull request 5901](https://github.com/the-cloud-clockwork/agentihooks/pull/5901)
merged on 22 October 2026 and moved judging to completed runs only, so a run
is no longer judged while it is unfinished.

The source task counted tier wall time evidence lines in Doctor timer notices
to both masters and read each run's current conclusion. Over the 24 hours
from 18 October 2026, 11:00 UTC, before the merge, 16 of 134 findings were on
runs whose conclusion is now `cancelled`, run 39166378179 among them. Over
the 24 hours from 19 October 2026, 13:15 UTC, after the merge, 47 of 198
were, but none of the 198 evidence lines stated `cancelled`: they stated
`in_progress` 102 times, `queued` 38, `success` 52 and `failure` 6, so the
cancelled runs were judged while still running and cancelled afterwards.
Over the 12 hours from 22 October 2026, 14:30 UTC, after pull request 5901
applied, the notices held no tier wall time evidence lines. That window
carried no findings at all and is not an equal-load comparison.

## Delivery tiers

No pull request starts the Tests workflow: work lands on `dev` by direct push. The `dev` merge queue runs the full unit suite and test count checks on the merge group. Shard time budgets do not hold the queue.

Each integration push starts the gate: a dispatched Tests run that grades the promotion tier, including module coverage, scheduled mutation reports, image and deployment smoke checks and duration refresh. Gate runs share one `promotion-dev` concurrency group: a running run finishes, a newer gate run replaces only the pending one, and a red run holds only that pending slot. A red promotion keeps `main` unchanged while `dev` keeps merging, and the swarm promotion watch files repair work. Green promotion lets CI alone merge the graded `dev` head into `main`, tag a release and publish versioned and `:release` images. The `:dev` image remains an experimentation image.

See [Delivery tiers](/docs/reference/delivery-tiers/) for check ownership. The measurements below record earlier workflow versions; their old event assignments do not describe the current tiers. Tests and mutation runs execute in CI only.

## OCI runner migration measurements

The [Doctor measurement](https://github.com/the-cloud-clockwork/agentihooks/issues/4564#issuecomment-6252369563)
records what happened to agentihooks CI around three runner changes on
13 and 14 October 2026. Placement increased median push to `Gate Required`
time; raising runner CPU requests later reduced the merge queue median and
tail. These are historical observations of the workflow used then. Use
[Delivery tiers](reference/delivery-tiers.md) for current check ownership.

### Cohorts and measurement rules

The measurement reused the method from
[Doctor's earlier gate measurement](https://github.com/the-cloud-clockwork/agentihooks/issues/3146):
select Tests runs whose **first attempt starts** inside each named UTC window,
keep `pull_request` and `merge_group` separate, and read attempt 1 jobs.
Measure gate completion from workflow `created_at`, which is a proxy for the
push trigger rather than an observed Git push timestamp. A run can finish
after its selection window ends.

Report cohort size, completed gates, missing gates and successful gates
separately. The main p50 and p90 include completed noncancelled gates that
failed. A failed gate can finish quickly; these percentiles do not measure
time to a successful merge. Keep successful-only percentiles alongside them.
Worker image wall time is job completion minus job start; it excludes runner
pickup. Slowest unit wall time is the maximum unit job wall time per run.
Neither alone establishes the whole run's critical path.

| Comparison | Before UTC | After UTC | Window length per side |
|---|---|---|---|
| OCI placement | 13 Oct 13:10:34–19:10:34 | 13 Oct 19:10:34–14 Oct 01:10:34 | Six hours nominally; before excludes a 599 second planned cordon |
| On demand EC2 removed | 14 Oct 03:44–07:37 | 14 Oct 07:37–11:30 | 3 h 53 min |
| Runner CPU request raised | 14 Oct 07:45–11:30 | 14 Oct 11:45–15:30 | 3 h 45 min; after starts fifteen minutes after application |

All dates in this section are in 2026. The placement comparison has 21001
included seconds before and 21600 after because it excludes the planned
18:08:01–18:18 cutover. Preserve that exclusion and disclose the unequal
included durations when reusing the results.

### Placement results and cordons

[antoncore pull request 829](https://github.com/the-cloud-clockwork/antoncore/pull/829)
merged at 19:10:34 UTC on 13 October. That placement preferred OCI for `anton`
and `anton-oss`, with on demand EC2 overflow after six minutes. This describes
the intermediate migration configuration. The operator's destination was
every CI runner set on OCI, accepting slower image builds; these measurements
do not authorize moving runners back to EC2.

Times below are seconds. Each arrow reads before → after.

| Event | Cohort | Completed gates | Missing gates | Gate p50 | Gate p90 | Successful gates | Successful-only p50 / p90 |
|---|---|---|---|---|---|---|---|
| Pull request | 109 → 102 | 105 → 100 | 4 → 2 | 1076 → 2140 | 3762 → 3429 | 43 → 41 | 2574 / 4069 → 2847 / 3707 |
| Merge queue | 38 → 47 | 38 → 47 | 0 → 0 | 1637 → 3101 | 4210 → 3893 | 25 → 33 | 2272 / 4045 → 3101 / 3714 |

| Worker image event | Measured jobs | Wall p50 | Wall p90 |
|---|---|---|---|
| Pull request | 74 → 69 | 363 → 361 | 411 → 497 |
| Merge queue | 36 → 33 | 363 → 363 | 439 → 480 |

The planned 18:08 cutover is excluded from the before cohort. Two later
intervals, 19:12–19:22 and 20:05–20:15, had all EC2 CI nodes cordoned while
OCI runners were pending. **No plan was recorded for those later cordons.**
The source task records the watched master's 20:15 observation: 29 of 39
`anton-oss` runners pending for insufficient CPU on fifteen full Oracle nodes,
33 EC2 nodes cordoned, no dev merge since 17:47, and queue entries dropping
at the sixty minute check timeout.

Retain those intervals in the primary after result and report them separately:
one pull request run first started in each, with failed gates completing at
1014 and 1944 seconds respectively; no merge group run first started in
either interval. Excluding both gives 100 pull request runs, 98 completed
gates and p50 / p90 of 2175 / 3457 seconds; queue results are unchanged.
Selecting by run start does not count every already-running job affected by
the cordons.

### Hourly runner wait

The original runner wait reader reported `anton-oss` unit pickup p90 by UTC
hour, splitting wait into scale set cap, node provisioning and boot. Across
these hours it attributed wait to the runner cap, with node provisioning p90
between zero and ten seconds. Pending pods at a particular instant and this
windowed wait attribution answer different questions.

| Before hour, 13 Oct UTC | Wait p90 seconds | After hour UTC | Wait p90 seconds |
|---|---|---|---|
| 13 | 1330 | 13 Oct 19 | 1386 |
| 14 | 879 | 13 Oct 20 | 1315 |
| 15 | 368 | 13 Oct 21 | 941 |
| 16 | 345 | 13 Oct 22 | 1802 |
| 17 | 1498 | 13 Oct 23 | 1286 |
| 18 | 1951 | 14 Oct 00 | 1536 |
| 19 | 1630 | 14 Oct 01 | 1626 |

The retained whole-window p90 is 1420 → 1488 seconds, with 2219 of 2234
jobs measured before and 2126 of 2126 after. This reader was not the audited
attempt 1 gate collector: its before output also contains eighteen latest
attempt rerun jobs in hour 20 with p90 **−1297 seconds**. That is a timestamp
artifact, not negative queueing. The table omits that invalid bucket; the
quoted whole-window values remain the original report, not a recomputed,
cleaned first-attempt estimate. Do not use them as precise causal proof of
the cloud change.

### Infrastructure loss and CPU requests

Near 07:37 UTC on 14 October the operator's spot change took on demand EC2
CI nodes to zero and about ten nodes left together. Jobs on those nodes lost
runner contact. Treat that burst as infrastructure loss when interpreting
failures.

| Event around EC2 removal | Completed gates / cohort before → after | Gate p50 | Gate p90 | Slowest unit wall p50 |
|---|---|---|---|---|
| Pull request | 50 / 52 → 28 / 29 | 1256 → 1850 | 4062 → 5437 | 294 → 549 |
| Merge queue | 48 / 48 → 31 / 31 | 2071 → 2186 | 5678 → 4178 | 307 → 542 |

No Gate Required succeeded in either event's after cohort. The lower queue
p90 therefore does not establish recovery.

The watched investigation in
[antoncore issue 839](https://github.com/the-cloud-clockwork/antoncore/issues/839)
associated the unit tail regression with CPU packing: runners requested two
CPUs with a four CPU limit, allowing six to seven on a sixteen CPU OCI node
at about 96 percent CPU. Median shard execution stayed near 250 seconds
while the slowest grew from about five to about 9.5 minutes.
[antoncore pull request 841](https://github.com/the-cloud-clockwork/antoncore/pull/841)
raised the request to 3500 millicores, retaining the four CPU limit, live
about 11:30 UTC on 14 October. The resource shape was:

```yaml
resources:
  requests:
    cpu: "3500m"
  limits:
    cpu: "4"
```

This is a runner container resource excerpt, not a complete scale set manifest
or an agentihooks environment setting. Placement, capacity and resource
changes belong in reviewed antoncore configuration and CI delivery.

| Event around CPU request change | Completed gates / cohort before → after | Gate p50 | Gate p90 | Slowest unit wall p50 | Unit pickup p90 | Worker image wall p90 |
|---|---|---|---|---|---|---|
| Pull request | 26 / 26 → 17 / 17 | 1850 → 1854 | 5372 → 2675 | 558 → 395 | 2276 → 913 | 524 → 465 |
| Merge queue | 31 / 31 → 58 / 58 | 2186 → 1805 | 4178 → 2951 | 542 → 396 | 1485 → 1209 | 725 → 516 |

Successful gates increased from zero to four pull requests and ten merge
groups in these CPU comparison cohorts. The master's earlier seven-run sample
from 11:45–12:10 still had every run failing, mostly at the worker-count
dependent shard check exactly once step, tracked separately as watched task
t639. Faster execution does not imply that test partition failures are fixed.

### Inspect and reproduce the measurement

The published source issue contains the complete output. On the original
Doctor workspace, its retained scripts reproduce the report:

```bash
cd "$HOME/.agentihooks/swarm/rig-grade-swarm-doctor/tasks/t195"
python3 -I measure.py
python3 -I report.py
python3 -I close-proof.py
```

These are task evidence scripts, not installed product commands. They require
the original retained workspace and authenticated GitHub access; the runner
wait evidence additionally depends on historical cluster metrics. The source
also ran the original runner wait reader for both placement windows. For a
new comparison, record explicit UTC boundaries, exclusions, placement revision
and application time, and preserve raw attempt-specific responses. Keep the
same estimator on both sides and report missing evidence rather than zero.

Inspect GitHub records without running local tests:

```bash
gh api --method GET \
  repos/the-cloud-clockwork/agentihooks/actions/workflows/test.yml/runs \
  -f event=pull_request \
  -f created='2026-10-13T13:10:34Z..2026-10-14T01:10:34Z' \
  -f per_page=100 --paginate \
  --jq '.workflow_runs[] | {id,event,created_at,run_started_at,run_attempt}'
run_id=38417922463
gh api "repos/the-cloud-clockwork/agentihooks/actions/runs/$run_id/attempts/1"
gh api --paginate \
  "repos/the-cloud-clockwork/agentihooks/actions/runs/$run_id/attempts/1/jobs" \
  --jq '.jobs[] | {name,conclusion,created_at,started_at,completed_at,runner_name,labels}'
```

Repeat the listing with `event=merge_group`. The `created` search is a
discovery filter, not the cohort rule: widen it to catch runs created before
the window whose first attempt starts inside it, then select by the first
attempt's start time. Split busy searches into smaller UTC ranges if the API
reaches its 1000-result search ceiling. Do not substitute latest-attempt job
timestamps for attempt 1 or silently drop runs without a completed gate.

| Symptom | Inspection |
|---|---|
| Gate p90 falls while merges still fail | Compare successful-only gates and missing counts; inspect failure conclusions. |
| Runner wait rises | Separate cap wait, node provisioning and boot; inspect the allocation and pending reason before attributing it to OCI. |
| Runner contact disappears during node removal | Classify the infrastructure burst separately from assertion failures. |
| Historical wait is negative or a metric window is absent | Preserve the evidence gap; verify attempt identity and metric retention before computing another comparison. |
| Unit execution improves but gates stay red | Inspect the shard check and test partition, separately from runner CPU resources. |

## Unit runners steered off batch runner nodes

Pull request unit runner pods prefer nodes that run no batch runner pod. The
`anton`, `anton-oss` and `anton-oss-queue` runner scale sets carry a preferred
pod anti affinity, weight 100 per node, against pods of the `anton-oss-batch`
and `anton-batch` scale sets. Batch runners are never refused a node by it, and
the batch lane keeps its limits: `anton-oss-batch` has `maxRunners` 6, since antoncore pull request 2079
on 25 November 2026, and a three CPU runner limit. [antoncore pull request 973](https://github.com/the-cloud-clockwork/antoncore/pull/973)
delivered the rule; ArgoCD applied it at 01:23:52 UTC on 20 October 2026.

### Cause

[Issue 4958](https://github.com/the-cloud-clockwork/agentihooks/issues/4958)
found on 19 October that slow Python 3.12 pull request unit shards were
starved of CPU on runner nodes packed with batch and queue runner pods.
Co-tenant runners used 7.7 and 8.2 cores, the slow runner pods got 1.6 to 1.9
cores, and the slow shards ran a median 2.9 times slower per test. Their
split, test counts and worker counts matched the fast shards; every test ran
about three times slower than its stored duration.

### The rule

The term sits in the runner pod template of the antoncore runner charts:
`k8s/charts/arc-runners-oss/values-oss.yaml` for `anton-oss`, and
`k8s/charts/arc-runners/values.yaml` for its private twin `anton`, which a
twin test keeps identical. The `arc-runners-oss-queue` ArgoCD application
renders `values-oss.yaml` before `values-oss-queue.yaml`, so `anton-oss-queue`
inherits the term.

```yaml
gha-runner-scale-set:
  template:
    spec:
      affinity:
        podAntiAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: 100
              podAffinityTerm:
                topologyKey: kubernetes.io/hostname
                namespaces: ["arc-runners-oss", "arc-runners"]
                labelSelector:
                  matchExpressions:
                    - key: actions.github.com/scale-set-name
                      operator: In
                      values: ["anton-oss-batch", "anton-batch"]
```

This is an excerpt. The same list keeps its existing weight 100 term against
`qitp-worker` pods in `anton-prod`. Change the rule only through an antoncore
pull request into `dev`; ArgoCD tracks `dev` for these applications.

`tests/unit/arc_runners_oss/test_batch_separation.py` in antoncore renders each
of the three ArgoCD applications and asserts:

| Test | Asserts |
|---|---|
| `test_unit_runners_prefer_nodes_without_batch_runners` | each unit set has a weight 100 preferred term per hostname against both batch sets in their namespaces |
| `test_batch_runners_are_never_refused_a_unit_runner_node` | no unit set has a required term that names a batch set |
| `test_batch_lane_keeps_its_limits` | `anton-oss-batch` keeps `maxRunners` 6 and a CPU limit of `"3"` |

### Why the rule is preferred, not required

The first fix, [antoncore pull request 968](https://github.com/the-cloud-clockwork/antoncore/pull/968),
used `requiredDuringSchedulingIgnoredDuringExecution`. It merged at 23:10:28
UTC on 19 October. kube-scheduler also checks the required anti affinity of
pods already on a node against an incoming pod, so a required term on unit
runners repels batch runners from every node that holds a unit runner. Every
`anton-oss-batch` pod then stayed Pending, with scheduler events naming nodes
that failed existing pods' anti affinity rules.
[Pull request 970](https://github.com/the-cloud-clockwork/antoncore/pull/970)
reverted it at 00:30:34 UTC on 20 October, and pull request 973 replaced it
with the preferred term. Do not reintroduce a required term against batch sets; the
second test above fails on one.

A preferred term is one scheduling score among others, so on a busy cluster
a unit runner can still land beside a batch runner. Right after the apply,
three unit runner pods shared node `anton-oci-vjnhihp4znsq` with batch
runners. Since [antoncore pull request 994](https://github.com/the-cloud-clockwork/antoncore/pull/994),
merged at 11:16:51 UTC on 20 October, unit and batch runners schedule through
the `runner-binpack` scheduler profile. That profile scores
`NodeResourcesFit` with the `MostAllocated` strategy at weight 10 and disables
`NodeResourcesBalancedAllocation` and `PodTopologySpread`; it leaves
`InterPodAffinity`, which scores this term, at its default.

### Measured result

The number moved is the share of Python 3.12 pull request unit shards that
ran over nine minutes, 540 seconds. Both windows are twelve hours and use the
same script. The after window starts at the apply time.

| Window, UTC | Shards | Median s | p90 s | Over 540 s | Share |
|---|---|---|---|---|---|
| Before: 19 Oct 10:50:51 to 22:50:51 | 852 | 382 | 466 | 58 | 0.068 |
| After: 20 Oct 01:23:52 to 13:23:52 | 738 | 357 | 410 | 2 | 0.003 |

The before window closed twenty minutes before pull request 968 merged, so neither rule
was live in it; the required rule, live from 23:11:01 UTC until its revert,
falls in neither window. Two runs on each side returned no job list
and were skipped, as the source task's recorded proof states for each side. The last two hours of the after window ran under the
`runner-binpack` scheduler: recomputed from the retained after jobs, 690
shards started before pull request 994 merged, and both shards over 540 s are among them.

The Doctor finding that started this work was
`ci-tier-wall-time/39326180375-1`, judged at 1033 seconds while pull request
Tests run [39326180375](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39326180375)
was in progress. That run ended `cancelled` at 21:36:29 UTC on 19 October.
The measure refuses a completed run whose conclusion is neither `success` nor
`failure`; it still measures a run in progress against the current time. It
now refuses this finding:

```console
$ agentihooks doctor rig-grade-swarm measure ci-tier-wall-time/39326180375-1
doctor: run 39326180375 attempt 1 has no tier wall time
```

When the source task measured it, the older measure printed
`ci-tier-wall-time/39326180375-1 0`. Neither reading compares before and
after; the shard share above is the measured result.

### Check the rule and repeat the measurement

Read the rule on the live scale sets, read only:

```bash
for set in anton-oss anton-oss-queue; do
  kubectl get autoscalingrunnerset "$set" -n arc-runners-oss \
    -o jsonpath='{.spec.template.spec.affinity.podAntiAffinity}{"\n"}'
done
kubectl get autoscalingrunnerset anton -n arc-runners \
  -o jsonpath='{.spec.template.spec.affinity.podAntiAffinity}{"\n"}'
```

Each prints a `preferredDuringSchedulingIgnoredDuringExecution` list holding
the batch term and no `requiredDuringSchedulingIgnoredDuringExecution` key.
Check a running unit runner and its node. Pick a pod name from
`kubectl get pods -n arc-runners-oss -l actions.github.com/scale-set-name=anton-oss`:

```bash
pod="${UNIT_RUNNER_POD:?set to a unit runner pod name}"
kubectl get pod "$pod" -n arc-runners-oss -o jsonpath='{.spec.affinity.podAntiAffinity}{"\n"}'
node=$(kubectl get pod "$pod" -n arc-runners-oss -o jsonpath='{.spec.nodeName}')
kubectl get pods -A --field-selector "spec.nodeName=$node" \
  -l 'actions.github.com/scale-set-name in (anton-oss-batch,anton-batch)'
kubectl get events -n arc-runners-oss --field-selector reason=FailedScheduling
```

To repeat the share for a new window, list the pull request Tests runs created
in it and read their `unit (3.12` jobs. A shard counts when it started inside
the window, did not end `skipped` or `cancelled`, and ran at least 120
seconds. This prints the same figures as the table above:

```bash
start='2026-10-20T01:23:52Z'
end='2026-10-20T13:23:52Z'
filter='.jobs[] | select(.name | startswith("unit (3.12"))
  | select(.started_at != null and .completed_at != null)
  | select(.conclusion != "skipped" and .conclusion != "cancelled")
  | select(.started_at >= "'"$start"'" and .started_at < "'"$end"'")
  | (.completed_at | fromdate) - (.started_at | fromdate)
  | select(. >= 120)'
gh api --method GET --paginate \
  repos/the-cloud-clockwork/agentihooks/actions/workflows/test.yml/runs \
  -f event=pull_request -f created="$start..$end" -f per_page=100 \
  --jq '.workflow_runs[].id' |
while read -r run; do
  gh api --paginate \
    "repos/the-cloud-clockwork/agentihooks/actions/runs/$run/jobs?per_page=100&filter=all" \
    --jq "$filter"
done | sort -n | awk '
  { d[NR] = $1; if ($1 > 540) over++ }
  END {
    if (NR == 0) { print "shards 0"; exit }
    median = NR % 2 ? d[(NR + 1) / 2] : (d[NR / 2] + d[NR / 2 + 1]) / 2
    printf "shards %d median %.0f p90 %d over540 %d share %.3f\n",
      NR, median, d[int(NR * 0.9) + 1], over, over / NR
  }'
```

The source task ran the same rule, with the same median and p90 picks, as
`measure.sh` in its Doctor task folder; that script is task evidence, not an
installed command. The `created` filter selects runs by creation time while
the shard rule uses job start time, so a run created shortly before `start`
can hold shards inside the window. The table used `start` as written; to
include those shards, move only the `created` lower bound a few hours earlier
and keep `start` in the filter.

| Symptom | Inspection |
|---|---|
| Batch runner pods stay Pending after a runner values change | Read `FailedScheduling` events; a required anti affinity on unit runners against batch sets causes this, as pull request 968 did |
| Unit shards slow again while the rule is live | Read node CPU for co-tenant runners in Prometheus; the preferred term can lose to packing on a full cluster |
| The rule is missing from a scale set | Check that the ArgoCD application synced the `dev` revision that carries it |
| A share is far off with few shards | Check for runs that returned no job list and for an unequal window length |

### Delivery evidence

- Spec: [antoncore issue 972](https://github.com/the-cloud-clockwork/antoncore/issues/972),
  after [issue 967](https://github.com/the-cloud-clockwork/antoncore/issues/967)
  for the reverted required rule and [issue 969](https://github.com/the-cloud-clockwork/antoncore/issues/969)
  for the revert.
- Red: antoncore CI Validate run [39352302110](https://github.com/the-cloud-clockwork/antoncore/actions/runs/39352302110),
  six failures, all in `test_unit_runners_prefer_nodes_without_batch_runners`.
- Green: CI Validate run [39352529232](https://github.com/the-cloud-clockwork/antoncore/actions/runs/39352529232),
  attempt 2. Attempt 1 lost only a k3s case to a kubectl exit 137 during
  kubelet start.
- Merged [pull request 973](https://github.com/the-cloud-clockwork/antoncore/pull/973)
  at 01:23:20 UTC on 20 October; ArgoCD synced
  `arc-runners-oss-queue` at 01:23:36 and `arc-runners` and `arc-runners-oss`
  at 01:23:52.
- Read only checks after the apply: new template pods on all three unit sets
  carried the preferred term and no required term, four `anton-oss-batch` pods
  scheduled at creation, and no batch `FailedScheduling` event followed.

## Registry lookups lost to a node address conflict (20 October 2026)

From 10:39 to 12:24 UTC on 20 October 2026 the on premises node
`k8s-worker-1` could not resolve `ghcr.io`. The home router had leased the
node's fixed address, `192.0.2.141`, to a phone. While the phone was on Wi-Fi
the router sent traffic for `.141`, DNS answers included, to the phone. The
node's own resolver configuration was correct. The router was fixed by hand at
12:23 UTC, and
[antoncore pull request 997](https://github.com/the-cloud-clockwork/antoncore/pull/997)
keeps the LAN address plan in git and alerts on any future conflict.

### What CI saw

- The kubelet on `k8s-worker-1` failed every pull of
  `ghcr.io/the-cloud-clockwork/arc-runner:dev` with
  `failed to resolve reference`, `dial tcp: lookup ghcr.io: Try again` and a
  cancelled token fetch. Only `ghcr.io` lookups failed.
- At about 11:45 UTC 13 pods on the node sat in `ImagePullBackOff`, 10 of them
  `anton-oss-light` runners out of a pool of 20. Merge group `select` and queue
  fail fast jobs waited about eight minutes for a runner, in Tests runs
  [39415747711](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39415747711)
  and [39415749847](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39415749847).
- At 11:55 UTC the ARC listeners for `anton-oss-queue`, `anton-oss-batch` and
  `anton-oss-light`, all on `k8s-worker-1`, logged `request failed` on their
  GitHub calls, so those scale sets could not scale. The `agentihooks-swarm`
  controller pod on the node was also in `ImagePullBackOff`.
- Runner pods on the `anton-oci` nodes pulled and ran. Prometheus showed no
  pull errors on `k8s-worker-2` for the whole window.

### Cause

The router's DHCP pool was `192.0.2.130` to `.254`. That range covered the
Anton host, every Kubernetes node, the automation VM and the MetalLB service
addresses. The nodes use static addresses and had no router reservations, so
the router could hand `.141` to any device that joined.

`k8s-worker-1` resolves through the systemd stub at `127.0.0.53`, whose uplinks
are `192.0.2.1` (the router) and `8.8.8.8`. Its netplan sets static
`192.0.2.141/24` with the router as default gateway. Both DNS paths therefore
leave through the router, and the router's ARP entry for `.141` decides whether
the answers reach the node or the phone.

The failures follow the phone's Wi-Fi sessions in the router log. Times are UTC;
the router clock runs one hour ahead and is corrected here.

| UTC | Phone on the router | `k8s-worker-1` |
|---|---|---|
| 10:37:54 | Associates | 21 lookup failures at 10:39; node `Ready` 0 at the 10:40 sample |
| 10:47:59 | Leaves Wi-Fi | No failures from 10:40 to 11:09 |
| 11:09:10 | Associates | Failures from 11:10, peak 131 a minute at 11:19, 45 to 90 a minute until 12:05; node `Ready` 0 at the 11:10 sample |
| 12:06 to 12:14 | Still associated | A dip to 10 to 28 failures a minute, then 34 to 80 a minute from 12:15 to 12:22 |
| 12:20:59 to 12:23:07 | Router reconfigured: pool moved, node addresses reserved, dnsmasq restarted | `NodeNotReady` event at about 12:23 |
| 12:22:30, 12:23:14, 12:24:24 | Router deauthenticates the phone | Last failure at 12:24:56, none since |
| 12:30:05 | Phone returns with lease `192.0.2.128` | At 12:51 `ghcr.io` resolves through `192.0.2.1`, `8.8.8.8` and `127.0.0.53` |

The partial recovery seen around 12:00 to 12:10 UTC was the dip in the table,
not a fix. Lookups failed again until the phone left `.141`.

The Redis timeouts from 11:20 to 11:30 UTC the same day had a separate cause.
They lasted ten minutes while the DNS failures ran from 11:10 to 12:24, and
neither the swarm Redis nor the Langfuse Redis sits on `.141`. They match the
Anton host memory stall in
[antoncore issue 998](https://github.com/the-cloud-clockwork/antoncore/issues/998).
Doctor task t539 found that `k8s-worker-1` had left the cluster earlier that
day because the Unraid host shut its VM off for memory; it turned `Ready` again
at 11:10:30 UTC.

### The LAN address plan

The plan lives in the `lan-plan` ConfigMap in namespace `anton-ops`, file
`k8s/manifests/ops/lan-plan.yaml` in antoncore. The ArgoCD application
`ops-config` syncs `k8s/manifests/ops` from antoncore `dev`.

| Range or address | Use |
|---|---|
| `192.0.2.1` | Router |
| `192.0.2.2` to `.129` | DHCP pool for home devices |
| `192.0.2.130` | Anton host, reserved to its MAC |
| `192.0.2.140` to `.143` | `k8s-master`, `k8s-worker-1`, `k8s-worker-2`, `k8s-worker-001`, each reserved to its MAC |
| `192.0.2.150` | Automation VM, reserved to its MAC |
| `192.0.2.184` | Workbench, reserved to its MAC |
| `192.0.2.200` to `.210` | MetalLB service addresses, answered only by node MACs |

Infra and MetalLB addresses stay outside the DHCP pool. To add a host, add a
`host` or `node` row with its address, MAC and name to `lan-plan.txt`, merge
the change into antoncore `dev`, then write it to the router as below.

### Router drift check

`automation/router_lan.py` in antoncore compares the router's `dhcp_start`,
`dhcp_end`, `dhcp_staticlist` and `dhcp_static_x` settings with the plan. It
runs from the workbench through the `router` SSH host alias.

```bash
python3 automation/router_lan.py           # report drift, exit 1 if any
python3 automation/router_lan.py --apply   # write the plan, commit, restart dnsmasq
```

A matching router prints `router matches the LAN plan` and exits 0. Drift
prints one line per difference, such as
`reservation missing on router: <MAC> 192.0.2.141` or
`dhcp_end: router='192.0.2.254' plan='192.0.2.129'`, and exits 1. `--apply` writes every setting, reads the router back and prints
`applied; router matches the LAN plan`. Run it with `--apply` after a router
reset or a plan change.

### Conflict alert

The `lan-ip-conflict` CronJob in `anton-ops` runs every ten minutes on an on
premises worker: a node without the `anton.io/node-pool` label and without the
control plane role. It uses the host network and `NET_RAW`, so its ARP probes
leave the node's LAN interface. Cloud nodes are not on `192.0.2.0/24` and never
run it.

Each run sends `arping` to the router, then to every `host` and `node` address
and every MetalLB address, 18 in all with the current plan:

| Result | Output and exit | Alert to ntfy `anton-critical` |
|---|---|---|
| Every address answered only by its own MAC, or by any node MAC for MetalLB | `{"checked": 18, "conflicts": []}`, exit 0 | None |
| A MAC that does not own an address answers for it | Conflict list such as `192.0.2.141 (k8s-worker-1) answered by <MAC>`, exit 1 | `LAN IP conflict on infra address`, urgent, with the MAC and the address |
| The router gives no ARP reply, or the check itself fails | `lan-ip-conflict DEGRADED: <reason>; the LAN is unchecked.`, exit 2 | `LAN check degraded`, urgent |

The alert asks the reader to find the MAC in the router's client list and move
that device off the address. A conflict on a node address can stop image pulls
and GitHub calls on that node, as on 20 October.

### Read only checks

```bash
kubectl get cronjob lan-ip-conflict -n anton-ops
kubectl get jobs -n anton-ops | grep lan-ip-conflict
kubectl logs -n anton-ops job/<latest lan-ip-conflict job>
kubectl get pods -A -o wide --field-selector spec.nodeName=k8s-worker-1 | grep -E 'ImagePullBackOff|ErrImagePull'
```

Pull errors by node in Prometheus:

```promql
sum by (node) (increase(kubelet_runtime_operations_errors_total{operation_type="pull_image"}[5m]))
```

On 23 October 2026 the latest run logged `{"checked": 18, "conflicts": []}`.

### Troubleshooting

| Symptom | Inspection |
|---|---|
| Runner pods on one on premises node fail with `lookup ghcr.io: Try again` while other nodes pull | Read the latest `lan-ip-conflict` log and the router's client list for a device on the node's address; run `router_lan.py` for drift |
| `LAN IP conflict on infra address` alert | Find the named MAC in the router's client list, move the device off the address, then run `router_lan.py --apply` if a reservation is missing |
| `LAN check degraded` alert | The router did not answer ARP or the check failed; read the job log for the reason. No conflicts are checked until it passes |
| `router_lan.py` reports `dhcp_end` or reservation drift | The router was reset or edited by hand; run it with `--apply` |
| A new infra host gets a pool address | Add its row to `lan-plan.txt`, merge into antoncore `dev`, then run `router_lan.py --apply` |
| Lookups recover for a few minutes and fail again | Expected while a conflict lasts: the failures follow the other device's Wi-Fi sessions. Wait for the conflict to clear rather than reading a dip as recovery |
| ARC listeners on the node log `request failed` | Same cause as the pull failures when the node's address is in conflict; listeners recover once the node's traffic returns |

### Delivery evidence

- Diagnosis: Doctor task t577, read only. Node resolver config, k3s agent
  journal, router Wi-Fi log and lease table and Prometheus pull errors, posted
  on [antoncore issue 978](https://github.com/the-cloud-clockwork/antoncore/issues/978#issuecomment-6291273482).
- Fix: router changed by hand from 12:20:59 to 12:23:07 UTC on 20 October.
  [antoncore pull request 997](https://github.com/the-cloud-clockwork/antoncore/pull/997)
  merged into `dev` at 12:53:30 UTC with the plan, `router_lan.py`, the
  CronJob and `tests/unit/automation/test_lan_plan.py`. Its evidence:
  `router_lan.py` against the live router printed
  `router matches the LAN plan`; an `arping` from a host network pod on `k8s-worker-2` returned
  `k8s-worker-1`'s MAC for `.141` and the phone's MAC for `.128`.
- After: no `lookup ghcr.io` failure on `k8s-worker-1` after 12:24:56 UTC, and
  zero pull errors for the node in Prometheus from 12:20.

## Resource sampling and stop condition regression checks

Two regression checks cover live process tree sampling and a pre push gate that overruns its stop condition budget. Their checks distinguish sampling leaks from inherited garbage, and condition execution time from hook startup and exit time.

### Whole process tree sampling

`test_measure_reports_the_whole_tree_of_a_live_workload` starts a real memory workload with two children, 48 MiB per child and a 1.5 second hold. It samples every 0.05 seconds with a 60 second workload timeout. The test retains the workload exit, process count, memory, CPU, storage and wall time assertions; the resource audit change does not widen those bounds.

The audit collects garbage before capturing warnings, then collects again after sampling while warning capture is active. This keeps an unclosed file inherited from earlier work out of the sampler's resource audit. A `ResourceWarning` raised during sampling still fails with its category, message and source location. The historical warning producer was not established by this fix.

`test_live_workload_resource_audit_owns_only_sampling_leaks` disables automatic garbage collection and test reruns for two controls: an inherited cyclic unclosed file must pass the audit, while a new cyclic unclosed file created during sampling must fail it with diagnostics. These controls verify warning ownership without replacing the real child processes with mocks.

### Pre push overrun timing

`test_a_pre_push_gate_that_overruns_is_stopped_by_the_gate_inside_the_stop_condition` sets `CONDITIONS_TIMEOUT_SEC=8` in its isolated fixture. The stop gate keeps a 3.5 second reserve, leaving 4.5 seconds for the pre push gate instead of the former 2.5 seconds at a six second timeout.

The fixture's condition shim records monotonic start and finish times to the file named by `CONDITION_CLOCK`. The assertion requires that condition process to finish within eight seconds. Interpreter startup and exit for the enclosing `python -m hooks` invocation are outside this measured interval. The test still requires exit code 2, the pre push timeout diagnostic and an empty remote head: the stop hook must not push unfinished work. If the outer runner kills the condition before it can report the gate timeout, that is a test failure.

| Setting | Scope | Meaning |
|---|---|---|
| `CONDITIONS_TIMEOUT_SEC=8` | Overrun test fixture | Condition timeout used by this regression; the documented runtime default remains `10` seconds |
| `CONDITION_CLOCK` | Test shim only | Temporary output file holding two monotonic timestamps; not a production hook setting |
| `0.05`, `60` | Sampling test arguments | Sample interval and workload timeout in seconds; not new environment variables |

See [condition configuration](hooks/conditions.md#configuration) for runtime timeout configuration. These changes require no operator configuration and do not change production sampling or stop gate behavior.

### Verify in CI

Push the branch, then run the two test files through the existing focused proof workflow:

```bash
gh workflow run proofs.yml \
  --ref <branch> \
  -f proof=tests \
  -f tests='tests/test_swarm_v2_resource_sampling.py tests/gates/test_push_stop_executor.py'
gh run list \
  --workflow proofs.yml \
  --branch <branch> \
  --limit 5
gh run view <run id> \
  --log
```

Inspect each named test's result and any `RERUN` or flaky test report. A green run after a retry does not establish a first attempt pass. The sampling ownership controls explicitly set `reruns=0`; that setting does not disable retries for every test in the selection. Tests run in CI, not on the shared development host.

If the sampling audit fails, use its warning category, message and source location to distinguish a new sampling leak from inherited garbage; retain the post sampling collection that exposes new leaks. If the overrun check fails, inspect the stop diagnostic and recorded condition interval before changing any budget. Timing the enclosing hook process against the condition timeout reintroduces the startup and exit overhead mismatch.

[Pull request #2808](https://github.com/the-cloud-clockwork/agentihooks/pull/2808) introduced the resource audit isolation. Its [green Tests run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38243723120) records both ownership controls passing on Python 3.11 and 3.12 with reruns disabled. [Pull request #4083](https://github.com/the-cloud-clockwork/agentihooks/pull/4083) changed only the overrun test timing; its [Python 3.12 selected tests job](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39051257730/job/117450548906) passed all 62 tests, including the overrun check, without a test rerun. That pull request also reports no failed or rerun line for either target test across about 165 recent dev push runs. This is historical delivery evidence, not a guarantee that future runs cannot fail.

## Standing CI budget report

The swarm's CI budget pass updates one standing health finding,
`bottleneck-stage/ci_overrun`, for pull request Tests runs that take more than
fifteen minutes from push to `Gate Required`. It does not create a follow up for
each slow run or restore hourly follow ups. Multiple slow stages appear as
evidence on that same finding, rather than as separate findings or tasks.

### Read the report

Open the watched swarm's ledger, select the Swarm tab and inspect Swarm health.
The finding includes the run overrun, its slowest stage, and a summary for every
known stage that exceeded its budget in the retained slow runs. For example:

```text
mutation: 2 runs over budget; worst 15 minutes.
lint: 1 run over budget; worst 5 minutes.
```

These counts are per stage: a run can count toward both lines. They are distinct
from the finding's `Fired N times` counter. Only stages strictly above a declared
budget are grouped; a stage exactly at its budget, an unknown stage, and
`gate-required` itself are excluded. The current mutation budget is eight
minutes and lint budget four minutes. A run can exceed the overall fifteen
minute budget without any individual stage exceeding its own budget.

Each retained slow run has a `Slow run <run id>` link beneath the evidence. Open
it to inspect the Actions run and its jobs. The report prefers the run URL and
falls back to the completed gate job URL when the run has no URL. Links open in
a new tab. The page renders only HTTP or HTTPS links, with `rel="noopener"`.

The finding carries links separately from its prose, using this shape:

```json
{
  "links": [
    {
      "label": "Slow run 39024469354",
      "url": "https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39024469354"
    }
  ]
}
```

The URL above illustrates the field format using a delivered proof run; it is
not a claim that that proof exceeded the budget. A URL pasted into evidence
text does not create the report's run anchor. Findings without structured links
retain their existing display.

Inspect the watched swarm from the command line:

```bash
agentihooks swarm <swarm> status --json
```

Use the run id from a link to inspect its result and job timings:

```bash
gh run view <run-id> \
  --repo the-cloud-clockwork/agentihooks \
  --json url,status,conclusion
gh api repos/the-cloud-clockwork/agentihooks/actions/runs/<run-id>/jobs \
  --paginate \
  --jq '.jobs[] | {name, started_at, completed_at, conclusion}'
```

### Configuration and retention

The pass refreshes every five minutes and retains slow-run samples for six
hours, dated by the gate's completion time. It stores each run by its id in the
watched swarm's `ci-budget:stages` cache. Reprocessing the same run does not add
another sample. On a new sample update, runs at least six hours old are removed
from the cache and the evidence and links are rebuilt from retained samples.
The cache itself also has a six hour expiry.

The overall run budget, stage budgets, refresh interval and sample window are
code constants (`RUN_BUDGET_S`, `BUDGETS`, `REFRESH_MS` and `WINDOW_S`), rather
than new CLI flags or environment settings. Change them through the normal
reviewed code workflow. For example, a proposed mutation budget of ten minutes
would change the `mutation` entry in `BUDGETS` from `480` to `600` seconds; the
overall run threshold would remain `900` seconds unless separately changed.

The cache and standing finding belong to the watched swarm. Linking a Doctor
ledger does not redirect or duplicate the report into that ledger. Inspect the
watched swarm's health panel even when a Doctor is observing it. Existing
[standing finding verdict and expiry rules](pillars/swarm.md#commands)
still apply; sample retention does not bypass a verdict cooldown or keep a
stale finding visible indefinitely.

### Troubleshooting and delivery evidence

| Symptom | Check |
|---|---|
| Several stages are slow but only one finding appears | Expected: read the per-stage evidence on `ci_overrun`. |
| A stage has no summary line | Confirm that the run exceeded fifteen minutes, the stage has a declared budget, and its duration was strictly above it. |
| Evidence shows a URL but no clickable run link | Check that the finding has a `links` entry with `label` and an HTTP or HTTPS `url`; plain evidence text is not the link field. |
| An older run disappears from the report | Check the six hour sample window and the standing finding's expiry and verdict rules. |
| The Doctor ledger has no report | Inspect the watched swarm; the report deliberately writes only there. |

[Delivered pull request #4012](https://github.com/the-cloud-clockwork/agentihooks/pull/4012)
records red CI proofs for missing grouped evidence and the missing run anchor,
followed by a [successful focused proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39024469354)
and [successful mutation run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39026092462).
The delivered regression cases cover per-stage counts and worst times, run URL
selection, repeated-run stability, sample expiry and isolation from the Doctor
ledger. These are reporting checks, not evidence that every CI run meets the
fifteen minute target.

## Workflow inventory

Every workflow file, what triggers it, who calls or starts it, the verdict of the review of 24 December 2026 and one run. A workflow that only others call has no run of its own, so its link is a run of its caller. `tests/contracts/ci_tiers/test_side_workflows.py` fails when a workflow file has no row here, or when a workflow that only others call has no caller.

| Workflow file | Trigger | Caller or starter | Verdict | Run |
|---|---|---|---|---|
| `access-audit.yml` | push to `dev`, weekly, dispatch | own events | keep: alerts on unapproved access | [51533548718](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51533548718) |
| `actions-storage.yml` | hourly, dispatch | own events | keep: deletes old artifacts | [51502681415](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51502681415) |
| `brain-smoke.yml` | call, dispatch | `test.yml`, `proofs.yml` | keep: gate job | [51518994287](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51518994287) |
| `branch-lanes.yml` | push to a task branch that changes a workflow | own events | keep: grades the lanes of the branch | [51533169112](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51533169112) |
| `changelog.yml` | release, dispatch | the release `promote.yml` publishes | keep: blocks neither `dev` nor `main` | [51379489195](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51379489195) |
| `chaos.yml` | dispatch | a person or agent | keep: blocks neither `dev` nor `main` | [51417131798](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51417131798) |
| `ci-charts.yml` | push to `dev` that changes a CI platform chart | own events | keep: publishes the [CI platform charts](reference/ci-box-settings.md#versions) as a dev version from the newest green commit that holds the change; the release job `hive` of `swarm-node-image.yml` publishes them under the release number | none yet, back since 28 December 2026 |
| `ci-docker-image.yml` | push to `dev` that changes the Docker sidecar image | own events | keep: builds, [proves](reference/ci-docker.md#what-proves-it) and publishes the Docker sidecar image of the CI runners | none yet, new on 28 December 2026 |
| `ci-lab-image.yml` | push to `dev`, release, daily, dispatch | own events, its daily job dispatches it | keep: publishes the lab image | [51526677325](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51526677325) |
| `ci-templates.yml` | push to a task branch that changes the templates, dispatch | own events | keep: checks the packaged CI templates | [51249722309](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51249722309) |
| `codex-cache.yml` | push to `main`, every six hours, dispatch | own events | keep: seeds the caches the unit jobs restore | [51525946539](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51525946539) |
| `count-record.yml` | push to `dev` | own events | keep: `test.yml` reads its count | [51497254585](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51497254585) |
| `dev-push.yml` | push to `dev` | own events | keep: short set, dev images and the start of the gate | [51533722059](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51533722059) |
| `dev-short.yml` | call | `dev-push.yml` | keep: the short checks of a push to `dev` | none yet, new with the push split |
| `events-smoke.yml` | push to a proof branch, call, dispatch | own events, a person or agent | keep: launch smoke on a proof branch or by hand | [51282631861](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51282631861) |
| `executor-recipes-proof.yml` | call | `proofs.yml` | keep: proof of the protected executor recipes | none in December |
| `feature-suite.yml` | call, dispatch | `test.yml` | keep: gate job by the order of 22 December | [51183158504](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51183158504) |
| `gate-protected.yml` | pull request into `dev`, run from the base copy | own events | keep: protected grader | [51006244228](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51006244228) |
| `gate-required.yml` | end of a Tests run | own events | keep: posts the required status | [51531323885](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51531323885) |
| `github-access-audit.yml` | push to `dev`, weekly, call | own events, `proofs.yml` | keep: reads back the access controls | [51533721867](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51533721867) |
| `helm-kind.yml` | call, dispatch | `test.yml`, `proofs.yml` | keep: gate job by the order of 22 December | [51518994287](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51518994287) |
| `hierarchy-cpu.yml` | call, dispatch | `test.yml` | keep: gate job | [51518994287](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51518994287) |
| `hive-worker.yml` | dispatch | a person or agent; `dev-push.yml` runs the same jobs | keep: builds the worker hive image by hand | [51372765583](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51372765583) |
| `image-cleanup.yml` | weekly, dispatch | own events | keep: deletes the container images nothing uses, at most 400 a week, and only lists them when started by hand without asking for more | none yet, new on 26 December 2026 |
| `lab-check.yml` | `lab-check` dispatch event | `scripts/ci_lab/checks.py`, sent through `scripts/ci_lab/relay.py` | keep: posts the lab verdicts once the lab grades again | none, the lab is off |
| `lab-sandbox.yml` | daily, dispatch | own events, a person or agent | keep: its daily run proves on the newest `dev` head that the lab sandbox refuses writes, and holds neither `dev` nor `main` | none yet, new on 26 December |
| `ledger-load.yml` | call, dispatch | `test.yml` | keep: gate job | [51518994287](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51518994287) |
| `lost-runner.yml` | every ten minutes, dispatch | own events | keep: reruns a job whose runner was lost | [51523207148](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51523207148) |
| `pages.yml` | push to `main` or `dev`, dispatch | own events | keep: publishes the docs site | [51533189406](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51533189406) |
| `promote.yml` | dispatch | `test.yml`, through `scripts/ci_gate_dispatch.py` | keep: the only way into `main` | [51371893487](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51371893487) |
| `proofs.yml` | dispatch | a person or agent | keep: focused tests and mutation on a branch | [51531793778](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51531793778) |
| `protected-execution.yml` | call | `dev-push.yml` and others, at `main` | keep: protects the runners | [51533722059](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51533722059) |
| `protected-execution-fixture.yml` | call | `protected-execution-proof.yml` | keep: proof of the protected executor | [51423224978](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51423224978) |
| `protected-execution-proof.yml` | push to a proof branch, dispatch | own events | keep: proof of the protected executor | [51423224978](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51423224978) |
| `publish-pypi.yml` | dispatch | the operator, in the release dance | keep: the only way to PyPI; last run in October | [37838630178](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/37838630178) |
| `queue-retry.yml` | end of a merge queue run, pull request leaving the queue | own events | keep: runs only while a merge queue is used | [49324221462](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/49324221462) |
| `release-equivalence.yml` | call | `test.yml` | keep: gate job; compares ledger storage and pages of the graded head with the released revision, and a difference holds the release | none yet, new on 25 December |
| `runner-reachability.yml` | push to `dev` that changes it, dispatch | own events | keep: probes what a public runner can reach | [51460656520](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51460656520) |
| `runner-trust.yml` | call | none; `scripts/ci_runner_trust.py` grades its content | keep: protects the runners | none |
| `semgrep.yml` | call | `test.yml`, `proofs.yml` | keep: gate job that protects the repository | [51529735302](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51529735302) |
| `startup-stages.yml` | push to a task branch that changes it, call, dispatch | own events | keep: measures the stages of an agent launch | [50953841232](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/50953841232) |
| `swarm-dev-images.yml` | push to `dev`, dispatch | own events, a person or agent | keep: publishes the newest green dev image pair as one dev chart, at most once in 35 minutes, and the newest green hive image as one hive dev chart, at most once in three hours, or at once for the commit a dispatch names, and moves the `lab` tags of the scheduler and worker images together at most once in three hours, or at once for a commit with the line `Lab-Repair: now`; the run of the last push stays until neither a chart nor the lab waits, up to five hours, and ends once a newer push has a run | none yet, new on 24 December |
| `swarm-image.yml` | release, dispatch | the release `promote.yml` publishes | keep: tags the released swarm image | [51379489243](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51379489243) |
| `swarm-node-base.yml` | push to `dev` that changes the base or a locked tool | own events | keep: copies the locked worker base and the locked tools | [50976478765](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/50976478765) |
| `swarm-node-image.yml` | release, dispatch | the release `promote.yml` publishes | keep: tags the released worker image | [51379489126](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51379489126) |
| `swarm-node-smoke.yml` | call, dispatch | `test.yml`, `proofs.yml` | keep: gate job | [51518994287](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51518994287) |
| `swarm-smoke.yml` | call, dispatch | `test.yml`, `proofs.yml` | keep: gate job by the order of 22 December | [51518994287](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51518994287) |
| `test.yml` | merge queue, dispatch | `dev-push.yml` starts it on `dev` through `scripts/ci_gate_dispatch.py` | keep: the gate to `main` | [51518994287](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51518994287) |
| `test-leaks.yml` | every six hours, dispatch | own events | keep: blocks neither `dev` nor `main` | [51461439394](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51461439394) |
| `tick-equivalence.yml` | daily, call, dispatch | own events on the standard pool, a person or agent | keep: its daily run compares the newest `dev` head with the released `main` and blocks neither | [51009852656](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51009852656) |
| `vm-release.yml` | push to `dev`, release, twice an hour, dispatch | own events | keep: raises the automation machine to the release | [51533786954](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51533786954) |
| `worker-resources.yml` | push to a task branch that changes it, call, dispatch | own events | keep: measures the resources of a worker | [51372148406](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51372148406) |
| `writer-lock.yml` | call, dispatch | `test.yml` | keep: gate job | [51518994287](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51518994287) |

Removed on 24 December 2026, because nothing on `dev` started or called them and neither ran in December: the manual release, last run on 8 October ([37801978712](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/37801978712)), since promotion cuts every release, and the reusable docs sanity workflow, which never ran; its scanner still runs in the lint job of the Tests workflow. Nine more went on 15 December.

## Proof dispatch lanes

Browser jobs share the [verified Chromium cache](reference/browser-cache.md): restore is attempted on every ref when no verified baked browser is available, while only `dev` pushes save after a miss and successful installation. The guide covers workflow setup, GitHub cache scope, recovery and cache inventory checks.

Hosted lane users share three lanes, the concurrency groups `hosted-lane-a`, `hosted-lane-b` and `hosted-lane-c`. A run picks its lane from the last digit of its run id: 0 to 2 is lane a, 3 to 5 lane b and 6 to 9 lane c. Each lane runs one run at a time and queues the rest (`queue: max`), so at most three such runs hold hosted runners at once. A Tests run started by hand on a branch waits in three lanes of its own, `tests-dispatch-lane-a`, `tests-dispatch-lane-b` and `tests-dispatch-lane-c`, picked by the same digits, so a job of a few seconds never waits behind a full Tests run. Those lanes add at most three runs to the three of the hosted lanes. The table lists each lane user and the runs of it that take a lane, and `tests/test_ci_hosted_lanes.py` fails when the lane users in the table differ from the ones it pins. Every `proofs.yml` dispatch, whatever its proof, stays off the lanes in its own `focused-proof-<run id>` group, so a short proof never waits behind a full Tests dispatch on its lane. The Gate Required status workflow stays off them as well: each run joins `gate-required-status-<head sha>`, the group of the head its Tests run reports, with `queue: max` and no cancelling, so the status posts as soon as Tests ends while runs of one head still post in order.

| Lane user | Workflow file | Runs on a lane |
|---|---|---|
| Actions storage | `actions-storage.yml` | every run |
| brain-smoke | `brain-smoke.yml` | runs under its own name |
| Changelog | `changelog.yml` | every run |
| Chaos | `chaos.yml` | every run |
| CI lab image | `ci-lab-image.yml` | every run except a push to `dev` |
| CI templates | `ci-templates.yml` | runs under its own name |
| Deploy GitHub Pages, build | `pages.yml`, job `build` | every run except a push to `dev` |
| Deploy GitHub Pages, deploy | `pages.yml`, job `deploy` | every run except a push to `dev` |
| Events launch smoke | `events-smoke.yml` | runs under its own name |
| Feature suite | `feature-suite.yml` | runs under its own name |
| Helm chart in kind | `helm-kind.yml` | runs under its own name |
| Hierarchy CPU proof | `hierarchy-cpu.yml` | runs under its own name |
| Image cleanup | `image-cleanup.yml` | every run |
| Lab check | `lab-check.yml`, job `post` | every run |
| Lab sandbox | `lab-sandbox.yml` | every run |
| Ledger server load | `ledger-load.yml` | runs under its own name |
| Lost runner | `lost-runner.yml` | every run |
| Protected execution proof | `protected-execution-proof.yml` | every run |
| Queue retry | `queue-retry.yml`, job `retry` | every run, at most five minutes; queued pulls resume after dequeue |
| Runner reachability | `runner-reachability.yml` | every run except a push to `dev` |
| Startup stages | `startup-stages.yml` | `workflow_dispatch` runs |
| Swarm container smoke | `swarm-smoke.yml` | runs under its own name |
| Swarm dev images | `swarm-dev-images.yml` | every run except a push to `dev` |
| Swarm worker image | `swarm-node-image.yml` | `workflow_dispatch` runs |
| Swarm worker image smoke | `swarm-node-smoke.yml` | runs under its own name |
| Test leaks | `test-leaks.yml` | `workflow_dispatch` runs |
| Tick equivalence | `tick-equivalence.yml` | runs under its own name |
| VM release | `vm-release.yml` | every run except a push to `dev` |
| Worker hive pod | `hive-worker.yml` | every run except a push to `dev` |
| Worker resources | `worker-resources.yml` | `workflow_dispatch` runs |
| Writer lock | `writer-lock.yml` | runs under its own name |

Branch pushes of the Startup stages and Worker resources workflows stay off the lanes. Each push resolves to a per-branch group, `startup-stages-refs/heads/<branch>` or `worker-resources-refs/heads/<branch>`, with `queue: single`: a newer push to the same branch replaces the pending one, and the push never waits behind or blocks a proof dispatch. A `workflow_dispatch` of either workflow still queues on a lane. When another workflow calls either one, the call runs under the caller's name and gets its own `startup-stages-<run id>` or `worker-resources-<run id>` group with `queue: single`.

| Run | Concurrency group | Queue |
|---|---|---|
| Startup stages, branch push | `startup-stages-refs/heads/<branch>` | single |
| Startup stages, dispatch | `hosted-lane-<a, b or c>` | max |
| Worker resources, branch push | `worker-resources-refs/heads/<branch>` | single |
| Either workflow, called by another workflow | `startup-stages-<run id>` or `worker-resources-<run id>` | single |
| Worker resources, dispatch | `hosted-lane-<a, b or c>` | max |
| `proofs.yml`, every proof | `focused-proof-<run id>` | max |
| `gate-required.yml`, every run | `gate-required-status-<head sha>` | max |

Before this split, a Startup stages push measurement held a lane for minutes and every proof dispatch hashed to that lane waited behind it: a push created at 03:55:26 queued on lane a until 04:21:36 and held it until 04:27:39, and a swarm worker image dispatch on the same lane, created at 04:06:34, never got a job and was cancelled after 20 minutes in the queue. After it, on lane c, a Startup stages push created at 08:47:30 ran from 08:47:43 to 08:52:00, and a worker image proof dispatch created at 08:50:49, while that push was still running, started its first jobs at 08:50:50 and passed at 08:53:58 (runs 39018691198 and 39018894036, pull request #3956).

Dispatch a worker image proof on a branch:

```bash
gh workflow run proofs.yml \
  --ref <branch> \
  -f proof=worker-image
```

Check that a proof dispatch did not wait on a branch push, from the queued and started times of both runs:

```bash
gh api "repos/the-cloud-clockwork/agentihooks/actions/workflows/startup-stages.yml/runs?branch=<branch>&event=push" \
  --jq '.workflow_runs[] | {id, created_at, run_started_at, status}'
gh api repos/the-cloud-clockwork/agentihooks/actions/runs/<run id>/jobs \
  --jq '[.jobs[].started_at] | min'
```

A dispatch whose first job starts within seconds of its `created_at` did not queue. If a dispatch still sits queued for minutes, list the runs on its lane: another dispatch or a lane workflow run holds it, not a Startup stages or Worker resources push. `tests/test_ci_hosted_lanes.py` checks, for a sample branch across all ten run id endings, that a branch push of either workflow never resolves to a lane while a dispatch still does.

## Branch workflow lanes

The `Branch workflow lanes` workflow grades branch pushes using the grader from
`dev`; it fetches the pushed head as data. It excludes pushes to `dev`, `main`
and merge queue branches. Its `grade` job checks new or edited workflows, so an
older branch can be refused even when `Gate Required` passes. Read both checks.

A branch only job with no accepted job or workflow level lane group is refused
with `job <name> has no shared hosted lane concurrency group`. Give it an
accepted shared hosted lane, using an existing hosted workflow as the model.

A Proofs job may run on its per run `focused-proof-<run id>` group instead of a
hosted lane. The grader admits any job of the Proofs workflow whose own or
workflow level block is that group with `queue: max` and
`cancel-in-progress: false`, when the dev copy and the head copy are both the
Proofs workflow triggered only by `workflow_dispatch`. A new proof job and its
new `proof` option need no grader change. A head that adds another trigger to
Proofs, or renames it, is graded like any other workflow.

The Tests workflow may drop its push to `dev` and nothing else from its events.
It then uses one block, `GATE_CONCURRENCY` in `scripts/ci_branch_lanes.py`: a
dispatch on `dev` joins the single `promotion-dev` group with one pending slot,
and a dispatch on any other branch waits in a lane.
The grader admits every gate block with two lane names: `hosted-lane`, shared
with other workflows, and `tests-dispatch-lane`, the form the Tests workflow
uses, where a dispatch on a branch waits in three lanes of its own.

To diagnose the branch grade, inspect its push run:

```bash
gh run list --workflow branch-lanes.yml --branch <branch> --limit 5
gh run view <run id> --log-failed
```

For a grader regression, run the existing contract tests in CI after pushing:

```bash
gh workflow run proofs.yml --ref <branch> -f proof=tests \
  -f tests='tests/test_ci_branch_lanes.py'
gh run list --workflow proofs.yml --branch <branch> --limit 5
gh run view <proof run id> --log
```

A green grade proves workflow admission; it does not prove that tests passed or
that a runner was immediately available. Run no tests on the shared development
host.

## Focused proof CPU worker limits

The `tests` proof in the Proofs workflow runs selected tests with the same CPU quota helper as the unit shards. A runner limited to four CPUs on a sixteen core node starts at most four pytest workers. Previously, `-n auto` could start sixteen competing workers on that runner.

### Dispatch selected tests

Push the branch first, then dispatch explicit test paths or pytest node ids under `tests/`:

```bash
gh workflow run proofs.yml \
  --ref <branch> \
  -f proof=tests \
  -f tests='tests/test_ci_proofs.py'
```

A `tests` or `tests-docker` proof with `tests='tests/'` runs the whole suite. Its job `gate-wait` holds it until no full gate on dev has unfinished test parts, for at most 60 minutes, and prints the gate it waits for. It waits on a light runner, so the gate keeps the test runners. Every other selection starts at once.

The `tests` and `tests-docker` proofs fetch one commit by default. After the path check they print the shallow state and the `full_history` input; when a selected test file calls `git show`, `merge-base`, `log`, `rev-list`, `cat-file` or `blame`, they fetch every branch with full history before installing dependencies. That fetch is tried at most three times, five seconds apart and each try bounded at ninety seconds; the log names the try that worked, and a fault that lasts ends the job red with the last error. Add `-f full_history=true` to fetch full history at checkout, for tests that read history through a helper module.

For browser tests, add `-f browser=true` to install Chromium before pytest. Missing requested files fail by default; `-f existing_only=true` explicitly skips missing files with warnings, but still fails if none exist. A `path::name` whose file does not define that test counts as missing too: the proof names every such test and stops before any leg starts. A parameter id is not checked there; pytest refuses an unknown one in its leg. Give paths on one line without `..`. The job uses Python 3.12 and has a fifteen minute timeout. Keep the selection focused; the CPU cap does not extend that deadline.

### Why the trust check has its own job

Every call of the protected executor runs two jobs: `admission`, then the job that holds the work. A `tests` proof calls it once: for its only leg when it asks for one path, which needs no plan, and for its plan when it asks for several. The legs of a plan and the verdict do not call it: they share that one admission, which returns `authoritative` only from one of our own machines. A refused proof is red, runs no test, and no leg and no verdict starts after it. Each start of a leg or a verdict still compares who started it with the trusted logins before it takes a home machine. The test legs of a push to `dev` share the admission of their selection the same way, as `docs/reference/promotion.md` describes. The two jobs stay apart by design, because one job cannot keep these properties:

| Property | Where it is held |
|---|---|
| The result of the check picks the machine. GitHub reads `runs-on` before the first step, so a step inside the job comes too late. A refused caller still runs, on `ubuntu-latest`; a check inside the job could only fail it. | `runs-on: ${{ needs.admission.outputs.runner }}` in `.github/workflows/protected-execution.yml`, `admit` in `scripts/ci_runner_trust.py` |
| The check reads organization membership, App ids and the authors behind a queue entry from the GitHub API. A `runs-on` expression can only compare names. | `_refusal`, `_trusted` and `_identities` in `scripts/ci_runner_trust.py` |
| The App key of the check stays out of the job that runs the code of a proof. A job holds a secret only after `admission`. | `_behind_guard` and `_execution_problems` in `scripts/ci_executor/authority.py`, held by `tests/test_ci_execution_authority.py` |
| A refused caller of `tests-docker` never reaches the pool whose runners have a privileged Docker sidecar. The light pool has none; the class batch is the standard pool, whose runners have one. | `CLASS_POOLS` in `scripts/ci_runner_trust.py` |

Measured before the legs and the verdict shared the admission of the plan, on 20 finished `tests` proofs created on 25 December 2026 from 23:19 to 23:26 UTC, in seconds. A proof with several legs counts its slowest one:

| Median | Plan | Leg | Verdict |
|---|---|---|---|
| Wait for the `admission` runner | 8 | 9.5 | 7 |
| Work of `admission` | 11 | 11 | 10 |
| Wait for the runner of the work | 8 | 121 | 7 |

The checks of the three stages then cost such a proof a median of 64.5 seconds, waits included, and 78 at most. The longest wait for a check was 29 seconds, the longest wait of a leg for a batch runner 277.

### Type gate on a branch

The `type-gate` proof runs the check of the `type-gate` job in Tests on a branch without a pull request:

```bash
gh workflow run proofs.yml --ref <branch> -f proof=type-gate
```

Dev's `scripts/type_gate.py` grades the files the branch changes and their direct importers against the merge base with `origin/dev`; the `base` input does not change that. It first counts those files on their own, two hundred to a checker process. Only a file above its recorded errors is counted again, in its run of all sources and then alone, and it is refused when every count is above. For each file whose errors grew the log shows the checker's message and line of up to fifty errors, those on lines the base does not hold first, so read the cause there instead of starting a second proof. The dispatch reads the workflow file of the branch, so the branch must hold this proof: rebase an older one on dev first. Run it before the branch lands: a commit that is already on dev is its own merge base, so the proof refuses it.

A run on `dev` itself refuses nothing. It grades the whole tree against its own baseline with `python -m scripts.type_gate --tree`, as every push to `dev` already does, so no landing needs it started by hand. It never counts as the type proof of a branch.

Two more jobs of the same run refuse what only the full gate would refuse later, with dev's copy of each grader:

| Job | What it refuses |
|---|---|
| `branch-dead-code` | Files under `hooks/` and `scripts/` with more unused names than the merge base with dev, by `scripts/dead_code.py`. It lists every unused name of such a file. |
| `branch-own-rules` | New findings of the rules in `.semgrep` and `.semgrep-incidents` in the files the branch changes, by `.github/scripts/semgrep-parallel.sh`. The folders in `.semgrepignore` are not scanned, except that a changed Python file under `tests/` is held to the outage rules for tests, the same list the full gate runs over every test file, and to its rule on test waits under ten seconds. It also names what Sonar would refuse in the full gate, by the rules of December's red gates: `sonar-gate-findings` and `sonar-sort-without-compare` in `.semgrep-incidents`, and `scripts/sonar_findings.py` for a slow or empty part of a pattern and a blocking file call in an async function. A line marked `NOSONAR` is accepted. Sonar itself still grades the full gate. |

Each finding is an error with its file, line and rule, and a line in the run summary. GitHub shows ten errors of a step, the summary shows all. A finding fails the job in its last step, `Hold the landing on a new finding`, and turns the run red. A finding that dev already holds does not count, and a line the full gate accepts by its `nosemgrep` mark is accepted here.

A job that breaks for another reason, such as a lost runner or a failed download, holds nothing: a check that did not grade the branch says so in a warning, and the readers below look for that last step, not for the color of the job.

`agentihooks swarm <id> wait --on checks <run-url>` ends once all three jobs have finished and names the findings. It gives up on a job of the two that still runs five minutes after `branch-type-gate` ended. `agentihooks swarm <id> land` [refuses the push](reference/prepush-gate.md#type-proof-notice) while a finding stands, and when `dev` gained Python that touches the landed code and no proof of the rebased tree is green.

### Automatic worker selection

The Run selected tests step resolves the worker count before starting pytest:

```bash
workers=$(python -m scripts.ci_cpu_quota) && python -m pytest "${paths[@]}" -v -n "$workers" --dist loadgroup --tb=short
```

`paths` is the workflow's array of validated test selections. The helper reads the process CPU affinity and finite cgroup CPU quotas, including parent cgroups, supporting both cgroup v2 `cpu.max` and v1 CPU quota and period files. It takes the smallest finite quota, truncates fractional CPUs to an integer, caps that at the affinity CPU count and keeps at least one worker. If no finite quota is found, it uses the affinity count, with the same minimum of one.

| Affinity CPUs | Smallest finite quota | Workers |
|---|---|---|
| 16 | 4 | 4 |
| 2 | 4 | 2 |
| 16 | 2.5 | 2 |
| 16 | 0.5 | 1 |
| 4 | none | 4 |

There is no worker count dispatch input or environment override in this helper. Configure the runner's CPU quota or affinity to change the automatic result. A CPU request alone is not a finite cgroup quota. The cap applies to the selected tests job; it does not impose a worker count on other proof types or limit subprocesses a test starts. If the helper exits unsuccessfully, `&&` prevents pytest from starting.

### Inspect the result

Open the dispatched run and its Run selected tests log:

```bash
gh run list \
  --workflow proofs.yml \
  --branch <branch> \
  --limit 5
gh run view <run id> \
  --log
```

The helper prints the worker count to stdout for pytest and a diagnostic to stderr, visible in the job log:

```text
pytest workers 4: cpu quota 4.0, affinity 4
```

If the count exceeds the intended runner allocation, check the reported quota and affinity. A quota of `None` means the helper found no finite quota; check the runner's cgroup CPU limit and its parent limits. A larger affinity count alone does not increase workers beyond a detected quota. If the job times out despite the expected count, reduce the selected test set and inspect execution time separately from runner queue time.

[Delivered pull request #3247](https://github.com/the-cloud-clockwork/agentihooks/pull/3247) records a [red focused proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38552080779) with the old `-n auto` invocation and a [green focused proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38552154167) reporting four workers and 32 passing tests. The regression test `test_a_focused_proof_sizes_pytest_workers_from_the_cpu_quota` pins the selected tests invocation to the shared helper. These runs establish the cap and regression coverage; they do not establish a throughput improvement for every selected test set.

## Codex CLI cache

The live Codex API test, `tests/routing/test_codex_api.py`, runs the real Codex CLI. `tests/shards.py` pins that file to unit shard 1, so only one Tests job needs the CLI: the Python 3.12 shard 1 of the `unit` job. It reads the binary from the Actions cache and never writes it.

| Job | When it needs the CLI | Cache action | On a miss |
|---|---|---|---|
| `unit` | Python 3.12 shard 1, when the run does not take its results from an earlier run (`needs.split.outputs.source` empty) | `actions/cache/restore` | downloads the release and runs it; saves nothing |
| Codex cache workflow `seed` | trusted actors, on the self-hosted pool | `actions/cache` | downloads the release; the post step saves it on the ref that ran the seed |

When the CLI step runs, the job puts `~/codex` on `PATH` and sets `CODEX_CLI_REQUIRED=1`, so a missing CLI fails the test instead of skipping it. A `unit` run that takes its results from an earlier run sets neither, and the test is not run there.

The cache key is `codex-<runner OS>-<CODEX_RELEASE>`, today `codex-Linux-rust-v0.160.0`, and the path is `~/codex`. The binary is the `codex-x86_64-unknown-linux-musl` asset of that release from `github.com/openai/codex`; the cache entry is 109,304,501 bytes (about 104 MiB) in the cache list.

Only the Codex cache workflow (`codex-cache.yml`) saves the entry. It runs on every push to `main`, every six hours (`23 */6 * * *`) and on dispatch, and saves on the ref it runs on: `main` for pushes, the schedule and `gh workflow run codex-cache.yml --ref main`. A cache entry is visible to runs of the ref that saved it and of the default branch, `main`. Merge queue refs (`gh-readonly-queue/dev/...`), pull request refs and `dev` therefore all restore the one `main` entry, and no merge queue branch stores its own copy. Before this workflow, the unit shard saved a copy on each ref it ran on; merge queue refs could not read the `dev` copy, so a queue run logged `Cache not found` and spent 220 seconds in `Install the Codex CLI` (run 38802694821).

On an exact key hit `actions/cache` restores the entry and skips its save. Each scheduled or push restore updates the entry's last access time, which keeps it inside the seven day eviction window for unused caches between promotions.

The seed job saves only on the self-hosted pool the unit shards restore on. The self-hosted unit runners save gzip caches and hosted runners save zstd caches, and the two produce different cache versions, so a hosted save would not be restorable by the unit shards. The proof seed run 38808361430 on the self-hosted pool saved version `9275f631…`, the same version the shards restore. When the trusted actor check routes the job to `ubuntu-latest`, the job warns `Only the self-hosted pool unit shards restore on may save the Codex cache.`, skips every other step and still passes.

### Changing the Codex release

`CODEX_RELEASE` is set in two places: the `unit` job environment in `test.yml` and the `seed` job in `codex-cache.yml`. Change both in one landing; `tests/test_ci_workflow.py` fails when they differ. The new key does not exist until the next push to `main` or a dispatch of the seed:

For example, each of those two jobs currently contains this environment setting; preserve its other environment entries when changing the release:

```yaml
env:
  CODEX_RELEASE: rust-v0.160.0
```

The release must provide the Linux x86_64 musl archive named above. After promotion puts the updated seed on `main`, populate its cache without waiting for the schedule:

```bash
gh workflow run codex-cache.yml \
  --ref main
```

Until then the Codex shard downloads the release on every run, which still passes.

### Checking the cache

List the Codex entries with their ref and size:

```bash
gh api "repos/the-cloud-clockwork/agentihooks/actions/caches?key=codex-" \
  --jq '.actions_caches[] | [.key, .ref, .size_in_bytes, .last_accessed_at] | @tsv'
```

Expect one entry on `refs/heads/main` per release. An entry on another ref was saved by the unit shard before the seed workflow existed, or by a seed dispatched on that ref; nothing refreshes it and it expires seven days after its last use. On 2026-10-17 the list showed the `main` entry and one `dev` entry created on 2026-10-13, before the seed workflow merged on 2026-10-15.

List the seed runs:

```bash
gh run list --workflow codex-cache.yml --limit 5 \
  --json event,headBranch,conclusion,databaseId
```

| Symptom | Cause | Action |
|---|---|---|
| `Install the Codex CLI` runs in the Codex shard | the restore missed: no entry for the current `CODEX_RELEASE` on `main` | dispatch the seed on `main`, then check its run |
| Seed run passes with the `Only the self-hosted pool ...` warning | the run was routed to `ubuntu-latest` and saved nothing | dispatch it again as a trusted actor |
| `CODEX_RELEASE` test failure in `tests/test_ci_workflow.py` | the three release values differ | set the same release in all three jobs |
| `Install the Codex CLI` step fails | the release download failed; the job stops before the test runs | read the step log for the `curl` error and rerun |
| `test_codex_api.py` fails rather than skips | `CODEX_CLI_REQUIRED=1` is set but `codex` is not on `PATH` | check that the `Use the Codex CLI` step ran and added `~/codex` to `PATH` |

### Verifying the installation speedup

A passing seed proves that the binary runs; verify the consuming shard too. In a completed merge queue Tests run, Python 3.12 shard 1 must run `Restore the Codex CLI` and `Use the Codex CLI` successfully while `Install the Codex CLI` is skipped. If all three steps are skipped, the run may have reused earlier test results and does not prove a cache hit. Inspect the restore log to confirm the matched key and cache version.

Read the shard's step outcomes, substituting a completed Tests run id:

```bash
gh api --paginate \
  'repos/the-cloud-clockwork/agentihooks/actions/runs/<run id>/jobs?per_page=100' \
  --jq '.jobs[] | select(.name == "unit (3.12, 1)") | {html_url, conclusion, steps: [.steps[] | select(.name | contains("Codex CLI"))]}'
```

Measure execution time from each job's `started_at` to `completed_at`, excluding time waiting for a runner. Compare shards within the same run. List the completed successful shards from slowest to fastest:

```bash
gh api --paginate \
  'repos/the-cloud-clockwork/agentihooks/actions/runs/<run id>/jobs?per_page=100' \
  --jq '[.jobs[] | select(.name | startswith("unit (3.12, ")) | select(.conclusion == "success") | {name, seconds: ((.completed_at | fromdateiso8601) - (.started_at | fromdateiso8601))}] | sort_by(.seconds) | reverse'
```

The following observations use the Actions jobs API for merge queue runs before and after [the cache change](https://github.com/the-cloud-clockwork/agentihooks/pull/3504):

| Observation | Before: [38802694821](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38802694821) | After: [39048986842](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39048986842) |
|---|---|---|
| Python 3.12 shard 1 execution | 478 s | 271 s |
| Codex installation | 220 s | skipped; restore took 7 s |
| Slowest other Python 3.12 shard | shard 7, 320 s | shard 11, 309 s |
| Shard 1 lead over the slowest other shard | 158 s | none; shard 1 finished 38 s faster |

Shard 1 no longer sets the run's maximum. The two slowest Python 3.12 shards in the after run took 309 s and 307 s, a 2 s gap. This observation meets the requirement that the Codex shard not exceed the next slowest shard by more than 30 s; it does not guarantee every future run's balance. Other workflow changes also landed between these runs, so the total job reduction cannot all be attributed to this cache. The skipped install directly verifies that this run avoided the download.

For a later regression, retain both run links, the shard timings and the Codex step outcomes. A miss returns to the download fallback described above; seed the matching release on `main` before measuring another consuming run.

## Old coverage of the unit parts

A unit shard of a gate that reuses tests needs the dev coverage of those tests, one archive of 60 to 120 MB per shard, about 1.5 GB per gate. It used to load before the tests, though only the steps after the tests read it. Over the 19 gates before 1 January 2027, 19:00 UTC that loaded it, the median shard of a gate waited 31 to 183 seconds for it and the last shard to finish 13 to 202 seconds.

The download now starts before the tests and runs beside them, so a shard waits only for what is left when its tests end. Read that wait as the duration of the step `Take this shard's dev coverage`. The bytes, the artifacts and the base every line is graded against are the same. See [Reused coverage on each shard](reference/ci-result-cache.md#reused-coverage-on-each-shard).

## Coverage upload of the unit parts

Each unit part of a full gate uploads its coverage as one archive, `coverage-3.12-<shard>`, of 53 to 112 MB. Over 78 uploads in four gates of 2 January 2027 the store answered in 0.8 seconds every time. In the two quiet gates the median upload took 8.7 and 8.9 seconds, most of it packing. In the two loaded gates it took 21.9 and 23.7 seconds and at most 73, while the processor bound steps beside it took no longer, so the extra time is the transfer. Sending sixteen blocks at once instead of five did not shorten it: nine paired replays of one archive took a median of 20 seconds against 16.

The upload now runs beside the steps after it, which take about 34 seconds, and the part waits for it at its end. `Start the coverage upload` launches the same pinned uploader in the background, `Wait for the coverage upload` is what is left of the wait, and `Upload coverage` runs only when the background upload did not arrive: it is the retried upload, and the part fails when it fails. Read the gain as the time from the start of the upload to the end of the job. The files, the packing level, the artifact name and its retention are the same.

## Unit checkout

Each `unit` shard checks out the graded commit as a partial clone: `ref` set to the run's commit SHA (`github.sha`), `fetch-depth: 0` (full history) and `filter: blob:none` (no file contents from old commits). The initial `git fetch` downloads commits and trees only. `git checkout` then fetches every file blob of the graded tree from the promisor remote in one batch, about 4400 blobs and 45 MB.

`actions/checkout` retries `git fetch` but not `git checkout`. Before the change, one silent connection during that lazy blob fetch held unit (3.12, 9) of Tests run 39010480846 for 617 seconds before `curl 56 Recv failure: Connection timed out` failed the step, and the shard ran no tests (issue #4063). Over 263 Tests runs from 02:24 to 12:32 UTC on 17 October 2026, 4734 unit checkouts had a p50 of 4 seconds and a p99.9 of 10 seconds; that one was the only stall.

The checkout now runs as two steps:

| Step | Runs when | On failure |
|---|---|---|
| `Check out the graded commit` (`id: checkout`) | always, first step of the job | `continue-on-error: true`: the step shows as failed and the job continues |
| `Check out the graded commit, attempt 2` | `steps.checkout.outcome == 'failure'` | the job fails; no tests run and shard-check reports the shard's tests as missing |

Both steps use the same `with` block and set:

```yaml
env:
  GIT_HTTP_LOW_SPEED_LIMIT: "1000"
  GIT_HTTP_LOW_SPEED_TIME: "60"
```

Git aborts any HTTP transfer that stays below 1000 bytes per second for 60 seconds, so a stalled lazy blob fetch fails in about a minute instead of about ten. The variables cover every HTTP transfer in the step, the initial `git fetch` included. The workflow test pins both values as literals, so changing one means changing the test with it. Attempt 2 runs on the same runner with the same commit, history depth, filter and shard, so a retried shard grades the same tests as one that passed on attempt 1. The retry runs once; a second stall fails the job.

`tests/test_ci_workflow.py` fails if the two checkouts are not the first two steps of `unit`, if either loses the low speed settings or the `with` block above, if the first step drops `continue-on-error` or gains an `if`, or if the second step runs on anything but the first step's failure.

### Proof

| Run | Result |
|---|---|
| Tests 39037534575, tests only head | the new workflow test failed, nothing else |
| Plant run 39037894054, a CONNECT proxy that serves the initial fetch and goes silent during the lazy blob fetch | the old checkout hung until the step's 5 minute cap; the new checkout aborted 66 seconds after the stall, on the same promisor object as the incident, and attempt 2 passed in 5 seconds with the graded commit, full history and partial clone |
| Same commit, cold, three runs each | `blob:none`: median 5.0 seconds and 21 MB of `.git`; full blobs: median 6.6 seconds and 71 MB |
| Tests 39038020220 on the fixed head | all 18 unit shards passed on attempt 1 |

The partial clone stays: a full blob checkout took longer and stored more than three times the `.git` bytes.

### Other jobs with this checkout

Since 24 December 2026 `lint`, `docs`, `test-count`, `type-gate`, `coverage-baseline`, `coverage-ratchet`, `dep-manifest` and `lint-actions` use the same two steps, and the `scan`, `gates` and `charts` jobs of `semgrep.yml` fetch with the same filter and low speed limit in one step. Before that they fetched every old file content too. In run [51659537832](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51659537832) that took `docs` 572 seconds and `test-count` 733, and `lint` and `semgrep / gates` reached their job limits of 10 and 9 minutes before grading anything. In run [51664836275](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51664836275) `type-gate` spent about 9 of its 15 minutes there and was cut off. The base and grader trees come from `git worktree add`, which fetches the contents it misses in one request. `select` keeps its full checkout: a full gate skips it, since only pull requests and queue groups run it. `reuse` has a checkout of its own, described below.

Since 26 December 2026 `split` takes one commit and only the folders its steps read, in the same two steps: no step of it reads history, and the full checkout took 43 to 154 seconds in six gates of 25 December. It starts beside `select` and waits for the step that republishes the stored test times, where it used to start after the whole job. A dispatched gate takes those times from the newest `durations-merged-` cache that an earlier gate on `dev` saved, and waits for `select` only when it finds none, as a dispatched gate of another branch does. Waiting for them and downloading them took 92, 56, 94 and 126 seconds in the gates [51918798154](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51918798154), [51926165076](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51926165076), [51931220117](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51931220117) and [51932230374](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51932230374). The test planner in `collect` asks by file name whether a global input changed before it downloads the record of the earlier run: in seven of seven dev gates read that day it took 90 to 160 seconds and then reused no test for that reason. A changed `conftest.py` or dependency recorder file reruns every test too and ends the plan at the same point: in the gates [51912695047](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51912695047) and [51913407811](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51913407811) the plan ended 143 and 86 seconds after the test list for such a change. When no name decides, the planner reads the record and follows the changed names only while a test is left to reuse. On the record of run [51903593595](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51903593595), matching 256 changed files took 9 seconds of processor time instead of 30 and following their names 31 instead of 61, or 16 when a name reaches `tests/conftest.py`, where it stops.

Since 26 December 2026 `collect` has the two steps of its own, and on a dev gate their `fetch-depth` takes the whole history of the graded commit and no other branch or tag. The job reads three things from git: the graded commit, its merge base with the promoted revision the gate names, and the difference to the commit of an earlier dev run whose test record it reuses. It reads no tag, since the install is given its version. A commit of `dev` newer than the graded one is fetched on demand. Before, the job fetched about 4500 branches and 1650 tags, and its checkout took 113, 39 and 90 seconds in the gates [51836950795](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51836950795), [51858902905](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51858902905) and [51865579552](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51865579552), and 9 to 14 seconds in three gates after the runner image began to carry a copy of the repository. Every other start keeps depth 0, since its base may be the name `origin/dev`.

Since 26 December 2026 `collect` takes the list of tests from the [record the push of the same commit kept](reference/test-count-floor.md#the-list-of-a-gate) and lists them itself only without one. Of 17 dev gates that listed tests on 25 and 26 December, 15 had the record of their commit before they began, and its tests and their order were the same in all 15. In those 15 listing took 53 to 100 seconds, and it was what the unit legs waited for in two: 92 seconds in run [51886547871](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51886547871) and 42 in run [51881065444](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51881065444). In the others the test planner of the same job or the stored test times of `select` came later than the list.

Since 25 December 2026 the `sonar` analysis of a dev gate fetches the whole history of the graded commit and no other branch or tag. It keeps every file content, because Sonar's blame cannot load a missing one on demand. A positive `fetch-depth` is what leaves the other branches out: with 0, `actions/checkout` fetches them all, 3941 branches and 1652 tags in run [51728345820](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51728345820). Fetched from a workstation that was 172 MB, against 124 MB for the graded commit alone. Every other event keeps depth 0, since Sonar compares it with a base branch.

Since 26 December 2026 the `scan`, `gates` and `charts` jobs of `semgrep.yml` have the same `fetch-depth` on every event. They read only the head, the base and their merge base, so a second step fetches the base where the history of the head does not hold it, and fails the job when it cannot. Before, their four checkouts, two of them of `scan`, took 43 to 192 seconds in five full gates of 25 December, runs [51831267927](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51831267927), [51835602302](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51835602302), [51836950795](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51836950795), [51849468445](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51849468445) and [51858902905](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51858902905).

The jobs of the mutation run on dev, `mutation-stats-seed`, `mutation-plan`, `gate-mutation-stats`, `mutation-probe`, `mutation-shard` and `gate-mutation` of Proofs, use the same `fetch-depth`. In run [51788616308](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51788616308) the fetch of about 5860 branches and tags took 116 seconds in the plan, 190 in the first probe, 229 in the seed and 315 in the first stats part. All but the plan and the statistics parts keep every file content, since the workspace that runs the mutants cannot fetch a missing one. The plan and the parts read old contents only through diffs that fetch them in one request, so on a dev gate they check out with `filter: blob:none`. On every event they have the stall limit and the second attempt described under [Unit checkout](#unit-checkout). When the plan collects four statistics parts or fewer itself, it fetches the old contents first. In run [51849468445](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51849468445) the checkout with every content took 24 to 610 seconds in the 19 parts, and the plan's took 31. Before its first `git fetch`, each job but the seed sets `refs/remotes/origin/dev` to the graded commit, which is on `dev`: tests read that name, and later fetches then ask only for commits the job does not hold.

The `reuse` job has the same `fetch-depth` on a dev gate, so it fetches the whole history of `dev` and leaves out every branch and tag whose name does not start with `dev`. Before, it fetched them all: 286 of its 300 seconds in run [51772223465](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51772223465), 26 in run [51771075257](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51771075257). That alone does not make the job safe: the first gate with it, run [51835602302](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51835602302), still spent 262 seconds there. The other branches and tags were 29 of 136 MiB. The whole history of `dev` is 107 MiB: 17 MiB of commits and folder lists, and the rest file contents, of which the checked out commit needs about 16 MiB. The job therefore leaves old file contents out on a dev gate, since the job reads only commits and folder lists of other revisions. On every event it has the stall limit and the second attempt described under [Unit checkout](#unit-checkout). A change of this job takes two landings, because the gate grades with the checks of the last promoted revision and refuses a `reuse` job they do not know: first the template `scripts/ci_reuse_job.yml`, then, once a release carries it, the job in `test.yml`.

A gate job that downloads the commit has a limit above 323 seconds, the slowest download measured in a gate by 25 December 2026, plus the slowest measured work of that job. `install-smoke`, `tick-pattern-tree`, `kind-due`, `coverage-baseline`, `feature-tests`, `charts`, `input-key`, `grade` and `worker-image-compare` have 10 minutes for it. `install-smoke` had 3 and was cut in run [51788616308](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51788616308) after a 70 second checkout. `reuse` and the `inputs` job of `writer-lock.yml` have the same limit since release 2.17.1584, which carries their template and announced content. `gate-required` downloads the released commit since 25 December 2026 and keeps 5 minutes until a released grader accepts another limit. `select` and `test-summary` fetch only a few files in a dev gate and keep 5 minutes. `tests/test_ci_gate_checkout_room.py` fails when a job loses that room.

### Checking a run

List the unit shards of a run whose second checkout ran:

```bash
gh api "repos/the-cloud-clockwork/agentihooks/actions/runs/<run id>/jobs?per_page=100" \
  --jq '.jobs[] | select(.name | startswith("unit (")) | {name, attempt2: (.steps[] | select(.name == "Check out the graded commit, attempt 2") | .conclusion)} | select(.attempt2 != "skipped")'
```

A shard listed with `success` stalled once and recovered; one listed with `failure` failed both attempts. In the log, a stalled first step ends with `RPC failed; curl 28 Operation too slow. Less than 1000 bytes/sec transferred the last 60 seconds`, then `fatal: could not fetch <object> from promisor remote`. Attempt 2 then warns `Unable to clean or reset the repository. The repository will be recreated instead.` and checks out from scratch.

| Symptom | Cause | Action |
|---|---|---|
| First checkout failed, attempt 2 passed, tests ran | one stalled lazy blob fetch, recovered | none; the shard's results stand |
| Both checkouts failed, shard-check reports missing tests | the stall or a GitHub outage persisted past the retry | read both step logs; rerun the failed jobs once GitHub serves fetches again |
| A checkout step runs for minutes with no abort | the low speed settings were removed from that step | restore the `env` block; `tests/test_ci_workflow.py` fails without it |
| A checkout fails within seconds on both attempts | the error is not a stall: a bad ref, permissions or a missing commit | read the first error in the step log; a retry does not fix it |

## Stalled downloads on every runner

The runner image of the home runner sets carries the same limit for every job, in its system git settings: `http.lowSpeedLimit` 1000 and `http.lowSpeedTime` 60, set in `k8s/charts/arc-runners/Dockerfile`. Any git download that stays under 1000 bytes a second for 60 seconds ends there, with no `env` block in the step. The `env` blocks described here win over the image and hold the same values. Jobs on GitHub's own machines have only their `env` block.

`actions/checkout` tries a fetch three times but its `git checkout` once. The git script of the image, `checkout-git.sh`, runs that checkout command once more when it fails, so a clone without file contents recovers too.

The reason is run [51843890460](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51843890460) of 25 December 2026: the fetch of `mutation-plan`, with no limit, sat silent for 795 seconds until the server ended it with `curl 92`, and the second try took 59 seconds. In run [51849467763](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51849467763) the same fetch with the limit moved slowly for 884 seconds and was not cut.

`tests/ci_checkout_stall_probe.py` runs the installed action with no limit in its environment against a local server that stalls once in the fetch, stalls once in the late file download, or sends 2000 bytes a second for over 75 seconds. On the image without the limit both stalls hung to the probe's 130 second cap, in run [51899533925](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51899533925). On the image with it both were repeated within 55 to 90 seconds and succeeded, and the slow download was not cut, in run [51913508806](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51913508806). It needs a runner:

```bash
gh workflow run proofs.yml --ref dev -f proof=tests -f tests=tests/ci_checkout_stall_probe.py
```

## Protected provenance checkout

On `pull_request` and `merge_group` events the first step of the Tests workflow's `select` job checks out the protected base commit into `provenance-grader`, so the grader that judges the pull request comes from the protected branch, never from the head under test. The step keeps full provenance history and never stores the token in the checkout:

```yaml
- uses: actions/checkout@v4
  if: github.event_name == 'merge_group' || github.event_name == 'pull_request'
  with:
    ref: ${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}
    path: provenance-grader
    fetch-depth: 0
    persist-credentials: false
  env:
    GIT_HTTP_LOW_SPEED_LIMIT: "1000"
    GIT_HTTP_LOW_SPEED_TIME: "60"
```

The `env` block is the same low speed bound the [unit checkout](#unit-checkout) uses: Git aborts any HTTP transfer that stays below 1000 bytes per second for 60 seconds. `actions/checkout` already retries a failed `git fetch` up to three attempts, waiting 10 to 20 seconds between them, so a stalled fetch now fails in about a minute and the next attempt starts on the same runner. No second checkout step is needed here, because this checkout has no blob filter: every object arrives in the retried `git fetch`, and nothing is fetched later by the unretried `git checkout`.

`select` has a five minute job timeout. Before the change a stalled fetch had no bound below that timeout.

In the census over 453 pull request runs from 15:10 UTC on 23 October to 15:10 UTC on 24 October 2026 (issue #6757), the protected checkout took a median of 10 seconds and a 90th percentile of 15 seconds over 431 measured runs. One run, Tests run 40100096746 on an `anton-oss-light` runner, sat 290 seconds in fetch with almost no bytes transferred until the job was cancelled. A peer job on the same node fetched normally, and repository size, fetch depth and node network were ruled out; the cause of the stall itself is not known.

With the bound, one stalled attempt costs about 60 seconds plus the retry wait. Three stalled attempts take about three and a half minutes and fail the step inside the job timeout, so a persistent stall shows as a failed checkout with `Operation too slow` in its log rather than a cancelled job.

### What guards it

| Guard | Fails when |
|---|---|
| `tests/test_ci_provenance_checkout.py` (unit) | the first `select` step is not `actions/checkout@v4`, its `env` is not exactly the two values above, its `with` block or `if` changes, or it gains `continue-on-error` |
| The protected gate's durations provenance check (`scripts.gate_protected`) | the head's `select` steps do not start with the protected provenance prefix; it admits that prefix, or its variant that publishes through the `retry-upload` action, with or without exactly this `env` block; any other `env` value is refused. The check applies only while the head's `reuse` job keeps its pull request and merge group exclusion |
| `tests/ci_provenance_checkout_probe.py` (`wall_clock`) | a real run of the installed `actions/checkout` v4 against a local HTTP remote misses its budget; it needs an Actions runner and runs only through the Proofs workflow |

Both values are pinned as literals in the unit test and the gate, so a change to either value changes the workflow, the unit test and the gate together. The probe reads them from the workflow.

### Proof

The probe serves a bare repository over local HTTP and runs the cached `actions/checkout` v4 with the `with` and `env` blocks read from the workflow. The `normal` case serves every request; the `stalled-once` case holds the first ref advertisement silent.

| Run | Result |
|---|---|
| Proofs 40106870333, before the bound | `normal` passed; `stalled-once` exceeded the probe's 100 second limit |
| Proofs 40170949592, with the bound, running the unit test and the probe | 3 passed in 76.47 seconds: the normal fetch under 10 seconds, the stalled transfer aborted about 60 seconds in with `Operation too slow`, the retry finished under 95 seconds, the protected commit checked out with full history and no stored credential |
| Tests 40170910619 and protected grading 40170909045 on the pull request head | passed |

The run results are those recorded in the body of pull request #6769.

Pull request #6769 merged into `dev` at 07:16 UTC on 25 October 2026. Its target is zero selection runs whose protected checkout exceeds four minutes over the 24 hours after the merge, against one in the census day before. That after count is not yet recorded on the source task.

Repeat the probe with a focused Proofs dispatch:

```bash
gh workflow run proofs.yml --ref dev -f proof=tests \
  -f tests='tests/test_ci_provenance_checkout.py tests/ci_provenance_checkout_probe.py'
```

### Checking a run

Step 2 of `select` is the protected checkout (step 1 is `Set up job`). Print its time and result for a run:

```bash
gh api "repos/the-cloud-clockwork/agentihooks/actions/runs/<run id>/jobs?per_page=100" \
  --jq '.jobs[] | select(.name == "select") | .steps[] | select(.number == 2) | {name, conclusion, started_at, completed_at}'
```

A healthy step is named `Run actions/checkout@v4` and completes in about 10 to 15 seconds. A recovered stall shows `RPC failed; curl 28 Operation too slow. Less than 1000 bytes/sec transferred the last 60 seconds` in the step log, then `Waiting <n> seconds before trying again`, and the step still succeeds.

| Symptom | Cause | Action |
|---|---|---|
| The step took about 80 to 100 seconds and succeeded | one stalled fetch, recovered by the retry | none; selection and its tests stand |
| The step failed after about three and a half minutes with `Operation too slow` on every attempt | the stall or a GitHub outage persisted through all three attempts | rerun the failed jobs once GitHub serves fetches again |
| The step runs until the `select` job is cancelled at five minutes | the `env` block was removed or changed | restore it; `tests/test_ci_provenance_checkout.py` fails without it |
| The step fails within seconds | the error is not a stall: a missing base commit, permissions or a bad ref | read the first error in the step log; a retry does not fix it |

## Worker hive pod image build

The Worker hive pod workflow (`hive-worker.yml`) runs `deploy/worker/kind-proof.sh` in its `kind` job. The script builds the image `localhost:5001/agentihooks-hive-worker:dev` while a kind cluster starts and pushes it, without unpacking it into Docker, to a registry container the kind node pulls from; the node already holds the base layers it pre-pulled, so it fetches only the hive layers. The script then proves that a worker Pod registers with the hive and acknowledges an order. The image has two parts:

| Part | Dockerfile | Contents |
|---|---|---|
| Worker base | `docker/swarm-node/Dockerfile` | the tools: Claude CLI, Codex CLI, herdr, git and the rest of the swarm worker toolchain |
| Hive layer | `deploy/worker/Dockerfile` | a wheel of the checked out agentihooks source installed into a separate venv, linked over the base with `COPY --link=true` so the build never unpacks the base, the `wt.sh` link and the worker start script |

The hive layer's `WORKER_IMAGE` build argument defaults to the published base, `ghcr.io/the-cloud-clockwork/agentihooks-worker:dev`, which the Swarm worker image workflow (`swarm-node-image.yml`) publishes on pushes to `dev`. The proof reuses that base and builds only the hive layer, unless the base's inputs changed since it was published. Before this change every run rebuilt the base and reinstalled every tool, and the build took 133 to 137 seconds; on the published base it takes 58 to 76 seconds (see [Measurements](#measurements)).

The hive layer builds its wheel from the GitHub ref named by `AGENTIHOOKS_REF`. For the troubleshooting fast lane, `--build-arg AGENTIHOOKS_SOURCE=local` builds it from `pyproject.toml`, `README.md`, `hooks/`, `scripts/` and `profiles/` in the build context instead, so an uncommitted or unpushed fix reaches the image; the default, `git`, is unchanged.

### How the base is chosen

Before building, the script runs `deploy/worker/base-current.sh ghcr.io/the-cloud-clockwork/agentihooks-worker:dev "$out/worker-base.ref"`, which:

1. runs `scripts/swarm_v2/worker_base_revision.py`, which reads the published base's `linux/amd64` manifest and image config from the registry, without pulling its layers, and returns the manifest digest and the `org.opencontainers.image.revision` label, the commit the base was built from (`docker/swarm-node/Dockerfile` sets it from `SOURCE_REVISION`);
2. fetches that commit from `origin` at depth one;
3. compares it with `HEAD` over the base inputs: `docker/swarm-node`, `scripts/swarm_v2/worker_image.py`, `profiles` and `docs/swarm-v2/schemas`.

| Exit | Meaning | Output | Build |
|---|---|---|---|
| 0 | no base input differs from the published base's revision | the digest pinned base written to the second argument | hive layer only, `FROM` that digest, so BuildKit fetches and extracts the base once |
| 1 | at least one base input changed | `the worker base inputs changed since <revision>` in the step log | base as `local/worker-base:dev`, then the hive layer with `--build-arg WORKER_IMAGE=local/worker-base:dev` |
| 2 | the comparison could not be made | a `Worker hive base` warning annotation naming the reason, ending `; rebuilding the worker base` | the same rebuild as exit 1 |

The three warning reasons are `the published worker base revision cannot be read` (the registry read failed or the base has no revision label), `the published worker base revision <revision> cannot be fetched` and `the worker base inputs cannot be compared with revision <revision>`. Every failure to decide falls back to the rebuild, so a missing or unreadable base slows the run but does not fail it.

On a `dev` push that changes a base input, the Worker hive pod run and the same push's Swarm worker image run start independently. When the check reads the base before that run publishes it, the base is rebuilt; when it reads after, the base is current and only the hive layer is built.

The base inputs are the sources the base Dockerfile copies that the hive layer does not replace: the hive layer's wheel reinstalls `pyproject.toml`, `README.md`, `hooks/` and `scripts/`, so changes there need no base rebuild, except `scripts/swarm_v2/worker_image.py`, which the base build runs to write its manifest. `tests/deployment/test_worker_hive_image.py` reads the `COPY` sources of `docker/swarm-node/Dockerfile` and fails when one of them is neither replaced by the wheel nor covered by the input list.

### Changing the base

Change these together in one pull request; `tests/deployment/test_worker_hive_image.py` pins each:

| Setting | Where |
|---|---|
| Published base image | the `base-current.sh` argument in `kind-proof.sh`, the `ARG WORKER_IMAGE=` default in `deploy/worker/Dockerfile` and the test's `BASE` |
| Base inputs | the `git diff` paths in `base-current.sh` and the test's `INPUTS`; add a path when the base Dockerfile starts copying a new source |

Limits: the check reads and compares only the `linux/amd64` base of a published image index, the kind node is pinned to `mirror.gcr.io/kindest/node:v1.37.0`, and the script needs `docker`, `git`, `python3`, `kind`, `kubectl`, `helm` and `openssl` on the runner and writes its output under `$HOME/scratchpad/worker-hive-proof`.

The init and tool checks run as Pods in the cluster rather than with `docker run`, so Docker never unpacks the image; the init check's fresh home is an `emptyDir` with `fsGroup` 10001. The rest of the proof is unchanged: the same smoke check inside the image (`claude`, `codex`, `herdr` and `git --version`, `wt.sh root` and `agentihooks hive --help`), Pod registration and order acknowledgement, and on a `dev` push the `kind` job, which starts only after the `contracts` job passes, publishes the image it proved straight from its own Docker daemon, which keeps the pushed image under its registry name; the proof records that image id in `image.txt`.

### Init check

While the cluster serves the proof, the script runs the built image as the Pod `init`:

```bash
agentihooks init --profile engineer && grep -qx "<!-- profile: engineer -->" "$HOME/.claude/CLAUDE.md"
```

The Pod mounts an empty, memory backed `emptyDir` at `/home/worker` with `fsGroup` 10001, so init renders into a
fresh home the worker user can write. A failed init, a missing import such as `No module named 'croniter'`, or a rendered
`CLAUDE.md` without the line `<!-- profile: engineer -->` exits non zero; the script waits on that Pod before the
chart checksum step, so the `kind` job fails and the image is not published. The Pod's output is `init.txt` in the
`worker-hive-proof` artifact. `test_kind_proof_checks_init_renders_the_engineer_profile_in_a_pod_with_a_memory_home`
pins the command, its order after the cluster wait and the Pod's home volume.

The check catches a package `pyproject.toml` requires that `docker/swarm-node/requirements.lock` lacks, because the
hive layer installs agentihooks with `--no-deps` over the locked base venv. See
[Python dependencies in the worker image](pillars/hives.md#python-dependencies-in-the-worker-image).

### What the hive proof asserts

After the worker Deployment rolls out, the proof runs a Python block on stdin inside the `hive-join` Pod against the proof Redis. It sends a `reap` order for an absent scratch folder, then checks the worker's hive record and the order's acknowledgement:

| Check | Expected | Source of the value |
|---|---|---|
| Live registration | `registry.show` returns a record that `registry.live` accepts within 60 seconds | the worker's heartbeat |
| UI and lifetime | `ui` is `no`, `ephemeral` is `yes` | fixed in `deploy/worker/start.sh` |
| Excluded work | `excluded` is `["master"]` | `HIVE_EXCLUDED`, from the chart's `workers.excluded`; `start.sh` defaults it to `master` |
| Capacity | `max_agents` is `1` | `HIVE_MAX_AGENTS`, from `--set workers.maxAgents=1` |
| No roles field | the record has no `roles` key | hives register an `excluded` list instead of roles |
| Order acknowledgement | the scratch order acknowledges `done` within 60 seconds and the command stream is empty | the worker's order loop |

A passing proof writes `pod registered a live worker hive with its excluded list and capacity` and `{"ack": "done", "pending": 0, "scratch_order": "reap"}` to `orders.txt` in the artifact. The proof then holds an agent on the hive, restarts the Deployment, checks that the drain preStop keeps the Pod running until that agent finishes, and runs the same checks on the replacement Pod, which must reuse the first Pod's hive membership. The step ends with `worker hive kind registration and scratch order acknowledgement: passed`.

The `contracts` job (`deploy/worker/chart-proof.sh`) checks the chart renders `HIVE_EXCLUDED=master` and the `HIVE_MAX_AGENTS` value, but not what the worker registers. A change to the worker's registration defaults in `start.sh` or the chart must update the `kind-proof.sh` assertions in the same pull request, or every `dev` push of this workflow fails in the `kind` job while `contracts` stays green.

From `89414efb0` ([#4988](https://github.com/the-cloud-clockwork/agentihooks/pull/4988)) the workflow failed every `dev` push: that change made `dispatch` a default worker role and updated `chart-proof.sh`, but `kind-proof.sh` still asserted the roles `eng`, `ci`, `plan`. Run [39367037280](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39367037280) failed with `File "<stdin>", line 15 ... AssertionError`, and its `failed-worker.txt` showed the hive registered `["eng", "ci", "plan", "dispatch"]`. Pull request [#5090](https://github.com/the-cloud-clockwork/agentihooks/pull/5090) added `dispatch` to the expectation, proven green by run [39368311793](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39368311793). Pull request [#5309](https://github.com/the-cloud-clockwork/agentihooks/pull/5309) later replaced roles with the `excluded` list, and the proof now asserts the record above.

### Reading the result

The build step prints, and saves to `build.txt` in the `worker-hive-proof` artifact:

```text
worker_hive_image_build_seconds=58
worker_base=published
```

`worker_base` is `published` when only the hive layer was built and `rebuilt` when the base was built too. `worker_hive_image_build_seconds` covers the base check and both builds.

Read both lines from a run's log, substituting the run id:

```bash
gh run view <run id> --log \
  | grep -E 'worker_hive_image_build_seconds=|worker_base=|Worker hive base|worker base inputs changed'
```

Or download the artifact:

```bash
gh run download <run id> \
  --name worker-hive-proof \
  --dir worker-hive-proof
```

Read the revision the published base was built from:

```bash
docker run --rm --entrypoint python \
  ghcr.io/the-cloud-clockwork/agentihooks-worker:dev \
  -c 'import json; print(json.load(open("/opt/swarm-node/manifest.json"))["source_revision"])'
```

Run the full proof on a branch without waiting for a `dev` push:

```bash
gh workflow run hive-worker.yml \
  --ref <branch>
```

Run only the chart proof; `contracts_only=true` skips the `kind` job:

```bash
gh workflow run hive-worker.yml \
  --ref <branch> \
  -f contracts_only=true
```

### Measurements

Build seconds from the step log; `kind` job seconds from the Actions jobs API, `started_at` to `completed_at`.

| Run | When | `worker_base` | Build | `kind` job |
|---|---|---|---|---|
| [39100438484](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39100438484) | before [#4400](https://github.com/the-cloud-clockwork/agentihooks/pull/4400) | base always built | 133 s | 259 s |
| [39213689135](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39213689135) | after | published | 60 s | not measured |
| [39214709671](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39214709671) | after | published | 76 s | not measured |
| [39215504493](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39215504493) | after | published | 58 s | 158 s |
| [39210694361](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39210694361) | after, base inputs changed since `d7b3ce163` | rebuilt | 226 s | 340 s |

Runs [39100700634](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39100700634) and [39099280946](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39099280946) before the change printed 134 and 137 seconds. A run that reuses the published base still pulls it, so its build time depends on the runner's image cache and registry speed.

### Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| `worker_base=rebuilt` with `the worker base inputs changed since <revision>` | a base input changed since the published base was built, or this push's Swarm worker image run has not published yet | none; the run proves the Pod on the base it built. Check that the Swarm worker image run on `dev` published |
| `worker_base=rebuilt` with a `Worker hive base` warning | the base could not be pulled or read, or its revision could not be fetched or compared | read the warning's reason; pull the base by hand or check that its revision still exists on `origin` |
| `worker_base=published` but the Pod lacks a base change | a path the base copies is missing from the base inputs | add the path to `base-current.sh` and the test's `INPUTS`; `test_base_inputs_cover_every_base_source_the_wheel_does_not_replace` should fail first |
| The build step ends with `the log of the cluster start:`, often in the middle of the build, with `localhost:8080 was refused` in `pods.txt` | the throwaway cluster did not start, was deleted and did not start the second time either, so the script stopped the build; or the build failed first, whose error stands above that line | read the log in the step or in `cluster.txt`, the output of both starts, and `node.txt`, the log of the node of the last start, in the `worker-hive-proof` artifact; keys and tokens in them are hidden |
| `pod did not register a live hive`, `pod did not acquire hive membership` or `scratch order not acknowledged` | the worker Pod started but failed the hive proof; the build choice does not cause this | read `pods.txt`, `failed-worker.txt`, `previous-worker.txt`, `join.txt` and `previous-join.txt` in the `worker-hive-proof` artifact, written when the script fails |
| `AssertionError` from `File "<stdin>"` right after `kubectl rollout status` of the worker Deployment, with no message | a registration field differs from the expectation: `ui`, `ephemeral`, `excluded`, `max_agents` or a `roles` key | read the values the worker set in `failed-worker.txt` and the Pod environment in `pods.txt`; when the change to `start.sh` or the chart was intended, update the assertion in `kind-proof.sh`, otherwise fix the registration |
| The `kind` job fails while the `init` Pod runs, and `init.txt` shows `ModuleNotFoundError` | the base lock lacks a package that `pyproject.toml` requires | add it to `docker/swarm-node/requirements.lock` and its checksum to `versions.lock`; see [Python dependencies in the worker image](pillars/hives.md#python-dependencies-in-the-worker-image) |
| The `kind` job fails while the `init` Pod runs, and `init.txt` shows init succeeded | the rendered `~/.claude/CLAUDE.md` lacks `<!-- profile: engineer -->`: init rendered another profile or no `CLAUDE.md` | fix the render; the check needs the marker line exactly |
| `test_worker_hive_image.py` fails on the build lines | `kind-proof.sh` no longer has one hive-only build and a base plus hive rebuild branch | restore that shape; the tests pin both branches and the `WORKER_IMAGE` default |

## Historical measurements

For Helm chart proof timing, see [Helm kind proof input keys](/docs/reference/ci-result-cache/#helm-kind-proof-input-keys): the declared inputs, skipped job versus skipped steps, branch hit measurements and outstanding dev comparison.

For pull request mutation, see [Measured shards and split mutants](reference/mutation-gate.md#measured-shards-and-split-mutants): heavy mutants run a shared fast test head plus separate tail slices on distinct shards, and the merge job combines their results into one grade per mutant. The reference includes planning defaults, proof commands, completeness checks and the distinction between estimated work and observed mutation step timing.

Last ten runs of the Tests workflow on dev (35380163028, 35379942561, 35379468297, 35156774129, 35156548701, 35156299806, 35155214526, 35138446531, 35138276256, 35137837913). Seconds per step, mean and max over those runs.

| Job | Step | Mean | Max | Slowest run |
|---|---|---|---|---|
| unit (3.12) | Run tests | 39.6 | 41 | 35155214526 |
| unit (3.11) | Run tests | 34.1 | 41 | 35156774129 |
| unit (3.11) | Install dependencies | 19.0 | 34 | 35138446531 |
| unit (3.12) | Install dependencies | 18.1 | 26 | 35156548701 |
| lint | Install ruff | 2.0 | 4 | 35137837913 |

Slowest step: Run tests in the unit job. The two matrix jobs already run in parallel, and lint finishes in under 10 seconds. Dependency install is the largest remaining cost and is recorded as ledger task ci-pip-cache.

Run tests took 55 to 84 seconds per matrix job on a single process. The Tests workflow now runs pytest with `-n auto` (pytest-xdist); locally four workers take the suite from 82 to 34 seconds. Re-measure this table after the first runs on dev.

The unit job now runs Python 3.11 as six shards and Python 3.12, which measures coverage, as twelve shards, one runner each (pytest-split, `--splitting-algorithm least_duration`), each shard still on `-n auto`. Shards are balanced from `.test_durations`; refresh it with `python -m tests.refresh_durations`, which runs the suite five times and stores each test's median. A single `--store-durations` run is too noisy: against two held-out runs it split the shards 4.4 to 9.6 seconds of test time, the five-run median 7.7 to 8.9. A test fails once a tenth of the suite has no stored duration. Locally the four shards take 8.6 to 9.9 seconds each with two workers.

Each unit shard stores the durations it measured (`--store-durations`) and uploads them as the `durations-<python>-<shard>` artifact. `python -m tests.refresh_durations --ci 3` downloads the artifacts of the last three runs that kept them and stores each test's median, so the shards balance on CI times; local times differ from CI per test (a fakeredis inbox test took 1.9 s locally and 8.6 s on CI). Each gate run refreshes them with `--ci-run <passed run> --ci 5`: the median over the run that passed the tree and the newest runs that kept durations, for the tests that run measured or collected, since one run's times carry each shard's runner speed.

Coverage was most of each shard's Run tests time. Only the 3.12 shards measure it now, with `COVERAGE_CORE=sysmon`; the 3.11 shards run without it. Run tests per shard went from 26 to 35 seconds (run 37239540788) to 13 to 18 seconds on 3.11 and 16 to 26 seconds on 3.12 (run 37239888769).

The Tests workflow no longer measures coverage on any shard; Sonar measures it in its own workflow. Before the change the slowest 3.12 shard ran 21 to 26 seconds against 15 to 22 seconds for the slowest 3.11 shard (runs 37241498657, 37241419135, 37241352383).

The gate run runs the whole suite itself, with no GitHub API call. Skipping a tree its pull request already passed needed an artifact search through the API, whose hourly quota every run of the repository shares; once that quota ran out the lookup failed, the gate run ran the suite anyway and the durations refresh failed before it could save the cache. The gate run now hands its own shard durations and coverage to the refresh and Sonar jobs through artifacts of the same run, and the refresh keeps the last five runs' samples in the Actions cache. Every shard must split on the same durations, so one `durations` job looks the base revision's cache key up once and each shard restores exactly that key, or nothing when the lookup found none; a gate run that saves the key while the shards start can no longer give two shards different splits. A gate run whose commit dev already moved past skips its Sonar analysis, read from `git ls-remote`, and leaves it to the newer run. Merge queue commits already passed the Sonar quality gate in their queue run; a direct operator push that dev moves past before its gate run's Sonar check runs gets no analysis of its own, only the newer run's analysis of a state that contains it.

Each unit shard now collects only its own test files. `--shard N/M` (`tests/conftest.py`) assigns every `tests/**/test_*.py` file to one shard, balanced on its summed `.test_durations`, and ignores the rest at collection, so no xdist worker imports and collects the whole suite to keep a quarter of it. pytest-split stays only for `--store-durations`. Locally on four pinned CPUs with cold bytecode, the slowest shard went from 6.6 to 4.5 seconds.

The shard split also weighs each test file's source size (`SECONDS_PER_SOURCE_BYTE` in `tests/shards.py`): every worker of a shard rewrites the asserts of every file it collects, while the stored durations are split between the workers. The two installer test files, the largest in the suite, no longer share a shard. Locally with cold bytecode the slowest shard's collection went from 0.78–0.81 to 0.65–0.67 seconds over three runs.

Before its xdist workers start, the controller of a sharded run forks one child per worker (`warm_imports` in `tests/shards.py`, started from `pytest_configure` in `tests/conftest.py`). Each child imports every Nth test module of the shard and exits, which leaves the assert-rewritten bytecode of the test files and the compiled bytecode of what they import in `__pycache__`. The workers then load that bytecode instead of each rewriting and compiling the whole shard on the fresh runner. The Run tests step sets `PYTHONUNBUFFERED=1` so its log stamps the session header, the collected item count and the first result when they happen. Mean time from the step start to the first test result across the eight shards went from 3.43 and 3.09 seconds (run 37247388703, two attempts) to 2.53 and 2.29 seconds (run 37248154020, two attempts); collection after the header went from 1.6–2.5 seconds to 0.5–1.6.

The Run tests step passes `-p no:` for the eight pytest plugins no test uses: anyio, pytest-split, pytest_cov, xdist.looponfail, legacypath, doctest, pastebin and junitxml. Each one cost the controller and every worker an import, from cold bytecode in the controller. On the runner, before this change, the controller of shard 3.12/1 reached the diagnostic plugin 0.57 seconds after the step start (importing pytest), configure 0.48 seconds later (entry point plugins and conftest) and the session header 0.19 seconds after that (run 37249022827, `-X importtime` and per hook stamps). Locally on four pinned CPUs with cold bytecode the header went from 0.41–0.55 to 0.31–0.40 seconds. On the runner the mean time from the step start to the header over the eight shards went from 1.11–1.46 seconds (runs 37248611179, 37248985412, 37249074263, 37249312386) to 1.05 and 1.07 (runs 37249499663, 37249585739), and to the first test result from 2.34–2.76 to 2.35 and 2.33. Compiling the repo sources in the background during the controller start and running the warm up children at a lower priority gave no gain locally and are not used.

xdist sets up its workers one at a time: each execnet gateway's bootstrap handshake finishes before the next worker process starts. The controller of a sharded run now replaces `NodeManager.setup_nodes` with `setup_nodes_in_parallel` (`tests/shards.py`), which sets up all workers in a thread pool. On the runner the four worker processes of every shard now start within 0.05 seconds of the controller's session start (run 37250393606, a temporary stamp plugin), where the last used to start up to half a second after the first. Each worker then still needs 0.33–0.77 seconds to reach configure and 0.3–0.8 seconds more to collect, so the mean time from the session header to the workers being ready went only from 0.95–1.17 seconds (runs 37250078904, 37250040471, 37249965394, 37249767275) to 0.93, 0.95 and 1.06 (run 37250137542, three attempts).

The 3.12 shards measure coverage again and were the slowest unit jobs: 209 to 226 seconds against 120 to 129 seconds for the slowest 3.11 shard (dev push runs 37755634341, 37755213262, 37754753281). Python 3.12 has no low overhead core for branch coverage, so 3.12 now runs twelve shards and 3.11 runs six. On the Anton pool the 3.12 shards summed up to 1061.7 seconds of test time against the 900 second shard budget at eight shards (run 38305119360), so they split twelve ways, and the four 3.11 shards up to 964.0 seconds (run 38308749146), so they split six ways.

## Python 3.12 unit stage in twenty shards (20 October 2026)

Python 3.12 is the only unit leg, so its twelve coverage shards set the unit stage. Over the last ten successful full scope pull request Tests runs the slowest 3.12 shard took a median 388 seconds and the unit stage, from its first job's creation to its last job's end, a median 526 seconds against its 300 second budget; push to Gate Required took a median 984 seconds. The same suite now splits twenty ways on the same measured durations, fewer jobs than the 24 unit jobs (twelve per version) those runs held before Python 3.11 left the matrix, so each shard runs about 180 seconds of tests plus its fixed setup. Measured with the task's script over the runs before and after ([issue 5339](https://github.com/the-cloud-clockwork/agentihooks/issues/5339)).

## Lab wait and capacity

Each tick pass reads the CI lab scheduler's capacity document from the swarm's `lab-url` setting and keeps it in the swarm's Redis lab block ([How the swarm reads it](reference/ci-lab.md#how-the-swarm-reads-it)). The pull request class's `predicted_wait_s` is the lab wait the swarm acts on.

A wait past `AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES` (default 20) raises the Doctor's `lab-behind/<swarm>` verdict and holds no claim. A lab wait is back pressure, never a red: nobody retries a run or dispatches work to catch up.

## Mutation statistics setup

The controlled replay in [47066678668](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47066678668)
reduces median complete job wall time from **216 to 123 seconds** and the maximum
from **252 to 137 seconds**. All three pairs retain the same 110 measured nodes,
function ownership, dependency mappings and 5611 discovered fixture inputs.
This measures part three of a ten-part recorded workload, not whole pull request
latency or queue wait.

That replay used a test list recorded on 3 December. The proof now builds its list
when it starts, from the tests that reach `scripts/ci_gate_queue.py`, so its times
are not comparable with the ones below. Each job's `inputs.json` holds its list.

The first run on the current tests,
[51616336813](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51616336813),
selects 25 test files, runs 164 tests in part three of ten and takes 166 seconds
for the whole job, 93 of them in the proof itself.

The before leg of a matched pair runs the merge base version of
`tests/test_ci_gate_workflow.py`, so a change to that file can give the legs
different tests. Compare a pair only when both legs hold the same `selection` in
`inputs.json` and the same test names in `group-0/part-3.json`.

### Historical pull request baseline

All runs below use attempt one and ten successful matrix parts on the batch
runner class. Complete paginated metadata reconciles 88, 81 and 76 jobs. Inline
collection in each planner is skipped and excluded. These workloads differ, so
this table is attribution rather than a before and after comparison.

| Run | Median job wall | Maximum job wall | Collection range | Median queue or provisioning |
|---|---:|---:|---:|---:|
| [47006564109](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47006564109) | 293.5 s | 362 s | 202 to 293 s | 31 s |
| [47013408663](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47013408663) | 278.5 s | 291 s | 177 to 231 s | 58.5 s |
| [47016027720](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47016027720) | 191.5 s | 228 s | 93 to 165 s | 202.5 s |

Job wall is `completed_at - started_at`. Queue or provisioning is
`started_at - created_at` and is outside that interval. Median step times follow;
these are independent medians and must not be added to reproduce the job median.

| Step category | First run | Second run | Third run |
|---|---:|---:|---:|
| Checkout | 15 s | 16 s | 16 s |
| Python setup | 1.5 s | 1 s | 2 s |
| Dependency installation | 8 s | 8.5 s | 9 s |
| Auxiliary setup | 0 s | 0 s | 2 s |
| Selection download | 2 s | 2 s | 2 s |
| Duration inputs | 3.5 s | 4 s | 4 s |
| Statistics cache restore | 14 s | 15 s | 16.5 s |
| Collection | 237 s | 212 s | 116 s |
| Upload and cleanup | 8 s | 11 s | 7 s |
| Other timestamped steps | 1 s | 1 s | 2 s |
| Unattributed job residual | 5.5 s | 6 s | 5 s |

Installation ranges from 6 to 11 seconds and cache restore from 12 to 19 seconds.
The cache logs count selectors, despite calling them test files: these runs
collect 2474, 2806 and 795 selectors and reuse none. These runs predate the
phase lines, so their buffered output cannot split internal collection phases.
The earlier 185 second collection lead for the third run is refuted by its
complete step timestamps: the maximum is 165 seconds.

### Measured source changes

`fixture_files` caches candidate lists by literal, then previously repeated every
path eligibility check for each occurrence across selected test modules. A
completed parent profile in cancelled diagnostic
[47049325916](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47049325916)
attributes 211.628 of 242.543 instrumented preparation seconds to fixture discovery,
with 905485 relative path checks. The cancelled run supplies attribution only and
is excluded from speed proof.

Discovery now checks each candidate Path once per call, before the existing
tracked-file, credential, symlink, cache and destination filters. Its candidate
cache is typed. The same fixture outputs are retained; eligibility is not cached
between calls. Workflow discovery and its selected test setup also use PyYAML's
native safe loader, preserving safe values, aliases, independent mutable results
and malformed or unsafe input rejection.

### Three matched comparisons

All six jobs in run 47066678668, attempt one, grade revision
`6afccfb4a33c35993ab13bb7314ced1be39dd413`. Both variants execute the same command:

```bash
python -m pytest tests/mutation_stats_probe.py -n 0 -s --tb=short
```

The before leg selects the runner and two YAML setup files from merge base
`a6de7227f`; the after leg selects them from the graded head through the same step.
The step fails the before leg when its merge base holds the same three files as
HEAD, so a dispatch on a branch that already carries the change reports no pair.
Every other collector module retains its hash. The source under mutation is the
unchanged `ci_gate_queue.normalize`, with SHA256
`a92fbb9c7824247217add47dc241578f870af74b426341905f3824acb601e4ca`.
The recorded selection has 269 selectors; part three of ten executes 110 nodes
and exercises one nonempty normalization ownership mapping.

Both variants use the existing batch runner class, Python 3.12.15, sixteen affinity CPUs with a
three CPU quota, an eight GiB memory limit, the same dependency lock, cold
statistics caches and the same part topology. CPU profiling is disabled. Input
manifests record actual hashes and resource limits for every job.

| Pair | Before job | After job | Whole job before / after | Preparation before / after | Worst child YAML before / after |
|---|---|---|---:|---:|---:|
| 1 | [144115359281](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47066678668/job/144115359281) | [144115359554](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47066678668/job/144115359554) | 205 / 115 s | 93.372 / 30.686 s | 31.444 / 9.227 s |
| 2 | [144115359522](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47066678668/job/144115359522) | [144115359095](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47066678668/job/144115359095) | 252 / 123 s | 122.320 / 27.378 s | 32.419 / 10.724 s |
| 3 | [144115359085](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47066678668/job/144115359085) | [144115358923](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47066678668/job/144115358923) | 216 / 137 s | 96.169 / 40.790 s | 33.129 / 8.479 s |
| Median | | | **216 / 123 s** | **96.169 / 30.686 s** | **32.419 / 9.227 s** |

Every pair has identical discovered fixture lists, selected node identities,
function ownership and dependency mappings. All statistics buckets succeed and
retain finite nonnegative duration and CPU values. Numeric timing samples need
not be byte equal. The maximum job also falls, so no higher maximum needs an
outlier explanation.

Internal monotonic timers remain nested. Median node collection is 2.381 to
3.019 seconds; splitting 0.270 to 0.333; cache collection 73.707 to 43.216;
input bookkeeping 15.693 to 11.709; traced shard statistics 56.890 to 30.123;
dependency extraction 2.837 to 2.245; serialization 0.0064 to 0.0061. These values
use each phase's maximum process total, then the median across three jobs. They
are not additive. The selection import timer begins after interpreter and probe
imports; earlier interpreter startup and uninstrumented intervals remain unknown.
Production statistics CPU uses process time and is not job wall time.

### Retained failures and regression proof

The first complete cohort,
[47045117942](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47045117942),
attempt one on `42071e058d512acc006b66a35511db551a5a8632`, changes only the two YAML
setup files. It preserves statistics and reduces worst child YAML median from
24.011 to 9.631 seconds, but whole job median rises from 199 to 213 seconds,
maximum 214 to 219. Its before walls are 199, 214 and 174 seconds; after walls
191, 219 and 213. Pair two after spends 21 seconds uploading versus two before;
preparation ranges from 78 to 110 seconds. Every sample is retained. This failed
acceptance prompted the preparation profile and source fix; it is not a retry
selected for speed.

The fixture work-count regression is red in
[47063666490](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47063666490):
one expected failure and one control pass, preserving both fixture outputs.
The safe YAML work-count regression is red in
[47040140204](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47040140204).
The timing seam is red in
[47034738028](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47034738028).
Nested archive attribution and ambiguous attempts are red in
[47049315304](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47049315304)
and green with 28 tests in
[47051400491](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47051400491).

The source fix, safe YAML, report, fixture output, cache invalidation, failed or
partial collection, part identities, malformed selection, planned selection and
inline contracts pass **490 tests** in
[47066668066](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/47066668066),
attempt one on the same graded revision. No local test run supplies this proof.

### Reproduce the timing read

Save every page and the full log archive, then run the reusable report:

```bash
gh api --paginate \
  'repos/the-cloud-clockwork/agentihooks/actions/runs/<run>/jobs?per_page=100&filter=all' \
  | jq -s '.' > jobs.json
gh api repos/the-cloud-clockwork/agentihooks/actions/runs/<run>/logs > logs.zip
python -m scripts.ci_budget.mutation_stats --jobs jobs.json --logs logs.zip
```

The report requires complete unique job metadata, a single archived run attempt,
valid timestamps and collection logs. A collection log counts when it prints the
stats cache count line or, on the single part inline route that runs without the
stats cache, the `Mutation stats part: 1 of 1` line and the `test run` phase
line; that row leaves `selectors` null. `internal_collection_seconds` holds
seconds per phase, null when the log prints no `Mutation stats phase:` line.
Each `Mutation stats part:` line starts a part, and a part sums its own phase
lines. An inline job with more than one part runs them in parallel inside the
collection step, so each phase reports the longest time one part spent in it
and stays within that step; the maxima of different phases can come from
different parts. Every other job, a matrix job or an inline job with one part,
reports the plain sum. It normalizes Actions nested job names, keeps variants
and routes separate, records exclusions and leaves residual time unattributed.
Raw pages, logs, manifests, complete part records and the exact semantic
comparison command and output remain in the task proof folder. No pool
expansion, test narrowing, statistics schema change or weakened verdict supplies
the measured reduction.

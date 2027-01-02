# Merge pass growth diagnosis

The most expensive work is repeated verification and attempted closing of landed fixes waiting for a fresh build. It used **472.826 of 536.986 seconds (88.05%)** across ten live passes. It grows with the retained landed-fix proof backlog and repeated attempts; refused closes also grow more expensive as the ledger's total stored task set grows. This is the named cause of the expensive current merge pass. The exact historical 32.5 to 57.4 second increase cannot be fully apportioned without the older component records and backlog counts.

The controller was read only throughout: image 2.17.1619, source [`336e65d74a`](https://github.com/the-cloud-clockwork/agentihooks/commit/336e65d74a38776d1cced9d07b49d43d7f041e12). No restart, configuration change or production fix was made. Temporary profiling tools ran only on a task branch in GitHub and are absent from the delivered tree.

## Ten live passes

All times below are seconds on 2 January 2027. Controller log payloads were copied to the task by slave 0505 and 0506; the timing streams were read directly. Named counts are completed or refused timer attempts, not distinct tasks. An `Unasked` attempt contributes seconds but its count is cancelled. A bounded pass can revisit a fresh row within the same pass.

The category columns partition category wall time. Own-thread CPU and elapsed store-call time overlap those categories and each other; they must not be added as exclusive portions. Live telemetry does not separately identify GitHub wait. No missing GitHub seconds have been invented.

| UTC end | Wall | Named attempts | Named seconds | Unnamed seconds | Advances | Merged pulls | Residual | Own CPU | Store wait |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 14:06:56 | 64.302 | 48 | 46.822 | 0.000 | 16.550 | 0.000 | 0.930 | 24.516 | 15.083 |
| 14:08:29 | 36.095 | 23 | 35.387 | 0.476 | 0.000 | 0.000 | 0.232 | 6.217 | 3.977 |
| 14:10:49 | 59.560 | 65 | 54.203 | 0.010 | 4.914 | 0.000 | 0.433 | 33.640 | 7.250 |
| 14:12:53 | 55.389 | 72 | 54.962 | 0.007 | 0.000 | 0.000 | 0.420 | 26.649 | 6.825 |
| 14:14:51 | 60.506 | 54 | 58.420 | 0.022 | 0.000 | 0.000 | 2.064 | 25.906 | 16.666 |
| 14:16:36 | 40.228 | 7 | 13.630 | 26.485 | 0.000 | 0.000 | 0.113 | 20.611 | 1.067 |
| 14:18:50 | 55.015 | 54 | 53.928 | 0.273 | 0.000 | 0.000 | 0.814 | 25.742 | 14.529 |
| 14:21:00 | 55.446 | 62 | 54.397 | 0.028 | 0.000 | 0.000 | 1.021 | 26.489 | 9.799 |
| 14:22:53 | 55.801 | 72 | 48.192 | 2.333 | 0.000 | 4.710 | 0.566 | 27.185 | 10.304 |
| 14:24:50 | 54.644 | 72 | 52.885 | 1.080 | 0.000 | 0.000 | 0.679 | 25.982 | 18.038 |

Named attempts: 472.826/536.986 seconds (88.05%). Named landed fixes are the most expensive category in nine of ten passes. The exception at 14:16:36 spent 26.485 seconds on an unnamed fix. Unmergeable pulls and dependents were zero in all supplied records.

The ten outer step CPU measurements sum to 242.936 seconds; store call elapsed time sums to 103.540 seconds. These do not identify per-category CPU or exclusive network wait.

Alignment uses pass start plus engine start offset and wall. Nine log end times differ by less than one second; the abandoned first pass differs by 3.654 seconds. Its category wall 64.302 and outer step wall 64.319 still identify the same pass. Last category wall 54.644 and outer step wall 54.705 differ by 0.061 seconds.

## What repeats

`ready._bounded_rows` retains unfinished work and runs fresh rows through `_merge_row` and `_close_fresh`. Local `fresh_proof.require` checks receipts and landing evidence. It can read GitHub and analyse the landing's workflows, scripts and tests. If the local check permits closing, `_close_fresh` calls `LedgerClient.update_task`. The ledger independently checks the task and can refuse it because the check is absent from its running build. The fresh row remains eligible for later rounds.

The ten raw records contained **232** repetitions of this refusal, with check names varying:

```json
{"task":"t-flake-reader-retirement","reason":"ledger rig-grade-swarm refused: a fix closes only on a registered fresh session check: reopened-swarm-new-reader is not in this build yet, so the task waits for the next update"}
```

The immutable release still pointed to its 05:24 UTC revision when read at 14:33 UTC. Twelve of fourteen named sample check files were absent from that source. This confirms a backlog exposed to an older build; it does not supply the missing earlier backlog count.

There is no uniform one-second operation per distinct fix. Counts exclude interrupted `Unasked` attempts, rows can be retried, a cold proof can scan a source archive, and a refused close can traverse the stored ledger.

## Profiles in GitHub

Both runs used the exact controller source revision. They are isolated measurements, not live controller latency measurements.

[Real GitHub read profile, green](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/53312391483) used fourteen supplied task rows, empty local receipts, a local fake store and no hosted check-name service. Closure intentions were recorded in memory. No real ledger mutation ran.

| Scenario | Proof attempts | Wall | Own CPU | Instrumented GitHub GETs | GET elapsed |
|---|---:|---:|---:|---:|---:|
| Cold fourteen rows | 14 | 369.290 | 157.058 | 286 | 128.728 |
| Same fourteen, warm | 14 | 9.659 | 1.704 | 19 | 7.980 |
| Same seven rows, warm | 7 | 9.967 | 1.694 | 19 | 8.296 |
| Those same seven attempted twice | 14 | 19.550 | 3.389 | 38 | 16.207 |
| Defer two local unbuilt refusals | 12 | 9.763 | 1.721 | 19 | 8.067 |

GET elapsed excludes archive downloads and direct adapters, so it is a lower bound on that profile's total GitHub time. With cold caches the profile spent 202.849 cumulative seconds in `ci_only_sources.place`, including archive/source analysis; nested calls overlap. With warm caches one outstanding test-evidence scan accounted for essentially all remaining work through `tests_only_proof._missing`. Repeating exactly the same seven rows doubled its API calls and processor time. Merely skipping the two **local** unbuilt refusals produced **no measured gain**.

The profile also found one tests-only landing eligible to close despite a missing named check. A blanket rule skipping every absent check would change that outcome and is not supported.

[Ledger refusal profile, green](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/53313386970) reproduced the exact unbuilt refusal through the unchanged repository mutation code. It used an isolated SQLite database, one held task and synthetic completed tasks with one thousand description bytes each. The 17,190-row size follows the live pass's recorded row count. The fixture is not a copy of the live ledger and does not model live PostgreSQL or message-store latency.

| Stored tasks | Repeated refused closes | Wall | Own CPU |
|---:|---:|---:|---:|
| 100 | 7 | 0.041 | 0.036 |
| 100 | 14 | 0.078 | 0.070 |
| 17,190 | 7 | 1.230 | 1.225 |
| 17,190 | 14 | 2.438 | 2.428 |

At 17,190 rows, fourteen warm refusals spent 1.682 cumulative seconds in repository `_write`, including 1.128 in `hierarchy.sync` and 1.038 in `hierarchy.project`; document-fragment preparation took 0.309 and priority derivation 0.262. These nested times overlap. Thus an already-known refusal still pays for work across the stored task set. The first cold large-ledger attempt additionally spent 1.911 seconds in `_prepare`, mostly loading and preparing the whole entry; cold results are excluded from the warm comparison.

## Claims

| Claim | Verdict | Evidence |
|---|---|---|
| Named landed-fix proof/close work is the most expensive live category | Confirmed | Nine of ten passes; 88.05% of category wall |
| Cost grows with repeated pending-proof attempts | Confirmed | Same seven sample rows once versus twice: 9.967 to 19.550 seconds; GETs 19 to 38 |
| Refused-close cost also grows with total stored task count | Confirmed in isolated source profile | Fourteen warm refusals: 0.078 seconds at 100 rows versus 2.438 at 17,190 |
| A refusal about an absent build is repeatedly attempted | Confirmed | Exact live refusal repeated 232 times over ten passes |
| GitHub network waiting alone explains live wall time | Refuted | Live own CPU totals 242.936 seconds and store calls 103.540 seconds; isolated profile also has substantial source-analysis CPU |
| Open PRs, red gates or promotion task processing dominate the measured category | Refuted as the dominant direct work | Named fresh checks dominate; pull categories are small or zero; promotion refresh is a separate step. Red promotion can indirectly retain the backlog |
| Hive movement caused the increase | Refuted by the task's supplied timing | Rise preceded the move; controller remained on worker one. Placement was not independently remeasured here |
| Every absent check can safely be skipped before its first proof | Refuted | The isolated profile found a tests-only landing that can close |
| The full historical extra 25 seconds is assigned to this cause | Unproven | No baseline component table or pending-proof counts retained |
| A fixed number of live seconds will be saved by deferral | Unproven | No production change or controlled live comparison was made |

## One filed proposal

Cache an **observed ledger refusal** that explicitly says a check is absent from the running build, keyed by the task/check/landing and the relevant ledger build. Reuse it until that build or task changes, preserving first-time judgments, valid receipts and tests-only closure proofs. This is a proposal only.

Measured isolated gain: reducing fourteen repeated refused closes to seven at 17,190 stored tasks saved **1.208 seconds (49.56%)**. That is a measured component saving in the fixture, not a promised saving from the live 57-second pass. Skipping two local refusals alone saved nothing measurable. No other change was filed.

## Sources and retained proof

- Controller source: [ready.py](https://github.com/the-cloud-clockwork/agentihooks/blob/336e65d74a38776d1cced9d07b49d43d7f041e12/scripts/swarm/ready.py), [fresh_proof.py](https://github.com/the-cloud-clockwork/agentihooks/blob/336e65d74a38776d1cced9d07b49d43d7f041e12/scripts/swarm/fresh_proof.py), [tests_only_proof.py](https://github.com/the-cloud-clockwork/agentihooks/blob/336e65d74a38776d1cced9d07b49d43d7f041e12/scripts/swarm/tests_only_proof.py), [ledger_client.py](https://github.com/the-cloud-clockwork/agentihooks/blob/336e65d74a38776d1cced9d07b49d43d7f041e12/scripts/swarm/ledger_client.py).
- Repository path: `ledger_tasks.fresh_refusal`, `repository.sqlite.SQLiteLedgerRepository.apply_ops`, `repository.mutation.apply`, `hierarchy.sync` and document fragments, in the same pinned revision.
- Metric interpretation: [Tick report](../../docs/reference/tick-report.md) and [Tick engine steps](../../docs/reference/tick-engine-steps.md).
- Question and discussion: [issue 18251](https://github.com/the-cloud-clockwork/agentihooks/issues/18251).
- The task folder retains `proof.md`, `live-steps.json`, `live-merge-records.json`, the raw task comment, the exact refusal, joined component rows, build membership, profile JSON and the diagnostic scripts and requirements. Proof commands and outcomes are recorded there so a successor can reproduce the measurements without guessing.

The independent Prometheus query reproduced the earlier mean as 32.493 seconds. For the later window, an all-outcome counter-increase query gave 58.226 seconds and success-only gave 53.298; neither exactly reproduces the supplied 57.4. The selectors and raw answers are retained. The diagnosis rests on the ten direct component records rather than silently treating those differing aggregations as identical.

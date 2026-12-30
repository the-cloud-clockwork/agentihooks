---
title: Tick report
parent: Reference
nav_order: 70
---

# Tick report

`agentihooks swarm <id> tick-report` summarizes the newest tick passes of one swarm from the records every pass
leaves in Redis. It is the measurement behind the step budgets, the pass budget hold and the rollout stage checks.

```bash
agentihooks swarm <id> tick-report               # the newest 100 passes
agentihooks swarm <id> tick-report --passes 60   # the window the step budgets use
```

`--passes` takes 1 to 50,000; any other value is refused before Redis is read. The pass budget hold reads its own
window of the newest 10 passes.

## Output

Example output; the figures are illustrative:

```text
Tick report: 60 recorded passes
Pass p95: 41.204s
Gap p95: 19.031s; largest gap: 22.880s
Passes without retained steps: 0
Step  Count  Median  P95  CPU share  Process wide child CPU
reap  60  9.112s  14.511s  21.40%  3.120s
...
Lane slow  550 steps  64.20% CPU share
Lane tick  2940 steps  35.80% CPU share
Critical lane end p95: 38.402s
Step  Records  Late share  Abandoned  Held  Skipped  Dropped
metrics record  60  8.33%  5  0  0  15
...
CPU share uses the own thread CPU of retained steps, excluding the whole pass. Process wide child CPU counts every child the tick reaped while the step ran, so steps can count the same child.
```

| Line | Meaning |
|---|---|
| Recorded passes | How many pass records the window found; fewer than `--passes` when the stream holds fewer. |
| Pass still running, not counted | Printed only while a pass holds the tick lock and has stored a step: its id and its steps so far. No figure below counts it. |
| Pass p95 | The 95th percentile of pass wall time over the window. |
| Gap p95, largest gap | The idle time between the end of one pass and the start of the next. A gap well above the cadence means the scheduler fired late or a pass was refused. |
| Passes without retained steps | Passes in the window whose step records were already trimmed from `tick:steps`. |
| Step rows | One per step name, the step that used the most own thread CPU first: how many times it ran in the window, its median and p95 wall time, its share of the own thread CPU all retained steps used, and the process wide child CPU seconds. Registered engine steps appear under their registered name, such as `reap`; other rows name the function they time. Each launch the tick makes through the fenced runtime, such as a master start, adds `scripts.swarm.controller.FencedRuntime._refusal` and `scripts.swarm.controller.FencedRuntime.runtime_spawn`, which split the launching step's row into its placement refusal and its runtime launch; see [Timed rows inside a fenced spawn](tick-adapters.md#timed-rows-inside-a-fenced-spawn). Releases before pull request [#11141](https://github.com/the-cloud-clockwork/agentihooks/pull/11141) also recorded a `spawn` row and, from its spawn order, `scripts.tick.steps.place._spawn_order`, `scripts.swarm.tick._running` and `scripts.swarm.focus_budget.place`; see [Timed rows inside the removed spawn order](tick-adapters.md#timed-rows-inside-the-removed-spawn-order). That pull request removed the `spawn` step, and lane agents now launch through hub admission; see [Pulling work from the hub](../pillars/hives.md#pulling-work-from-the-hub). The whole pass measurement, `run_tick`, is left out. |

Times print with three decimals and CPU share with two; `n/a` means the window held no value. CPU share counts each step's
own thread CPU alone, which leaves out work a step hands to other threads. Step measurements can nest, so their shares
can overlap. The last column sums the CPU of every child the whole tick process reaped while the step ran, whichever step
started it, so it never ranks a step and never adds up to a total.

## Lane lines

After the step rows the report prints one line per lane, sorted by lane name:

```text
Lane <lane>  <steps> steps  <share>% CPU share
```

`<steps>` counts the step records of that lane in the window and `<share>` is their own thread CPU as a percent
of the own thread CPU of every retained step. Only registered engine steps record a lane, so the lane shares can add up
to less than 100 percent; a window with no lane records prints no lane line. `tick` is the critical lane, where every
step runs unless it declares `slow`; see [Lanes](tick-engine-steps.md#lanes) for which steps run in the slow lane.

The critical lane share decides whether each lane runs in a process of its own, killed at its deadline after
releasing its locks: that is built only when the critical lane line reads above 40 percent. The window is sixty
parallel passes after the post spawn report steps moved to the slow lane, as the pull request that moved them
records. Read it with:

```bash
agentihooks swarm <id> tick-report --passes 60 | grep '^Lane '
```

Without `--passes` the report reads 100 passes. The 43.61 percent below was read while the share still added reaped child
CPU, so it does not compare with a reading of today.

| Reading | Window | Source | Result |
|---|---|---|---|
| `Lane tick` 43.61 percent, no step in the slow lane | 50 passes on dev, before the move | stated in the pull request 9517 body, 3 November 2026; the command output and pass window were not retained | The post spawn report steps moved to the slow lane |
| `Lane tick` after the move | 60 parallel passes | not yet recorded | Decides whether lane processes are built |

Until the second reading is taken lane processes are not built: both lanes run as threads of one tick process (see
[Lanes](tick-engine-steps.md#lanes)).

## Outcome columns

After the lane lines the report prints the critical lane end and one outcome row per step name, sorted by name, from
the `tick:records` stream of the same passes:

| Column | Meaning |
|---|---|
| Critical lane end p95 | The 95th percentile over the window of the pass records' `critical_end_s`: the latest end of an engine step on the critical chain (outside the slow lane and not handed off to run after its group), in seconds from the pass start (start offset plus wall time). Passes that ran no such step carry no value and are left out. |
| Records | Engine step records of that step in the window, one per run, held or skipped run. |
| Late share | Percent of those records whose outcome is `late`: the step ran past its budget or was left running. Held and skipped records are not late. |
| Abandoned | Runs still going at their budget; the engine left them running and dropped their result. A run cut when its lane ended is not counted here. |
| Held | Runs refused because the step's earlier run for the same swarm had not ended. |
| Skipped | Steps dropped before they started, because their lane deadline had passed or a step they need was dropped, and steps rested because their interval had not elapsed since their last ended run (the `rested` field). A rested step starts no thread and counts as ended for the steps that need it. |
| Dropped | Writes that never applied. A finished run counts each write refused by compare and set; an abandoned run, whose result is unknown, counts each write domain it declares, its own actions domain included. |

Only steps the tick engine runs write these records; a window without them prints the header alone and
`Critical lane end p95: n/a`.

### Outcome values

Each `tick:records` row carries one `outcome`, checked in this order:

| Outcome | When | Counts as |
|---|---|---|
| `skipped` | The step never started: its lane deadline had passed, a step it needs was dropped, a handed off step was dropped before the pass workers ran it, or its interval had not elapsed since its last ended run (`rested` true; see [Interval enforcement](tick-engine-steps.md#interval-enforcement)). | Skipped |
| `failed` | The step raised. | Neither late nor dropped |
| `held` | The step's earlier run for the same swarm had not ended, so no thread started. A run that ended and only writes its timing holds nothing. | Held |
| `late` | The step was still running at its budget, or it finished with a wall time above its budget. | Late share; Abandoned too when it was left running |
| `ok` | The step finished within its budget. | None of the columns |

A late run that finished keeps its result: its writes apply, and only the ones refused by compare and set count as
dropped. An abandoned run never applies its writes, so all of its declared write domains count as dropped. A held,
failed or skipped record drops nothing. A skipped row stores `abandoned` false, so Abandoned and Skipped never count
the same row.

### Reading the outcome rows

```bash
agentihooks swarm <id> tick-report --passes 60 | sed -n '/^Critical lane end/,/^CPU share/p'
```

```text
Critical lane end p95: 38.402s
Step  Records  Late share  Abandoned  Held  Skipped  Dropped
metrics record  60  8.33%  5  0  0  15
reap  60  0.00%  0  0  0  0
CPU share uses the own thread CPU of retained steps, excluding the whole pass. Process wide child CPU counts every child the tick reaped while the step ran, so steps can count the same child.
```

The figures are illustrative. Here the metrics record step was left running at its budget in 5 of 60 passes, and
those runs lost 15 declared write domains between them. `reap` finished in budget on every pass. A step with Held
above zero overlapped its own earlier run; with Skipped above zero, its lane ran out, a step it needs was dropped, or
its interval had not elapsed.
Critical lane end p95 shows how late in a pass the critical lane steps finish, apart from the slow lane steps that
the pass wall time includes.

## Where the numbers come from

| Stream | One record per | Fields the report reads | Kept |
|---|---|---|---|
| `tick:passes` | Tick pass | `pass_id`, `start_ms`, `end_ms`, `wall_s`, `critical_end_s` | Newest 50,000 |
| `tick:steps` | Finished step | `pass_id`, `step`, `wall_s`, `own_cpu_s`, `reaped_child_cpu_s` | Newest 50,000 |
| `tick:records` | Engine step record | `pass_id`, `step`, `lane`, `outcome`, `wall_s`, `start_s`, `abandoned`, `held`, `skipped`, `rested`, `dropped` | Newest 50,000 |

A call timed inside a step with `timing.timed` is stored in one write with the record of the step around it, once that
step ends. Its journal line is still written when the call ends.

An engine step record also stores its `budget_s` and its count of compare and set `conflicts`. All three streams sit
under the swarm's own Redis key prefix. A pass record also carries its `critical_end_s`, the active agent count, the
steps that failed and its outcome (`success`, `stopped` or `error`). A pass ended by a store that did not answer reads
`error` as well. The report takes the newest passes, then reads
the step records from the newest back to the start of the oldest of those passes, less one minute for a store clock that
runs behind the controller's, and keeps the ones whose `pass_id` belongs to one of them. A record written after its pass
ended is newer, so it still counts. On 28 December 2026 a report over two passes read 99,045 step records of both streams
before this bound, for about 2,350 of its own.

## Failed passes

The report ends with the kept errors of failed passes, newest first, at most 200. Each line holds the pass id, its end
time, the error, `step`, the step that ended the pass, or `run_tick` for the pass itself, and `call`, the call that step
waited for: the line of our code it was made at and the library function that got no answer. The same fields go to the
controller's standard error in one `swarm_tick_pass_failed` line, so they are there too when the store takes no write.
A controller pass that fails outside a swarm's tick names its call on its `controller_pass_end` line, and its step when
one ran. An older entry may hold the error alone.

## What reads the same records

- **Step budgets.** Each pass raises a step's floor in `scripts.tick.steps.budgets.FLOORS` to the p95 of its last 60
  walls with fifty percent headroom; see [Tick engine steps](tick-engine-steps.md#live-budgets-floors-and-declared-intervals).
- **Pass budget hold.** Every pass counts how many of its last 10 pass records are above the target of the stage
  `AGENTIHOOKS_TICK_STAGE` names (`S1` 384, `S2` 240, `S3` 120, `S4` 60 seconds, default `S1`). At two or more
  rounds above target, the tick holds new spawns and sends the master one notice; the hold clears once fewer than
  two of the last 10 rounds are above target. With fewer than 10 records the previous decision stands.
- **Load budget.** CI runs a simulated pass and grades its `pass_p95_s` against a budget that only shrinks; see
  [Tick load budget](tick-load-budget.md).

## Scale proof at six, ten and fifteen agents

The scale proof runs the swarm at six, then ten, then fifteen agents on the workstation and pastes one report over
60 passes per stage on the task. The master judges each report against the stage table. The goal is fifteen agents
with every pass under the golden pass duration (`scripts.tick.engine.GOLDEN_PASS_S`, 100 seconds).

| Rollout stage | `STAGE_TARGETS` round target | Held when |
|---|---|---|
| `S1` (default) | 384 s | 2 or more of the last 10 passes are above 384 s |
| `S2` | 240 s | 2 or more above 240 s |
| `S3` | 120 s | 2 or more above 120 s |
| `S4` | 100 s | 2 or more above 100 s; the golden pass duration, the stage the fifteen agent goal needs |

Run one stage:

```bash
agentihooks swarm <id> set max-eng-agents=6 max-ci-agents=0   # then 10, then 15 agents in total
agentihooks swarm <id> tick-report --passes 60                # once 60 passes ran at that agent count
```

Read the `Pass p95` line against the stage target and the step rows against their budgets. The report prints the
p95, not the slowest pass, so the slowest pass under the golden pass duration at fifteen agents is proven only when
the pass p95 is well under 100 seconds and no step row's p95 approaches it; read single pass wall times from the
`tick:passes` stream when the p95 is close. Set `AGENTIHOOKS_TICK_STAGE` to the stage the passes meet, so the pass
budget hold guards it.

What the scale proof task delivered: two cuts that took the slowest repeated work out of each pass.

- The claim filter once read the saved fleet red listing, and the `fleet red notice` step carried a measured 30
  second budget so the save was kept; the quota notice median fell from 26.605 to 8.236 seconds over ten passes.
  The fleet red hold was cut later, and the step with it.
- The status publish reuses the health findings the pass already found. Its median fell from 10.932 to 9.244
  seconds over ten passes. See [Tick engine steps](tick-engine-steps.md#lanes).

After both cuts, ten passes on 4 November 2026 measured a pass p95 of 104.104 seconds and a gap p95 of 109.479
seconds: under the `S3` target, above `S4`. The three stage reports over 60 passes moved to a separate scale proof
task in the tick plan and were not part of this delivery.

`AGENTIHOOKS_TICK_CADENCE` sets the minimum interval of slow lane steps. The engine rests those steps until the
full interval since their last ended run has elapsed. The scheduler still starts passes every minute; the report
shows the resulting run counts and skipped records. See
[Cadence](../pillars/swarm.md#cadence) and [Swarm Tick](configuration.md#swarm-tick).

## Troubleshooting

| Symptom | Cause and action |
|---|---|
| `Tick report: 0 recorded passes` | No pass has recorded for this swarm. Check the swarm id, that the scheduler ticks (`TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-1h" --until now`), and the journal for `swarm_tick_record_failed`. |
| Many passes without retained steps | Steps outnumber passes, so `tick:steps` trims first. Read a shorter window. |
| No `Lane` lines | The window holds no step record with a lane. Check that the swarm runs the current tick code. |
| `Lane tick` above 40 percent | The critical lane takes more step CPU than the 40 percent threshold. Find its heaviest rows and check whether each needs to finish before spawn; one that does not can move to the slow lane, see [Lanes](tick-engine-steps.md#lanes). |
| No outcome rows and `Critical lane end p95: n/a` | The window holds no `tick:records` row: the swarm runs tick code from before the outcome columns, or no engine step ran. Check the journal for `swarm_tick_record_failed` with stream `tick:records`. |
| A step's Late share climbs | Its wall time is past its budget on those passes. Compare the step row's p95 with its budget in the timing table; a run still going at its budget is abandoned and its result dropped. |
| Abandoned and Dropped rise together | Runs are left going at their budget and their writes never apply. Raise the step's measured budget or make the step faster; until then its effects land only on passes where it finishes in time. |
| Held above zero | An earlier run of the same step has not ended. A held record never counts as abandoned; the run that holds it was left running on an earlier pass, either abandoned at its budget, which that step's Abandoned count shows over a window that includes the passes before the held ones, or cut when its lane ended, which the count does not show. |
| Skipped above zero | For a step declared above 60 seconds, or in the slow lane at a cadence above one minute, most skipped rows are rests inside its interval: a 120 second step that finishes after its pass starts normally rests for the next two minute spaced passes. In sixty such passes it runs about twenty times; the count depends on actual end times and pass spacing. Otherwise the lane deadline passed before the step started, or a step it needs was dropped; read the rows of the steps it needs and the lane's heaviest rows. |
| One step dominates p95 | Compare it with its budget in the timing table; a step past its budget is recorded late and the pass continues. See [Tick engine steps](tick-engine-steps.md#when-a-step-exceeds-its-budget). |
| Spawns stop and the master got a pass budget notice | 2 or more of the last 10 passes are above the stage target. Read the report over 10 passes to find the slow steps; the hold clears by itself once fewer than 2 of the last 10 recover. |

Related: [The tick](../pillars/swarm.md#the-tick), [Tick engine steps](tick-engine-steps.md),
[Tick adapters](tick-adapters.md), [Swarm elapsed thresholds](swarm-thresholds.md).

---
title: Coordination module groups
parent: Reference
nav_order: 100
---

# Coordination module groups

Every Python module of `scripts/swarm`, `scripts/swarm_v2`, `scripts/swarm_ledger`,
`scripts/hive`, `scripts/hub`, `scripts/events`, `scripts/inbox`, `scripts/gates` and
`scripts/tick` stands in exactly one group below, by the feature it serves. Each
group carries one mark. A failing group is deleted, not repaired. Hooks and
conditions are not part of this page.

Read on 23 December 2026 at commit `761024fb4`. With the failing groups deleted that day it holds 863 modules, 164555 lines and 68 groups. The thin task check left on 24 December, and the slice check, its classifier screen and the plan review the same day: the operator cut the planning they served.

| Mark | Meaning | Groups | Modules |
|---|---|---|---|
| works | Live evidence dated 16 to 23 December 2026 | 39 | 676 |
| fails | A failure that stops the feature, or proof that nothing calls it | 0 | 0 |
| unknown | Neither: something calls it or a person may run it, but no live use was seen | 29 | 187 |

## How to read the marks

- A mark speaks for the group, not for each function in it. A works group can
  hold dead functions.
- Works with a seen failure means the feature ran and also failed at times. The
  failure stands in the evidence column.
- A tick step that ran with nothing to do is not evidence that its feature works,
  so such a group is unknown.
- The Called by column lists files outside the group that import or launch its
  modules, those that use the most modules first. Tests, docs, the feature map and the finished case generators under
  `evidence/` do not count as callers, except a test driver that a workflow runs.
- Nothing calls it means no import, workflow, chart, container or shell script in
  this repository, no use in the bundle or the deployment repository, and no docs
  page with a command to run it. A command someone runs from memory would not show.
- Tick report means `swarm rig-grade-swarm tick-report`, read on 23 December 2026 at
  13:33 UTC. Its run counts cover the last 100 passes. The logs of the
  cluster pods were not readable from where this page was written, so pod counts
  and stream counts come from Prometheus.
- Module and line counts are of the commit above, less what was deleted. The member lists are kept
  current by a test.

## Adding or removing a module

`tests/test_docs_module_groups.py` fails when a module stands in no group or in
two, when a listed module is gone, when a member line cannot be read, and when the
failing list differs from the marks. Add the module's name to its group under [Members](#members). A module
that serves a new feature gets a new group there, with a row in the table.
The check before a push names such a module first, in its
[module groups page stage](prepush-gate.md#module-groups-page-stage).

The same test fails when a group marked fails names no operator order that keeps it,
when a deleted group names no commit or one of its modules is back, and when an
unknown group has no line under
[What would prove an unknown group](#what-would-prove-an-unknown-group).

### Names on every contributor page

The same functions read every Markdown page at the root and under `docs/`, and report each Python file or dotted
`hooks`, `scripts` or `tests` module a page names that is not in this repository, with the page and the name. A short
file name passes when any tracked file has it, and a name behind an existing module file, such as a function, is not
checked. `CHANGELOG.md`, `Swarm-v2.md`, `docs/research/` and a section whose level two heading starts with "Deleted" may
name what is gone; `changelog.d/` and `evidence/` are not read.

After moving or removing a module, correct the pages the check names. A sample name, or a file of another repository,
stands under its page in `tests/DOCS_ABSENT_NAMES.json`. An entry its page no longer needs is a fault too.

## Failing groups

None. The groups that failed are under [Deleted groups](#deleted-groups).

## Deleted groups

Nothing called these modules. Each group left with its tests, records and pages.
Three modules that first stood here as unused measuring code stay, each in the group it serves: `github_sampler`,
`quota_pace` and `corpus`. Their rows say why.

| Group | Modules | Commit |
|---|---|---|
| Unused event states | `scripts/events/states.py` | [`db50b551c`](https://github.com/the-cloud-clockwork/agentihooks/commit/db50b551c3b3277600505bb51b8cb634b517fcef) |
| Unused measuring code | `scripts/tick/cpu_measure.py` | [`aa23eeaec`](https://github.com/the-cloud-clockwork/agentihooks/commit/aa23eeaec66b8a183c09497a96c68590529a93f1) |
| Unused inbox and archive moves | `scripts/inbox/migration.py`, `scripts/swarm/archive_migration.py` | [`1d575abd4`](https://github.com/the-cloud-clockwork/agentihooks/commit/1d575abd4a8a4361a07a761ebd60d7383e593461) |
| Pod command endpoint | `scripts/swarm_v2/kubernetes/commands.py`, `scripts/swarm_v2/worker/control.py` | [`79847c3df`](https://github.com/the-cloud-clockwork/agentihooks/commit/79847c3df41f4abfc60ff7a2bb5efcfd0e839125) |
| Unused worker storage and outcome code | `scripts/swarm_v2/cache.py`, `scripts/swarm_v2/garbage_collection.py`, `scripts/swarm_v2/outcomes.py`, `scripts/swarm_v2/worker_storage.py`, `scripts/swarm_v2/worker/supervisor.py` | [`10821080c`](https://github.com/the-cloud-clockwork/agentihooks/commit/10821080c3208a4965cf30c6b5759e4f1e0d4b0b) |
| Unused session import and case results | `scripts/swarm_v2/case_results.py`, `scripts/swarm_v2/import_sessions.py` | [`ba589badd`](https://github.com/the-cloud-clockwork/agentihooks/commit/ba589badd0086709d3f10d7002eba2bd9a62a035) |

## Groups

| Group | What it does | Modules | Lines | Called by | Live evidence, 16 to 23 December 2026 | Mark |
|---|---|---|---|---|---|---|
| Tick engine | Runs the registered steps of one swarm pass, each with its budget and ports | 48 | 9243 | `scripts/swarm/cli.py`, `scripts/tick/steps/tasks.py`, `scripts/tick/steps/masters.py` and 119 more | Tick report of 23 December 13:33 UTC: 100 recorded passes, last tick 86 runs | works |
| Tick timer and stale tick watcher | Fires the tick from the scheduler on a single machine and alerts when it goes stale | 5 | 1249 | `scripts/swarm/cli.py`, `scripts/doctor/tick_delivery.py`, `scripts/tick/engine.py` and 5 more | None seen: the controller runs the tick, and the scheduler list of 23 December holds no tick cron | unknown |
| Swarm controller service | The process that leads the swarms, runs their passes and serves the control API | 30 | 6076 | `scripts/swarm/cli.py`, `scripts/swarm/lifecycle.py`, `scripts/swarm_ledger/adapters/swarm.py` and 99 more | Prometheus, 7 days: 223 controller pods over 74 revisions; `FencedRuntime.runtime_spawn` in the tick report | works |
| Swarm state store and fencing | Holds swarm config, claims and agent rows, and fences every write with the lease | 13 | 3123 | `hooks/context/claim_watch.py`, `scripts/swarm/naming.py`, `scripts/swarm/restore_parts.py` and 440 more | Tick report: `RedisStore.put_agent` 659 runs, `RedisStore.agents` 86 | works |
| Swarm command line and setup | The `agentihooks swarm` command, agent names, status, templates and first setup | 18 | 5780 | `scripts/swarm_ledger/adapters/swarm.py`, `scripts/swarm_v2/slave_seats.py`, and 117 more | `swarm rig-grade-swarm status` and `swarm list` answered on 23 December; `NameRegistry.resolve` 9086 runs | works |
| Snapshot, restore and reboot recovery | Saves a swarm to documents and puts it back after a loss or reboot | 5 | 1043 | `scripts/swarm/cli.py`, `scripts/swarm/refresh_job.py`, `hooks/context/master_checkpoints.py` and 15 more | `snapshot_job.start` 85 runs and `reboot.boot_pass` 85, but no written snapshot or restore was seen | unknown |
| Agent launch and runtime | Picks profile, model and effort, opens the agent session and checks that it joined | 44 | 8079 | `scripts/swarm/cli.py`, `scripts/hive/orders.py`, `scripts/swarm/status.py` and 116 more | `swarm launches`, 23 December: ten lane agents with an acknowledged start | works |
| Agent retirement and resume | Ends finished, dead or silent agents, frees their tasks and resumes held sessions | 20 | 3348 | `scripts/swarm/tick.py`, `scripts/swarm/cli.py`, `scripts/swarm/status.py` and 57 more | Tick report: `agents._reap` 84 runs, `_retire_ended` 3, `_stop_ended` 18. Seen failure: `_reap` hit `nats: timeout` 11 times on 23 December | works |
| Brain binding and task context | Gives each launch its brain binding and shows the context pack a task got | 4 | 511 | `hooks/config.py`, `hooks/context/brain_routes.py`, `hooks/context/brain_writer_hook.py` and 10 more | The binding file was placed on a hive on 23 December 11:20 UTC; `knowledge warm` 73 runs | works |
| Task claims and readiness | Ranks open tasks, decides which one a lane may claim and settles finished ones | 24 | 3846 | `scripts/swarm/tick.py`, `scripts/swarm/admission_view.py`, `scripts/swarm/cli.py` and 39 more | Status of 23 December: 9 claimed and 7866 done tasks; `tasks.rank_writes` 84 runs | works |
| Checked waits | Ends an agent's declared wait on checks, a reply or a task | 4 | 742 | `scripts/swarm/cli.py`, `hooks/context/swarm_heartbeat.py`, `scripts/gates/claim_stop.py` and 12 more | The swarm ended two check waits of this page's author by itself on 23 December, one green and one red | works |
| Dispatcher | Orders the claim queue, groups small tasks and wakes the dispatcher seat | 3 | 1038 | `scripts/swarm/cli.py`, `scripts/swarm/bottleneck_remedy.py`, `scripts/no_ledger_write_doctrine.py` and 10 more | `dispatcher.group` ran 83 times and `dispatch_seat.run` 65, but no order or group it wrote was seen. Seen failure: the rank worker missed its deadline twice on 22 December | unknown |
| Focus and operator priority | Holds or favours tasks by focus and operator order | 10 | 1285 | `scripts/swarm/dispatcher.py`, `scripts/tick/steps/__init__.py`, `scripts/swarm/capacity.py` and 32 more | Ledger rows: a focus set on two tasks on 23 December 13:00 UTC, both claimed by engineers about an hour later | works |
| Operator limits, grace and mail | Reads the operator's typed limits, keeps a pane he talks to and carries his writes to agents | 6 | 941 | `scripts/swarm/health/night_watch.py`, `scripts/swarm_v2/slave_seats.py`, `hooks/context/master_checkpoints.py` and 20 more | The pane check ran 512 times and `instruction expiry` 20, but no limit, grace or mail was seen | unknown |
| Phases, planning and plan trace | Derives phase state, adds a release phase's release task and traces a task's plan before the first edit | 6 | 840 | `scripts/swarm/cli.py`, `hooks/classifier/code_rules.py`, `scripts/swarm/cli_parser.py` and 8 more | `swarm trace-plan` answered pass for this page's task on 23 December; `phase_planning.planning_pass` 84 runs | works |
| Publishing and landing of agent work | Commits, checks and pushes an agent's work and hands a reviewed pull request to the tick | 16 | 3762 | `scripts/swarm/cli.py`, `scripts/swarm/ledger_events.py`, `scripts/gates/intent.py` and 48 more | `swarm publish` committed, checked and pushed this page on 23 December 14:00 UTC, and it landed on dev. `github_sampler` is a command a person runs, given in `docs/pillars/swarm.md` | works |
| Merge queue upkeep | Queues, orders and removes pull requests in a GitHub merge queue | 8 | 1617 | `scripts/swarm/cli.py`, `scripts/swarm/ready.py`, `scripts/ci_requeue.py` and 17 more | None in 7 days: the newest merge group run is of 14 December, since work now lands on dev directly | unknown |
| Dev and promotion watch | Watches dev runs, holds tasks on a red dev and files a task per failed job | 6 | 1146 | `scripts/tick/steps/tasks.py`, `.github/workflows/writer-lock.yml`, `scripts/swarm/tick.py` and 13 more | Ledger rows: 866 tasks filed from failed promotion jobs, the newest from a run of 23 December | works |
| Weekly delivery report | Computes the week's delivery numbers from GitHub | 2 | 367 | `scripts/swarm/change_class.py`, `scripts/swarm/fresh_proof.py`, `scripts/swarm/hold_expiry.py` and 2 more | The `delivery week` step ran 16 times, but no written report was seen | unknown |
| Swarm chat and ledger events to the inbox | Turns ledger writes and chat into inbox items for the agents they concern | 7 | 1891 | `scripts/swarm/cli.py`, `scripts/swarm/grouping.py`, `scripts/swarm_ledger/adapters/swarm.py` and 50 more | The `ledger event pass` ran 68 times and the page relay 85, but no item it made was seen | unknown |
| Master seat, launch and fallback | Keeps one live master: launch, wake, stall, move and take over | 26 | 5041 | `scripts/swarm/cli.py`, `scripts/swarm/tick.py`, `scripts/swarm/status.py` and 44 more | `swarm launches`, 23 December: a master seat live since 12:18 UTC; `tick_master.run` 83 runs | works |
| Extra master seats and slave seats | Scales master seats two and up and keeps a slave seat beside each master | 8 | 1912 | `scripts/tick/steps/masters.py`, `scripts/swarm/cli.py`, `scripts/inbox/store.py` and 33 more | `hive list`, 23 December: a slave seat joined complete; `slave_seats.run` 83 runs, `master_scale.run` 83 | works |
| Night watch and panic mode | Guards the front door, the spawn path and the error rate | 8 | 1918 | `scripts/swarm/cli.py`, `scripts/swarm/health/spawn_stall.py`, `hooks/context/blocker_window.py` and 30 more | `swarm panic status`, 23 December: off, 2 errors in the last hour of 60 allowed; `masters._night_watch` 67 runs | works |
| Swarm health findings | Finds stalls, starved steps, quiet hives and unclaimed focus work | 29 | 3388 | `scripts/swarm/status.py`, `scripts/swarm/cli.py`, `scripts/swarm/health/panic_call.py` and 65 more | `swarm blockers` lists its finding of 23 December 01:22 UTC: no agent has launched for ten minutes. Only its tests use `corpus`, `tests/swarm/test_health_corpus.py` and `tests/swarm/test_status_talk_wiring.py`: it replays recorded histories through the findings | works |
| Stage timing and bottleneck remedies | Times every task stage and runs a remedy for a standing bottleneck | 8 | 1741 | `scripts/swarm/cli.py`, `scripts/swarm/metrics.py`, `scripts/swarm/status.py` and 38 more | The `bottleneck remedy` step ran 83 times and `time left` 67, but no remedy or changed estimate was seen | unknown |
| Quota readings, capacity and autoscale | Reads each account's quota, sets seat caps and warns agents to hand off | 19 | 4224 | `scripts/swarm/cli.py`, `scripts/swarm/runtime.py`, `scripts/swarm_v2/deployed.py` and 64 more | `agentihooks balance` read live accounts on 23 December; `quota_notice.refresh` 84 runs. Seen failures of that call: 23 revision conflicts, 3 expired. Autoscale calls `quota_pace` under `scaling=quota`, by the operator order of 6 December that the swarm paces its scaling in quota mode | works |
| Swarm metrics and traces | Samples the swarm each pass and ships rows to the metrics store | 11 | 2144 | `hooks/classifier/evaluation.py`, `scripts/ci_budget/defects.py`, `scripts/swarm/dispatcher.py` and 24 more | Tick report: `metrics.record_pass` 15 runs, `metrics_outbox.sink_request` 998 | works |
| CI lab capacity and control | Reads the CI lab's capacity, sends it priority orders and watches node autoscaling | 3 | 300 | `scripts/doctor/lab.py`, `scripts/swarm/claim_hold.py`, `scripts/swarm/panic.py` and 6 more | The `lab capacity` and `autoscaler alert` steps ran 70 times each, but no reading or order was seen | unknown |
| Expert lineages | Runs one saved mission across a line of expert sessions | 6 | 934 | `scripts/feature_checks/expert_seats.py`, `scripts/gates/expert_stop.py`, `scripts/handoff/contracts.py` and 19 more | `swarm expert status`, 23 December: no running expert lineage; the step runs with nothing to do | unknown |
| Operator doc items | Links a done task to the operator's doc items it closes | 2 | 260 | `scripts/tick/steps/report.py`, `scripts/swarm/cli.py`, `scripts/swarm/run_window.py` | `doc_report.report_pass` ran 19 times, but no reported item was seen | unknown |
| Troubleshooting crew | Launches and steps the operator's troubleshooting crew | 1 | 572 | `profiles/package/skills/launch-troubleshooting-crew/scripts/crew.py` | None seen: only the crew skill starts it | unknown |
| Workflow tasks | Advances a task that names a workflow | 3 | 202 | `scripts/tick/adapters/host.py`, `scripts/tick/steps/__init__.py` | The `workflow runner` step ran 69 times at 0.006 seconds, with no workflow task seen | unknown |
| Unread key audit | Lists the swarm's keys no code reads | 1 | 180 | `scripts/cli_delegates.py` | None seen: `unread-keys` is a command a person runs | unknown |
| Record moves called from live code | One time moves that a live module, check or workflow still imports | 5 | 642 | `scripts/events/nats.py`, `.github/workflows/writer-lock.yml`, `scripts/doctor/cli.py` and 5 more | None seen: each runs only when it meets old records | unknown |
| Move commands run by hand | One time moves of records that a person starts | 5 | 636 | `hooks/context/plan_read_guard.py` | None seen: no code calls them. The plan guard allows `storage_migration/shared` as a command | unknown |
| Coordination gates | Refuses a coordination failure at the call that would commit it | 34 | 6469 | `scripts/swarm/cli.py`, `scripts/swarm/status.py`, `hooks/hook_manager.py` and 104 more | On 23 December the first read, recon, build and claim stop gates each refused a call of this page's author; `quiet.quiet_pass` 85 runs | works |
| Agent inbox | Durable messages between sessions, seats and the operator | 21 | 6179 | `scripts/swarm/cli.py`, `hooks/context/inbox_delivery.py`, `profiles/package/classifiers/trace-plan.corpus.yaml` and 137 more | Tick report: `exits.sweep` 87 runs, `wake.maintenance` 67, `InboxStore.send` 24. Prometheus, 7 days: 10637 deliveries to `hub-inbox-wake` | works |
| Master inbox pool | Shares front door mail between two or more live masters | 2 | 372 | `scripts/inbox/store.py`, `scripts/inbox/wake.py` | None seen: one master seat was live on 23 December, and the pool deals only with two | unknown |
| Swarm keys as NATS records | Answers the swarm's Redis commands from records in a NATS bucket | 12 | 3055 | `scripts/swarm/store.py`, `scripts/ci_lab/queue_steps.py` and 23 more | Prometheus, 7 days: 1.7 million writes to the `swarm-records` bucket; `StoreClient` 512 commands in the tick report | works |
| Events bus | Streams, state buckets and scopes the hub, hives and inbox talk over | 35 | 6684 | `scripts/hive/nats_grant.py`, `scripts/events/migrate_state.py`, `scripts/events/nats_migration.py` and 105 more | Prometheus, 7 days: 99949 messages on the swarm's event stream. Seen failure: its dead letter stream took 703 messages | works |
| Hub service | Runs the reactors, their leases, timers and the reconciler | 11 | 1490 | `scripts/hub/hive_loss.py`, `scripts/hub/launch_checks.py`, `scripts/hub/lifecycle.py` and 14 more | Prometheus, 7 days: 239 hub pods, 156102 deliveries to `hub-timers`, 768 writes to the reconciler bucket | works |
| Hub admission and lifecycle | Admits hive launches, watches claims and ends agents of a lost hive | 10 | 1782 | `scripts/hub/registry.py`, `scripts/hub/reconciler.py`, `scripts/hub/runner.py` and 2 more | Prometheus, 7 days: `hub-claim-lives` 360 deliveries, `hub-lifecycle` 229, `hub-hive-loss` 360 | works |
| Hub pull request events and waits | Takes GitHub webhooks and ends waits on checks and merges | 4 | 814 | `scripts/hub/registry.py`, `scripts/ci_lab/culprit.py`, `scripts/cli_delegates.py` and 2 more | Prometheus, 7 days: `hub-pulls` 5633 deliveries, `hub-wait-ends-checks` 14, 93 webhook pods | works |
| Hive service and headroom | The process on each hive: heartbeat, headroom, reports and settings | 28 | 4031 | `scripts/hive/cli.py`, `scripts/hive/launch.py`, `scripts/hive/remove.py` and 80 more | `hive list`, 23 December: every live hive with a heartbeat under 16 seconds old; `hive.scope.readings` 9087 runs | works |
| Hive launches and execution events | Places a launch on a hive, starts it there and reports or stops it | 16 | 4394 | `scripts/hub/admission.py`, `scripts/swarm/controller.py`, `scripts/hive/daemon.py` and 56 more | `swarm launches`, 23 December: eight lane agents started on two hives; three `execution-stop` consumers with 241 deliveries in 7 days | works |
| Hive join checks | Checks that a session on a hive has its home, brain and tools | 4 | 619 | `hooks/context/hive_join.py`, `scripts/hive/cli.py`, `scripts/hive/daemon.py` and 11 more | `hive list`, 23 December: twelve agents joined complete with no miss | works |
| Hive command line and credentials | Lists hives, mints members and signs their NATS and Redis logins | 18 | 4417 | `scripts/hive/create.py`, `scripts/hive/member_swarms.py`, `scripts/hive/remove.py` and 45 more | `hive list` answered on 23 December; 6634 writes to the hive credentials bucket in 7 days | works |
| Hive create and remove | Brings up a new Kubernetes hive or takes one away | 4 | 1346 | `scripts/hive/cli.py`, `scripts/hive/invite.py` | None seen: no create or remove was observed | unknown |
| Hive rollout | Drains and rolls one hive at a time on a release | 3 | 1058 | `deploy/helm/agentihooks-swarm/templates/hive-rollout.yaml`, `deploy/helm/agentihooks-swarm/templates/worker-hive.yaml`, `scripts/hive/cli.py` and 3 more | Prometheus, 7 days: rollout acquire and release jobs succeeded on two hives; one hive also ran two abandon jobs | works |
| Masters on hives | Recovers a master login on a hive and tells masters of a drain or loss | 3 | 159 | `scripts/hive/cli.py`, `scripts/hive/daemon.py`, `scripts/hive/remove.py` and 3 more | The `hive drain notice` step ran 75 times, but no notice or recovery was seen | unknown |
| Scheduled workflow runs on hives | Sends a scheduled workflow run to a hive and collects it | 4 | 289 | `scripts/scheduler/slots.py`, `scripts/hive/daemon.py`, `scripts/scheduler/core.py` | None seen: no run order was found in the streams read | unknown |
| Ledger server and API | Serves the ledger page and takes every ledger write over HTTP | 57 | 8872 | `profiles/package/classifiers/intent-check.corpus.yaml`, `scripts/swarm_ledger/ledger_core.py`, `scripts/tick/adapters/database_ledger.py` and 81 more | Ledger API calls of this page's author answered on 23 December; 143 API pods in 7 days | works |
| Ledger storage | Stores ledger rows, files and history in the shared database | 26 | 4470 | `scripts/swarm_ledger/api/routes.py`, `scripts/swarm_ledger/api/client.py`, `scripts/swarm_ledger/hierarchy_backfill.py` and 70 more | Status of 23 December counted 2300 open and 7866 done tasks from it | works |
| Ledger export and import | Moves a ledger between stores and imports old ledger files | 3 | 349 | `hooks/context/plan_read_guard.py`, `scripts/swarm_ledger/__init__.py`, `scripts/swarm_ledger/api/routes.py` and 4 more | None seen: it runs on an export or import command | unknown |
| Ledger page and watch events | Pushes changed ledger resources to open pages and watching agents | 7 | 835 | `.github/jobs/proofs/operations-cpu/action.yml`, `scripts/swarm_ledger/api/routes.py` and 5 more | None seen: no open page or watch was observed | unknown |
| Ledger clients and watchdog | Reads and writes the ledger for the swarm, times it and restarts a stale server | 10 | 1748 | `scripts/swarm/cli.py`, `scripts/tick/steps/host.py`, `scripts/swarm/controller.py` and 117 more | Tick report: `ledger_client.pass_state` 490 runs, `ledger_probe.observe` 85 | works |
| Ledger crew commands | Joining, comments, chat, alerts, answers and artifacts on a ledger | 17 | 4364 | `scripts/swarm_ledger/ledger_core.py`, `scripts/swarm_ledger/api_service.py`, `scripts/swarm_ledger/ledger_server.py` and 52 more | `agentihooks api join` answered member on 23 December; `LedgerClient.comment` 20 runs | works |
| Ledger creation, life and closing | Creates, archives, bins and closes a ledger | 9 | 762 | `scripts/swarm_ledger/ledger_server.py`, `scripts/doctor/cli.py` and 20 more | None seen: no create or close was observed | unknown |
| Ledger tasks, phases and plans | The ledger's rules for tasks, phases, plans, focus, groups and proofs | 26 | 5548 | `scripts/swarm_ledger/ledger.py`, `scripts/swarm/cli.py`, `scripts/plans/ingest.py` and 78 more | This page's task and phase were read and claimed through it on 23 December | works |
| Ledger backfills | Fills plan and hierarchy fields on ledgers written before them | 2 | 255 | `scripts/swarm_ledger/ledger.py` | None seen: a ledger command starts them | unknown |
| Workers in Kubernetes pods | Launches, watches and replaces one worker pod per task | 38 | 6260 | `scripts/swarm_v2/deployed.py`, `deploy/helm/agentihooks-swarm/ci/kind-smoke.sh`, `deploy/helm/agentihooks-swarm/ci/startup-refusal-proof.sh` and 42 more | None in 7 days: Prometheus holds no pod in a worker namespace, while the lane agents ran on hives | unknown |
| Worker image checks | Installs the pinned tools into the worker image and attests it | 5 | 681 | `deploy/worker/base-current.sh`, `docker/swarm-node/qualify.sh`, `.github/jobs/swarm-node-image/image/action.yml` and 11 more | The Swarm worker image workflow passed 62 times from 16 to 23 December. Seen failures: 2 runs, the newest on 23 December 05:58 UTC | works |
| Worker checkpoints and artifacts | Saves a pod worker's source and session so a replacement can continue | 16 | 2267 | `scripts/ci_lab/flakes.py`, `scripts/ci_lab/objects.py`, `scripts/swarm/snapshot.py` and 12 more | None in 7 days: it serves pod workers, and none ran | unknown |
| Operator terminal attach | Opens an agent's terminal on the operator's machine through herdr | 15 | 2592 | `scripts/swarm_v2/kubernetes/terminal.py`, `scripts/swarm_v2/deployed.py`, `scripts/swarm_v2/kubernetes/terminal_views.py` and 13 more | None seen: no attach was observed from a hive | unknown |
| Worker sizing and startup measures | Measures worker resources and startup time in CI jobs | 5 | 1385 | `.github/jobs/startup-stages/measure/action.yml`, `.github/jobs/worker-resources/measure/action.yml`, `.github/workflows/startup-stages.yml` | The worker resources and startup stages workflows both passed their measure job on 22 December 02:25 UTC | works |
| Swarm v2 commands run by hand | Validators, baselines, retention and catalog commands a docs page tells a person to run | 11 | 2048 | `pyproject.toml` | None seen: no code calls them, and a run by hand leaves no trace that was read | unknown |
| Backup and restore drill | Builds a coordinated backup set of the swarm's durable state | 2 | 663 | `.github/workflows/chaos.yml`, `tests/chaos/restore.py` | The Chaos workflow's restore job captured, wiped and restored a stream with it and passed on 22 December 00:47 UTC. The backup jobs of the live cluster are separate code | works |

## What would prove an unknown group

An unknown group stays. The proof named here turns its mark to works.

| Group | Proof |
|---|---|
| Tick timer and stale tick watcher | On a single machine with no controller, one tick started by the scheduler, and one alert after its ticks stop |
| Snapshot, restore and reboot recovery | One written snapshot, and one swarm put back from it |
| Dispatcher | One order or task group in the ledger that names the dispatcher as its writer |
| Operator limits, grace and mail | One limit or grace set by the operator that the next pass applied, and one mail it sent |
| Merge queue upkeep | One merge group that it queued, repaired or removed in a repository that still merges through a queue |
| Weekly delivery report | One weekly report written by the `delivery week` step |
| Swarm chat and ledger events to the inbox | One inbox item made from a chat line or a ledger event |
| Stage timing and bottleneck remedies | One remedy started for a standing bottleneck, or one time left estimate that changed with new timings |
| CI lab capacity and control | One capacity reading from the lab, and one order the lab confirmed |
| Expert lineages | One expert lineage that hands its mission to a second session |
| Operator doc items | One item of the operator's doc reported by `doc_report.report_pass` |
| Troubleshooting crew | One crew started by its skill and closed with a finding |
| Workflow tasks | One workflow task claimed, run and closed by the `workflow runner` step |
| Unread key audit | One audit report of the running system |
| Record moves called from live code | One old record met and moved by a pass, with its new form read back |
| Move commands run by hand | One run of each command on a copy of the live records, with equal counts before and after |
| Master inbox pool | Two live master seats, and one item dealt to each |
| Hive create and remove | One hive created with the command, joined, and removed again |
| Masters on hives | One master started on a hive, or one drain notice that reached a master there |
| Scheduled workflow runs on hives | One run order that a hive took and answered with a result |
| Ledger export and import | One ledger exported and read back from the file with the same items |
| Ledger page and watch events | One open page that shows a write made elsewhere without a reload |
| Ledger creation, life and closing | One ledger created, closed and gone from the home list when its time ends |
| Ledger backfills | One backfill run on a ledger that lacks the field, with the filled items counted |
| Workers in Kubernetes pods | One task worked to its end by an agent in a worker pod |
| Worker checkpoints and artifacts | One pod worker that stops and continues from its checkpoint |
| Operator terminal attach | One terminal attached to a running agent on a hive |
| Swarm v2 commands run by hand | One dated run of each command with its output |

## Members

### Tick engine

- `scripts/swarm`: `elapsed`, `hash_pages`, `redis_budget`, `refresh_job`, `tenure`, `tick`, `tick_activity`, `tick_heartbeat`, `tick_report`, `tick_stop`
- `scripts/tick`: `catalogue`, `cpu_worker`, `deadline`, `engine`, `hook_reads`, `metrics`, `new_step`, `pool`, `registry`, `sites`, `step`, `step_profile`, `view`
- `scripts/tick/adapters`: `calls`, `coordination`, `database_ledger`, `fakes`, `github`, `host`, `inbox`, `ledger`, `llm`, `metrics`, `processes`, `records_redis`, `runtime`, `writer_client`
- `scripts/tick/ports`: `__init__`, `contracts`, `records`, `source_control`, `tools`
- `scripts/tick/steps`: `__init__`, `budgets`, `common`, `host`, `live_agents`, `observe`, `report`, `view_wait`

### Tick timer and stale tick watcher

- `scripts/swarm`: `proof_tick`, `scheduled_tick`, `sd_notify`, `tick_reaper`, `tick_watch`, `timer`

### Swarm controller service

- `scripts/swarm`: `command_runner`, `commands`, `controller`, `controller_probes`, `gate_wait`, `holder_pod`, `lease`, `redis_grace`, `replica`
- `scripts/swarm_v2`: `__init__`, `auth_context`, `authority`, `contracts`, `control_service`, `controller`, `deployed`, `hosted_ledger`, `keyspace`, `operator_auth`, `records`, `standby`, `starting`, `telemetry`
- `scripts/swarm_v2/api`: `__init__`, `artifacts`, `commands`, `executions`, `health`, `readiness`, `recovery`, `server`, `tasks`

### Swarm state store and fencing

- `scripts/swarm`: `__init__`, `admission_view`, `fencing`, `held_key`, `hook_process`, `hook_redis`, `keyspace`, `live_binding`, `name_state`, `readable_swarms`, `store`, `store_faults`, `store_steps`, `swarm_priority`

### Swarm command line and setup

- `scripts/swarm`: `agent_up`, `clearance`, `cli`, `cli_parser`, `handoff_commands`, `instruction_cli`, `lane_settings`, `learned_cli`, `naming`, `probe`, `progress_data`, `rename`, `resolve`, `seat_classes`, `stack_env`, `stack_init`, `status`, `swarm_init`, `tasks_read`, `templates`

### Snapshot, restore and reboot recovery

- `scripts/swarm`: `checkpoints`, `reboot`, `restart_check`, `restore_parts`, `snapshot`, `snapshot_job`

### Agent launch and runtime

- `scripts/swarm`: `capabilities`, `content_refusal`, `default_models`, `effort_range`, `execution`, `execution_card`, `failed_panes`, `input_wait`, `lane_lines`, `launch_check`, `launch_endings`, `launch_evidence`, `launch_lines`, `launch_model`, `launch_starts`, `launches`, `model_catalog`, `model_pick`, `overlays`, `pane`, `pane_evidence`, `priming_trace`, `profile_choice`, `profile_first`, `prompt`, `remote_control`, `runtime`, `seat_launch`, `seat_spawn`, `session_model`, `spawn_counts`, `staged_compatibility`, `successor_fill`
- `scripts/swarm_v2`: `admission`, `hand`, `launch`
- `scripts/swarm_v2/runtime`: `__init__`, `base`, `codex`, `commands`, `local`, `observe`, `operations`, `pod_gone`, `process`, `routed`

### Agent retirement and resume

- `scripts/swarm`: `agent_lists`, `agent_reads`, `continuation`, `dead_resume`, `deliberate_exit`, `drain_watch`, `held_elsewhere`, `idle`, `lifecycle`, `lifetime`, `overrun`, `reaper`, `recovery_view`, `resume`, `retire_watch`, `revoked_seats`, `run_window`, `seat_heads`, `stale_nudge`
- `scripts/swarm_v2`: `restore_decisions`, `retention`
- `scripts/tick/steps`: `agents`

### Brain binding and task context

- `scripts/swarm`: `brain_binding`, `brain_place`, `context_view`
- `scripts/tick/steps`: `knowledge`, `note_index`

### Task claims and readiness

- `scripts/swarm`: `change_class`, `ci_only_sources`, `claim_hold`, `claim_lost`, `claim_order`, `coverage_ruling_check`, `dependency_branches`, `difficulty`, `done_gate`, `fresh_checks`, `fresh_proof`, `full_hive_offer_check`, `grouping`, `herdr_resume_check`, `hive_release`, `hold_expiry`, `join_answer_check`, `lab_backlog_check`, `lab_job_charge_check`, `lab_room_check`, `lab_start_check`, `landed_piece_order_check`, `prerequisite_wait`, `push_test_proof`, `readiness`, `recorded_launch_check`, `records_default_check`, `release_wait`, `test_signatures`, `tests_only_proof`
- `scripts/tick/steps`: `claims`, `generated`, `pending_scope`, `place`, `tasks`, `territory`

### Checked waits

- `scripts/swarm`: `install_wait`, `lab_wait`, `long_wait`, `pr_wait`, `run_wait`, `waits`

### Dispatcher

- `scripts/swarm`: `dispatch_seat`, `dispatcher`, `stage_cover`

### Focus and operator priority

- `scripts/swarm`: `downscale`, `downscale_work`, `focus_budget`, `focus_push`, `focused_urgent`, `freeze`, `orders`, `preempt`, `priority_sweep`, `swarm_lanes`
- `scripts/tick/steps`: `downscale`, `focus_push`, `freeze_expiry`, `orders`

### Operator limits, grace and mail

- `scripts/swarm`: `duty_state`, `hand_start_smoke`, `limits`, `operator_email`, `operator_grace`, `operator_mail`, `order_limits`, `progress_email`, `revive_smoke`, `seat_words_smoke`, `typed_time`, `unsent`
- `scripts/tick/steps`: `instruction_expiry`

### Phases, planning and plan trace

- `scripts/swarm`: `phase_planning`, `phase_projection`, `phase_state`, `phases`, `plan_cap_floor`, `trace_plan`, `trace_rows`

### Publishing and landing of agent work

- `scripts/swarm`: `after_save`, `automated_gc`, `close_outcome`, `close_steps`, `git_https`, `github_reads`, `github_sampler`, `gitlab_pull`, `landed_names`, `landing`, `landing_stop`, `linked_issues`, `live_proof`, `merge_release`, `name_wait`, `publish`, `publish_gate`, `publish_queue`, `pull_head`, `push`, `ready`, `review_rounds`, `stack`
- `scripts/tick/steps`: `review`

### Merge queue upkeep

- `scripts/swarm`: `master_queue`, `merge_path`, `merge_queue`, `queue_admission`, `queue_exit`, `queue_priority`, `queue_record`, `stall_queue`

### Dev and promotion watch

- `scripts/swarm`: `ci_speed`, `dev_push_watch`, `dev_red`, `fixer_pin`, `lost_runner`, `promotion_owner`, `promotion_watch`

### Weekly delivery report

- `scripts/swarm`: `delivery_week`
- `scripts/tick/steps`: `delivery`

### Swarm chat and ledger events to the inbox

- `scripts/swarm`: `control_notifications`, `delivery`, `delivery_batching`, `delivery_relations`, `delivery_scope`, `ledger_events`, `notice_text`

### Master seat, launch and fallback

- `scripts/swarm`: `affinity`, `lost_pane`, `master_alarm`, `master_critical`, `master_drill`, `master_fallback`, `master_launch`, `master_lock`, `master_loop`, `master_move`, `master_pin`, `master_prompt_stall`, `master_questions`, `master_refusals`, `master_retire`, `master_stall`, `master_start`, `master_tick_launch`, `master_wake`, `safety_nudge`, `seat_crons`, `seat_fence`, `take_master`, `tick_master`
- `scripts/swarm_v2`: `front_door`, `lease_file`, `revive_requests`, `stand_in`, `takeover`
- `scripts/tick/steps`: `master_loop`, `masters`

### Extra master seats and slave seats

- `scripts/swarm`: `slave_login`
- `scripts/swarm_v2`: `finished_seats`, `master_fence`, `master_fill`, `master_scale`, `master_seat_alarm`, `masters`, `masters_channel`, `slave_seats`

### Night watch and panic mode

- `scripts/swarm`: `blockers`, `incidents`, `night_watch_drill`, `outage`, `panic`
- `scripts/swarm/health`: `night_watch`, `panic_call`
- `scripts/tick`: `night_watch`

### Swarm health findings

- `scripts/swarm`: `stall_watch`
- `scripts/swarm/health`: `__init__`, `activity`, `checks`, `compute`, `corpus`, `counted_leftovers`, `early_ends`, `findings`, `focus_check`, `focus_unclaimed`, `fresh_wait`, `harness_pin`, `hive_writes`, `kept`, `lab_build`, `merge_stall`, `missing_ledger`, `missing_pods`, `order_check`, `order_waiting`, `ordering_dependencies`, `pane_watch`, `prompt_backlog`, `quiet_hives`, `report`, `restore_wait`, `rows`, `slow_links`, `spawn_stall`, `stall_blockers`, `standing`, `step_starvation`, `urgent_hold`, `verdicts`

### Stage timing and bottleneck remedies

- `scripts/swarm`: `bottleneck`, `bottleneck_remedy`, `bottleneck_status`, `grafana_alerts`, `stage_detector`, `stages`, `time_left`, `timing`

### Quota readings, capacity and autoscale

- `scripts/swarm`: `autoscale`, `capacity`, `host_budget`, `local_slots`, `offer_quota`, `provider_probe`, `quota_handoff`, `quota_notice`, `quota_pace`, `quota_refresh`, `quota_samples`, `quota_view`
- `scripts/swarm_v2`: `accounts`, `quota`, `registry`
- `scripts/swarm_v2/reconciliation`: `__init__`, `accounts`
- `scripts/tick`: `quota_compute`, `quota_path`

### Swarm metrics and traces

- `scripts/swarm`: `langfuse`, `langfuse_config`, `langfuse_read`, `metrics`, `metrics_ci`, `metrics_fleet`, `metrics_ledger`, `metrics_outbox`, `metrics_process`, `metrics_service`, `metrics_swarm`
- `scripts/swarm_v2`: `fleet_dashboard`

### CI lab capacity and control

- `scripts/swarm`: `autoscaler_watch`, `lab_capacity`, `lab_control`

### Expert lineages

- `scripts/swarm`: `expert_commands`, `expert_launch`, `expert_lineage`, `expert_mission`, `expert_seat`
- `scripts/tick/steps`: `experts`

### Operator doc items

- `scripts/swarm`: `doc_items`, `doc_report`

### Troubleshooting crew

- `scripts/swarm`: `troubleshooting_crew`

### Workflow tasks

- `scripts/swarm`: `workflow_job`, `workflow_runner`
- `scripts/tick/steps`: `workflows`

### Unread key audit

- `scripts/swarm`: `unread_keys`

### Record moves called from live code

- `scripts/events`: `nats_legacy`, `nats_migration`
- `scripts/swarm`: `engine_migration`, `learned_restore`, `sooner`

### Move commands run by hand

- `scripts/events`: `migrate_ready`, `migrate_state`
- `scripts/inbox`: `closed_life`
- `scripts/swarm`: `records_migration`, `time_retired_restore`
- `scripts/swarm_ledger/storage_migration`: `shared`

### Coordination gates

- `scripts/gates`: `__init__`, `__main__`, `base`, `brain`, `budget`, `build`, `build_landing`, `catalog`, `claim_stop`, `denied`, `enforcement`, `entry`, `expert_stop`, `first_read`, `front_lease`, `identity`, `import_failure`, `intent`, `intent_carry`, `intent_history`, `intent_judge`, `lift`, `log`, `modes`, `one_push`, `placement`, `plan_verdicts`, `progress`, `prompts`, `push_stop`, `quiet`, `recon`, `reruns`, `spent_files`, `subagents`, `talk`, `verdicts`, `watch`

### Agent inbox

- `scripts/inbox`: `__init__`, `addresses`, `bus`, `channel`, `channel_send`, `cli`, `codex`, `cron_text`, `dispatch`, `exits`, `inspection`, `links`, `look`, `note_age`, `outbox`, `receipts`, `receive`, `recipient`, `relay`, `seats`, `seen`, `store`, `wake`, `waker`, `warrant`

### Master inbox pool

- `scripts/inbox`: `intent`, `pool`

### Swarm keys as NATS records

- `scripts/events`: `record_names`
- `scripts/hub`: `record_sweep`
- `scripts/inbox`: `hold_failure`, `hook_records`, `old_volume`, `record_bell`, `record_buckets`, `record_client`, `record_commands`, `record_layout`, `record_step`, `record_store`, `record_sweep`, `record_waits`, `records`, `store_calls`

### Events bus

- `scripts/events`: `__init__`, `bus`, `catalogue`, `config`, `dead`, `deadlines`, `envelope`, `factory`, `lab_names`, `legacy_inbox`, `memory`, `nats`, `nats_again`, `nats_batch`, `nats_names`, `nats_payload`, `nats_readers`, `nats_remove`, `nats_replicas`, `nats_scope`, `nats_state`, `nats_sweep`, `nkey`, `redis_state`, `request_counts`, `resource_names`, `scheduler_state`, `scope`, `serve_timing`, `state`, `state_back`, `state_bus_cli`, `state_copy`, `subjects`, `tls_first`

### Hub service

- `scripts/hub`: `__init__`, `claims_first`, `free_hub`, `inbox_wake`, `inbox_wake_store`, `lease`, `owned_leases`, `projector`, `readers`, `reconciler`, `registry`, `runner`, `slots`, `split_loops`, `thread_cost`, `timers`

### Hub admission and lifecycle

- `scripts/hub`: `admission`, `admission_keys`, `admission_seats`, `claims`, `exit_holds`, `exits`, `handoff_ranking`, `hive_loss`, `launch_checks`, `lifecycle`, `master_grants`, `outages`, `preemption`, `readiness`, `release`, `seat_eligibility`, `seat_handover`, `seat_recovery`

### Hub pull request events and waits

- `scripts/hub`: `branch_heads`, `github_webhooks`, `pulls`, `wait_ends`, `webhook_deliveries`

### Hive service and headroom

- `scripts/hive`: `__init__`, `boot_clock`, `buckets`, `bundle_refresh`, `ceiling`, `config`, `config_inventory`, `config_probes`, `config_roles`, `daemon`, `daemon_failures`, `dispatch`, `fold`, `headroom`, `herdr_stats`, `hive_names`, `hive_state`, `linked_profiles`, `master_google`, `master_services`, `member_swarms`, `names`, `otel_presence`, `parts`, `pod_identity`, `presence`, `process_table`, `purge`, `quota_refresh`, `registry`, `repo_maintenance`, `reports`, `repositories`, `sweep`
- `scripts/swarm`: `hive_ledger`
- `scripts/swarm_v2/herdr`: `hive_agents`, `hive_entries`, `hive_lifecycle`, `hive_session`, `hive_view`

### Hive launches and execution events

- `scripts/hive`: `account_priority`, `account_slots`, `admission`, `drain_repeat`, `execution_events`, `execution_stop`, `handoff_order`, `lane_places`, `lanes`, `launch`, `launch_logs`, `launch_steps`, `native_priority_wait`, `orders`, `placement`, `placement_waits`, `pod_owner`, `pod_room`, `resume_order`, `spoke`, `starts`, `stop_names`, `work_state`
- `scripts/hub`: `starts`

### Hive join checks

- `scripts/hive`: `fresh_receipts`, `join`, `join_checks`, `join_report`, `workstation`
- `scripts/hub`: `fresh_receipts`

### Hive command line and credentials

- `scripts/hive`: `account_push`, `agent_hives`, `auth`, `both_stores`, `bundle_origin`, `bus_revocations`, `cli`, `code_names`, `invite`, `machine`, `nats_grant`, `nats_layout`, `nats_trust`, `own_bus`, `owned_machines`, `root_bus`, `scope`, `server`, `server_removal`, `setup`, `ssh_names`

### Hive create and remove

- `scripts/hive`: `create`, `create_github`, `create_render`, `drain_failures`, `remove`

### Hive rollout

- `scripts/hive`: `rollout`, `rollout_halts`
- `scripts/tick/steps`: `hive_rollout_halt`

### Masters on hives

- `scripts/hive`: `front_beat`, `login_screens`, `master_google_findings`, `master_hive_findings`, `master_login_recovery`, `master_notice`, `refused_logins`

### Scheduled workflow runs on hives

- `scripts/hive`: `run_collect`, `run_consumer`, `run_orders`, `run_placement`

### Ledger server and API

- `scripts/swarm_ledger`: `__init__`, `api_service`, `authority_context`, `composition`, `heap_snapshot`, `hive_work`, `ledger_authority`, `ledger_clock`, `ledger_files`, `ledger_health`, `ledger_layout`, `ledger_locks`, `ledger_names`, `ledger_route`, `ledger_server`, `ledger_stats`, `ledger_time_left`, `models`, `op_context`, `outbox_host`, `page_assets`, `page_policy`, `page_tips`, `ports`, `request_body`, `request_metrics`, `server_code`, `server_compose`, `server_handoff`, `server_lifetime`, `server_supervisor`, `services`, `warm_writer`, `write_timing`
- `scripts/swarm_ledger/adapters`: `__init__`, `hive`, `hooks`, `presence`, `safety_nudge`, `seat_crons`, `swarm`
- `scripts/swarm_ledger/api`: `__init__`, `admin`, `client`, `diagnostics`, `errors`, `hives`, `monitor`, `mutations`, `proofs`, `receipts`, `resources`, `routes`, `routing`, `schemas`, `services`, `summary`, `task_list`, `worker_writes`

### Ledger storage

- `scripts/swarm_ledger`: `lock_timing`, `prompt_read`, `storage`, `write_parts`
- `scripts/swarm_ledger/repository`: `__init__`, `alert_write`, `artifact_files`, `bin_storage`, `entry`, `events`, `folder`, `fragments`, `gate_read`, `heap`, `hierarchy`, `host_entries`, `legacy`, `live_rows`, `media_files`, `mutation`, `outbox`, `postgres`, `read_probe`, `refresh`, `rows`, `seeds`, `sqlite`, `stamp_retention`, `task_write`, `tracked`, `writer_copy`
- `scripts/swarm_v2`: `ledger_writer`

### Ledger export and import

- `scripts/swarm_ledger/storage_migration`: `__init__`, `__main__`, `hosted`

### Ledger page and watch events

- `scripts/swarm_ledger`: `ledger_events_ack`, `watch_ledger`
- `scripts/swarm_ledger/events`: `__init__`, `hub`, `patch`, `publishing`, `stream`

### Ledger clients and watchdog

- `scripts/swarm`: `ledger_client`, `ledger_host`, `ledger_layers`, `ledger_probe`, `ledger_read`, `ledger_watchdog`
- `scripts/swarm_ledger`: `hosted_probe`, `ledger_ca`, `ledger_link`, `ledger_watchdog_copy`

### Ledger crew commands

- `scripts/swarm_ledger`: `artifact_sanity`, `chat_ledger`, `chat_receipts`, `ledger`, `ledger_agent_ops`, `ledger_alerts`, `ledger_answer`, `ledger_artifacts`, `ledger_blockers`, `ledger_comments`, `ledger_crossings`, `ledger_gate`, `ledger_hook`, `ledger_media`, `ledger_notifications`, `ledger_priorities`, `ledger_relay`, `ledger_verdict`

### Ledger creation, life and closing

- `scripts/swarm_ledger`: `ledger_bin`, `ledger_close`, `ledger_closed`, `ledger_creator`, `ledger_life`, `ledger_size`, `ledger_sources`, `ledger_title`, `new_ledger`

### Ledger tasks, phases and plans

- `scripts/swarm_ledger`: `dependency_audit`, `ledger_core`, `ledger_duplicates`, `ledger_freezes`, `ledger_groups`, `ledger_kinds`, `ledger_orders`, `ledger_phase_cli`, `ledger_phases`, `ledger_plans`, `ledger_publish`, `ledger_rank`, `ledger_refuted`, `ledger_splits`, `ledger_swarm_lane`, `ledger_task_duplicates`, `ledger_tasks`, `ledger_workspace`, `merge_hold`, `plan_evidence`, `plan_packages`, `plan_ranges`, `plan_read`, `plan_shape`, `proof_ledger`, `task_branches`, `task_dependencies`, `workflow_task`

### Ledger backfills

- `scripts/swarm_ledger`: `hierarchy_backfill`, `plan_backfill`

### Workers in Kubernetes pods

- `scripts/swarm_v2`: `broadcast_bridge`, `filesystem`, `proof_swarm`, `supervision`, `supervision_agent`, `supervision_processes`, `supervision_protocol`, `supervision_runtime`, `worker_health`, `worker_home`, `workspaces`
- `scripts/swarm_v2/kubernetes`: `__init__`, `adapter`, `adoption`, `approved`, `cleanup`, `client`, `completion`, `diagnostics`, `failures`, `grants`, `jump`, `operator_terminal`, `pool`, `prompts`, `replacement`, `runtime`, `spec`, `storage`, `terminal`, `terminal_views`, `unschedulable`, `watch`
- `scripts/swarm_v2/worker`: `__init__`, `completion`, `git_auth`, `lease_renewal`, `start`

### Worker image checks

- `scripts/swarm_v2`: `image_attestation`, `image_probe`, `image_tag`, `worker_base_revision`, `worker_image`

### Worker checkpoints and artifacts

- `scripts/swarm_v2`: `session_export`
- `scripts/swarm_v2/artifacts`: `__init__`, `base`, `local`, `object_store`, `remote`
- `scripts/swarm_v2/checkpoints`: `__init__`, `capture`, `cards`, `git_capture`, `model`, `native`, `publisher`, `redaction`, `restore`, `runtime`

### Operator terminal attach

- `scripts/swarm_v2/herdr`: `__init__`, `attach`, `capabilities`, `catalog`, `deliveries`, `endpoints`, `operator_service`, `operator_setup`, `publications`, `reconcile`, `session`, `target`, `upkeep`, `viewer`, `visibility`

### Worker sizing and startup measures

- `scripts/swarm_v2`: `resource_bench`, `resource_profiles`, `resource_sampling`, `startup_bench`, `startup_stages`

### Swarm v2 commands run by hand

- `scripts/gates`: `intent_calibration`
- `scripts/swarm_v2`: `architecture`, `baseline`, `fleet_canary`, `fleet_view`, `migrations`, `revocation`, `validate_plan`
- `scripts/swarm_v2/artifacts`: `benchmark`, `publication`
- `scripts/swarm_v2/checkpoints`: `retention`

### Backup and restore drill

- `scripts/swarm_v2`: `backup`, `backup_jetstream`

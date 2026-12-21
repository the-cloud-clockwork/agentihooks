---
title: The Four Pillars
nav_order: 3
has_children: true
---

# The Four Pillars

AgentiHooks is organised around four pillars: Identity, Guardrails, Context Intelligence, Fleet Command. Each pillar covers one axis of running Claude Code and Codex agents.

The [swarm guide](swarm.md) covers fleet task execution, including [changing the kind of an existing task](swarm.md#changing-the-kind-of-an-existing-task), [ready on a task of any kind](swarm.md#ready-on-a-task-of-any-kind), [ready handoffs for tasks split across pull requests](swarm.md#ready-handoffs-for-split-tasks), [labelled halves for tasks without a plan](swarm.md#labelled-halves-for-tasks-without-a-plan) and [what the ready merge pass does when a pull request leaves the merge queue](swarm.md#ready-merge-pass-queue-exits), and [what it does when a pull request is marked unmergeable](swarm.md#unmergeable-entries).

See [recovering a released task after red checks](swarm.md#recovering-a-released-task-after-red-checks) for the handoff and branch continuation, configuration, owner safeguards and measured recovery time.

See [proof loop health findings](swarm.md#proof-loop-health-findings) for rerun exclusions, [pull request head changes](swarm.md#pull-request-head-changes), review counts, cap configuration and verdict examples.

See [stalled activity findings](swarm.md#stalled-activity-findings) for threshold configuration, wrapper loss recovery and investigation of active agents reported as stalled.

See [overrun report](swarm.md#overrun-report) for the 90 minute master report on an agent that holds one task too long, what counts toward its age, the agents it skips and how to check a report.

See [stall watchdog refreshed checks](swarm.md#requeued-pull-requests-and-refreshed-checks) for requeue waits, stale failure handling, fresh GitHub reads and [watchdog configuration](swarm.md#configure-watchdog-enforcement-and-limits).

For publication retries, see [publishing unchanged files](swarm.md#publishing-unchanged-files): automatic remote comparison, skipped gates and pushes, output and missing branch handling.

For publication during a swarm panic, see [publishing under panic mode](swarm.md#publishing-under-panic-mode): the registered fix and git config rule publish shares with the panic push guard, the refusal and what it leaves behind, publishing a fix and troubleshooting.

For publication through the CI lab, see [publishing through the lab](swarm.md#publishing-through-the-lab): `--via lab` and `--direct`, the grade before origin, the wait limits, the result's `lab_grade` field, each refusal and a repeat on an unchanged head.

For resumed work, see [publishing after a successor prepares a branch](swarm.md#publishing-after-a-successor-prepares-a-branch): branch selection, restacking, repository configuration and publication retries. See [recording a published upstream branch](swarm.md#recording-a-published-upstream-branch) for successor tracking setup, task metadata and pull request head checks.

For an existing pull request, see [continuing with one push](swarm.md#continue-an-existing-pull-request-with-one-push): retained branch selection, Stop behavior and lease failures.

See [Doctor timer pass](swarm.md#doctor-timer-pass) for what one Doctor timer step reads, its interval setting and how to measure its wall time per pass.

See [Master orders for its Doctor](swarm.md#master-orders-for-its-doctor) for how the watched master starts, resizes or stops its Doctor on the operator's quoted words, the thirty minute window, the relay notices on both ledgers and the refusals.

See [Inbox escalation sender exclusion](swarm.md#inbox-escalation-sender-exclusion) for master handoffs, escalation timing, configuration, message history and delivery evidence.

See [Inbox receiver read](swarm.md#inbox-receiver-read) for how the inbox detector resolves every receiver in a fixed number of Redis reads, the check command and the measured result.

See [Information only items](swarm.md#information-only-items) for which inbox wakes, seat holds, escalations and Doctor findings skip items sent with `--fyi`, how to send and inspect them, troubleshooting and delivery evidence.

See [Doctor measurement task readiness](swarm.md#doctor-measurement-task-readiness) for tune dependencies, application timestamps, configuration examples and releasing a read only seat with its recorded window.

See [worker execution lease through a controller rollout](swarm.md#worker-execution-lease-through-a-controller-rollout) for the lease and grant timing that keeps an Anton worker alive through a release, and why a worker exits 70.

See [controller replicas through a Redis outage](swarm.md#controller-replicas-through-a-redis-outage) for how a standby stands by through the outage while the leader fences itself and exits 75, the Redis grace window at container start, its configuration, log lines and troubleshooting.

See [one push per pull request](swarm.md#one-push-per-pull-request) for when a worker may open a pull request, when a push is refused while checks run, gate modes and troubleshooting.

See [plan tracing for promotion fixer tasks](swarm.md#plan-tracing-for-promotion-fixer-tasks) for usage, gate modes and the limits on run numbers in ledger prose, and [plan refusals in the gate log](swarm.md#plan-refusals-in-the-gate-log) for the row each refused plan writes and how Doctor rates counts it.

See [intent verdict timing](swarm.md#intent-verdict-timing) for why a ready pull request is judged before agent launches, the `at` and `persisted_at` verdict fields and how to measure ready to verdict, and [tick lock holder record](swarm.md#tick-lock-holder-record) for how a killed tick's lock is replaced at once, and [stop inside the service timeout](swarm.md#stop-inside-the-service-timeout) for the stop after 450 seconds without progress, how a stopped tick releases its locks and how its timeouts fit the tick holder.

See [the tick holder](swarm.md#the-tick-holder) for how the scheduler cron runs the tick under one machine lock, its stop times, the environment it passes and where its output goes.

See [one tick per machine and leftover tick reaping](swarm.md#one-tick-per-machine-and-leftover-tick-reaping) for the machine tick lock, how a tick reaps processes an earlier pass left, and [draining the old tick service](swarm.md#draining-the-old-tick-service) for how the systemd timer retire empties its service group.

See [hives](hives.md) for joining machines, roles, placement, launches on a hive, failover and fencing, and [deployment modes](../reference/deployment-modes.md) for where the controller, ledger and Redis run.

See [hive endpoint limits](hives.md#hive-endpoint-limits) for the hive endpoint request, handler and Redis time limits, the 503 it answers when Redis does not reply, and what a client does after it.

See [what an admission reads](hives.md#what-an-admission-reads) for the narrow ledger reads an events hub admission makes instead of the whole export, the order of its local checks and the ledger's claim gate verdict, the tasks selection with its parameters and refusal, the timing marks of its `late:` line, guards and troubleshooting.

See [handoff continuity on admission](hives.md#handoff-continuity-on-admission) for the handoff text, envelope and transfer an events hub admission hands its successor, when the transfer binds, how a reopen or a refused attach hands it back, and how to check it on a live swarm.

See [retiring a hub admitted agent](hives.md#retiring-a-hub-admitted-agent) for the idle, revoked, refused, stuck and mismatch retirements of a hub admitted agent, the order of retire, drop and hive stop, the claim life refund, what holds an idle agent, resent stops and troubleshooting.

See [headroom](hives.md#headroom) for what a hive's headroom reading holds, how it stays fresh while a launch runs, and why a hive with no fresh reading has no room.

See [workstation admission room and the swarm share](hives.md#workstation-admission-room-and-the-swarm-share) for the limits a local spawn on the workstation meets, how the forty percent swarm share yields to the hive's agent ceiling, and how to run twenty local workers.

See [automatic hive quota refresh](hives.md#automatic-quota-refresh) for subscription configuration, the first heartbeat, background refresh timing and troubleshooting a slot at cap zero.

See [Redis restarts](hives.md#redis-restarts) for how `agentihooks hive run` reconnects after a swarm Redis restart, its backoff, what resumes and troubleshooting.

See [worker hive Redis connection](hives.md#worker-hive-redis-connection) for where a Kubernetes worker hive gets its Redis URL and how to move it to a new swarm Redis through OpenBao.

See [promotion fixer intake](swarm.md#promotion-fixer-intake) for how one swarm per repository files and closes promotion fixer tasks, hands intake over and shows its owner, and [runner outage runs](swarm.md#runner-outage-runs) for the alert raised without a task when failed jobs failed on CI infrastructure, with the jobs that failed for want of a lost unit shard's output in [jobs that failed for want of shard output](swarm.md#jobs-that-failed-for-want-of-shard-output). See [red dev workflows outside the promotion gate](swarm.md#red-dev-workflows-outside-the-promotion-gate) for the Doctor finding raised when any other workflow fails five dev push runs in a row.

See [independent consumer failures beside a lost shard](swarm.md#independent-consumer-failures-beside-a-lost-shard) for mixed Sonar and shard check examples, separate fixer tasks and the fixed folding rules.

See [agent status comments](swarm.md#agent-status-comments) for when an agent's status comment amends its earlier one and when it posts a new comment at the end.

See [ledger artifacts](swarm.md#ledger-artifacts) for what the ledger accepts as an artifact, a master's plan publish, the two checks and refusal troubleshooting.

See [task ownership and master rulings](swarm.md#task-ownership-and-master-rulings) for phase and standalone task owners, ledger write permissions, claimant message refusals and fence configuration.

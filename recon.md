# Recon: item 6, core swarm store, slice 3 (scheduler documents)

The map, sizes and slice order are in recon.md of worktree master-323133-1651-2 and /home/iamroot/scratchpad/item6-core. Slice 1 landed as d4c59761e8.

## What will be built
- 3a, this branch: waits of long running processes leave the store. 22 December 09:05 UTC, bucket `scheduler`: 2,797 documents, 7 with a real schedule, the rest process waits; 5 documents changed in 60 s, all by waits; 39 writes/s there and about 14/s in the hive buckets.
- 3b, next: the documents that hold real schedules, and the once only markers (`delivered.*`, about 70,000), move to NATS behind AGENTIHOOKS_SCHEDULER_STATE_BACKEND, off by default. Open points: seat_crons.py and host_guard/sync.py build the Redis store by hand; the markers have no end; the copy must take the live documents only.

## Code areas touched
- scripts/scheduler/process_timer.py (wait, async_wait; Timer, wake and the cooldown go), scripts/events/scheduler_state.py (wake), scripts/hive/daemon.py (timer_state)
- Callers unchanged: hub/runner.py, swarm/controller.py, swarm/master_fallback.py, hive/lanes.py, hive/workstation.py, swarm_ledger/ledger_server.py, hooks/serena_router/app.py

## What might break
- A process relied on its wait to start the scheduler: kept, at the start of a wait and every 30 s.
- A process learned of a Redis outage from its wait: no. Since 4cbac452f1 the wait absorbs connection errors and timeouts itself. The hub's handler for a busy reply in its wait can no longer fire.
- A timer cancelled by hand with timer_cancel ended a wait early: gone, no code does it.
- During a rollout older processes still write waits; the runner still fires and reaps them.

## Regression tests
- tests/scheduler/test_process_timer.py (rewritten), tests/hive/test_daemon.py, test_outage.py, test_daemon_write_failures.py, tests/swarm_ledger/test_watch_loop_scheduler.py, test_follow_delivery.py, tests/events/test_scheduler_state.py
- Removed with the code they tested: tests/scheduler/test_wait_outage.py and the Timer tests

## Resources needed
- Redis bucket `scheduler`: 23 MB, 72,408 fields. No new key, service or setting.

## Protection plan
- Focused tests, type gate and Semgrep in GitHub on the exact head, one reader.
- Way back: revert the commit; nothing else reads the wait entries.

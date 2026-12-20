### Fixed

- A slow scheduler can no longer hold up hive heartbeats or the ledger writer. Process timers fall back to the local clock, and conflicting scheduler changes back off within a deadline.
- The hive reconnects after `AGENTIHOOKS_HIVE_RECONNECT_SECONDS` without a successful beat (default 120). A failed write leaves its helpers running.
- A returning hive refuses reap and retire orders older than 90 seconds. It checks for a live agent record again before reaping a name.
- The scheduler removes finished entries for every owner one hour after their due time, including stopped stopwatches.
- A session that runs `agentihooks seat brief` can continue when the swarm store is unavailable.
- The daemon saves distributed mode for members missing that setting so new herdr sessions use their hive's Redis connection.
- Swarm health reports a slow hive link after three Redis pings above 100 ms or a heartbeat gap over 30 seconds.
- A scheduler write now checks only its own document revision in one Redis call, so writes from other machines cannot keep aborting it.

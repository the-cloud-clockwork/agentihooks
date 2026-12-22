# Recon: item 6, core swarm store, slice 1 (families no code reads)

Map, sizes and slice order: message core6-1651 to main, 22 December 08:25 UTC. Sources: agent maps in /home/iamroot/scratchpad/item6-core and two read only folder maps of this session, checked by grep and live counts.

## What will be built
- Redis state stores stop writing the per key history list; hives stop copying order acks; the reclaims hash goes.
- `agentihooks unread-keys`: dry count by default, `--apply` gives a 7 day life, deletes nothing.
- The state history trim tool is removed.

## Code areas touched
- scripts/events/redis_state.py (RedisStateStore._write, queue_write, watch; AtomicStateStore script), scripts/events/state_history.py
- scripts/hive/orders.py, run_orders.py, run_consumer.py; scripts/hub/admission.py; scripts/swarm/store.py
- scripts/swarm/unread_keys.py, scripts/cli_delegates.py

## What might break
- StateStore.watch on Redis yields the current value alone. No production caller reads it on Redis: nats_migration and migrate_state read NATS.
- The Lua script's argument order changed by one place.
- A dropped order's reason was only in the acks hash; it is now a line in the hive's log.
- The Redis grant check: the state stores no longer send LRANGE, LTRIM, RPUSH; grants stay a superset.
- fencing imports: rows of a swarm without a fencing document must stay.

## Regression tests
- tests/events/test_redis_state.py, test_atomic_scheduler_state.py, test_state_backend.py; tests/hive/test_orders.py, test_run_orders.py, test_run_consumer.py, test_daemon.py; tests/hub/test_admission.py; tests/swarm/test_store.py, test_branch_continuation.py, test_redis_commands.py
- New: tests/swarm/test_unread_keys.py, feature map record unread-redis-keys

## Resources needed
- Production Redis 7.4.12, 1,858,896 keys, 2.75 GiB. Dry count at 08:40 UTC: 561,879 keys (wakes 429,439, history 130,948, scheduler hashes 1,469, others 23), 22 s.
- One hash alone is 240 MiB with 429,301 fields; its expiry frees it in one step, so the pause is measured in GitHub.

## Protection plan
- Focused tests, type gate and Semgrep in GitHub on the exact head; a production size run against a real Redis.
- Way back: revert the commit; nothing read what is no longer written. `PERSIST` undoes a life within the 7 days.

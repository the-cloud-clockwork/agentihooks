# Item 6, ledger modules: direct Redis use in scripts/swarm_ledger

Lines are origin/dev at 2921c57668. Live figures: one read only SCAN of production Redis at 01:57 UTC on 22 December
2026 (1,857,298 keys), sizes from MEMORY USAGE. Prefixes: S = agentihooks:swarm:<slug>, H = agentihooks:hive:<id>,
I = agentihooks:inbox or H:inbox.

## Commands issued by the ledger modules: 17 sites

| Site | Holds | Key | Live keys, bytes | Lifetime | Other readers and writers | Needs beyond the store layer | Group |
|---|---|---|---|---|---|---|---|
| api/worker_writes.py:36, 37 | refusal code of a stale worker write | S:hosted-worker-refusals (hash) | 0 | 1 day | none | nothing | goes |
| ledger_workspace.py:225 | all hosted tasks' files, one value per hive | H:workspaces:files | 4, 98,704 | 1 day | none since 47c55fe097 (#12201) | nothing | goes |
| api/proofs.py:99, 107, 154, 252 | parent and owner of a proof ledger | S:proof-creator (hash) | 0 | none | swarm/master_stall.py:81 reads; RedisStore.remove, export, restore by prefix | create only if absent, which create() gives | could move, see below |
| ledger_workspace.py:223, 257 | one task's work folder files | H:workspaces:files:<slug>:<task> | 1,083, 67,765,632, largest 327,816 | none | hub/admission.py:512 reads; RedisStore.remove deletes by pattern; hive/orders.py calls the writer each 15 s | write grant per hive member, delete by swarm | waits: hive |
| ledger_workspace.py:224, 246 | last lines of hosted tasks | H:workspaces | 4, 408 | 45 s | hive/orders.py calls the writer | expiry | waits: hive |
| ledger_workspace.py:230 | hive that last launched the task | S:work-folder:<task> | 3,121, 427,008 | none | hub/admission.py:511 reads, :673 writes; launch.py, supervisor.py and codex.py write through launched_on | prefix delete, export and restore with the swarm | waits: core |
| api/hives.py:84 | sessions per account slot of a hive | H:sessions | 4, 2,128 | 45 s | hive daemon writes; routing/reservation.py, routing/aggregate.py, hive/launch.py, hub/admission.py read | expiry, read inside the launch slot script | waits: hive |
| ledger_alerts.py:259, 264 | alert already sent mark | I:alert-sent:<slug>:<alert> | 1,597, 166,776 | expiring | none outside the module | expiry | waits: inbox |
| chat_receipts.py:19 | whether an inbox item exists | I:item:<id> | inbox | inbox | scripts/inbox | inbox index | waits: inbox |
| api_service.py:462 | nothing, a ping before a relay replay | none | 0 | none | none | nothing | waits: inbox |

## Client handed to another module: 19 sites

| Sites | Owner of the keys | Group |
|---|---|---|
| api/hives.py:87, 111, 114; api/monitor.py:72, 74; ledger_authority.py:93, 185, 201, 211 | scripts/hive auth, registry, headroom | waits: hive switch; no ledger change needed |
| ledger_authority.py:241 | names, already on NATS; the client is only its Redis fallback | done |
| api_service.py:358, 360, 401, 403; ledger_hook.py:191, 207; ledger_relay.py:47; ledger_server.py:382; ledger_tasks.py:895 | swarm store, agents, masters, progress marks, waits, model catalogue, fresh proof receipts | waits: core |

## Groups

- Goes now, 3 sites: written and never read. Neither is served by Postgres; the refusal code reaches the caller in the
  409 answer and the files are in the per task copies.
- Could move without the core store, 4 sites, 0 live keys: proof-creator. A bucket for it enters
  state.FLEET_BUCKETS, which widens the controller and ledger grants. scripts/ci_hive_nats_grants.py requires those to
  equal antoncore's users.yaml, so both repositories must change in lockstep. RedisStore.remove, export and restore
  handle the key by prefix today and would each need a store path. It frees no memory.
- Waits, 10 sites, plus 18 of the 19 handed clients: listed above with the owner that must move first.

## Working behaviour to keep

- A 409 keeps its code and message for a stale claim, a wrong target and a changed specification.
- A successor on any hive, the hub seeds and the controller mirror read the per task copy, which has no expiry.
- The ledger page reads the 45 second lines, else the mirrored folder.

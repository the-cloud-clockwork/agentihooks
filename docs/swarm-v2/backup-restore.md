# Swarm v2 backup manifests and restore drills

Package SV2-RET-04. A backup set counts only once an isolated restore drill has rebuilt state from the backup alone
and answered a historical query; an upload by itself is never accepted.

## Capture

`scripts.swarm_v2.backup.capture(sources, backup_store, now)` copies one coordinated set into a content addressed
backup store and returns its set id, the sha256 of its manifest:

| Component | Source | Notes |
|---|---|---|
| `catalog` | the session catalog file | copied with the SQLite backup API; chunk and vector projection tables are dropped from the copy |
| `ledger` | ledger export bytes | |
| `coordination` | swarm coordination snapshot bytes | |
| `brain` | brain backup export bytes | |
| objects | every archive object the catalog manifest names, plus every checkpoint object | each digest is `present` or carries the read error |

Each component records its digest, byte size, `version` and encryption `key_id`. The manifest records `format`
(`1.0`), the `corpus` the set belongs to, `captured_at`, `query_sha256` (the digest of the agreed historical
query's answer on the source), the object inventory, the checkpoint object lists per task and `omitted_projections`.
A source object that is missing or altered is recorded with its error and never copied or replaced.

## Restore

`restore(backup_store, set_id, root, access)` takes an `Access(grant, keyring, versions)`. Before it writes
anything it refuses a manifest whose format major differs from this release, a grant whose corpus is not the set's
corpus, any component whose `key_id` is not in the keyring and any component whose `version` the caller does not
accept. The target must be empty, or
hold a `restore.json` marker naming the same set; a rerun into that folder resumes, and content addressing keeps
object copies idempotent. Every object is read back through its digest. Objects missing from the set are returned as
`irrecoverable`.

`rebuild(catalog, grant, projections, now)` rebuilds the omitted chunk and vector projections for every retained session
from the restored events.

## Drill

`drill(backup_store, set_id, Drill(root, access, projections, query, task_id, clock))` restores, rebuilds, runs the
agreed historical query against the restored catalog and objects, counts it answered only when its answer matches
`query_sha256`, and reads every object of the designated task
checkpoint. Its report names its `set_id` and carries `backup_restore_verification_status`:

| Status | Meaning |
|---|---|
| `verified` | the query answered, the checkpoint recovered, nothing irrecoverable |
| `partial` | the query answered and the checkpoint recovered; the listed objects are irrecoverable |
| `failed` | a component failed its digest, the query failed or the checkpoint did not recover |

A refused restore raises `Refused` and produces no report. The report also records `recovery_point` (the set's `captured_at`) and `recovery_time_seconds` measured by the
drill clock. Both are observations of that drill, not guarantees.

## Registry and retention

`Registry(path)` keeps one entry per set. `record` starts it `uploaded`. `Registry.drill(backup_store, set_id,
attempt, plan)` runs the drill itself and stores its status and report digest (`recorded`, which leaves out
`recovery_time_seconds`), so no caller can hand it a report.
An older attempt is refused before anything runs; the same attempt with the same report is a no-op, and the same
attempt with a different report is refused. `accepted` is true while the latest drill is `verified` or `partial`.
`preserved` names the newest set any drill accepted, and keeps naming it after a later failed drill, so retention
keeps it. `retention_allowed` is true only while the newest set is `verified`, so a
newer unverified, partial or failed set stops destructive retention until coverage is restored.

## JetStream

`scripts.swarm_v2.backup_jetstream` is the JetStream part of the backup. It writes to the same content addressed
archive and reports the same status words; a JetStream set has its own manifest digest.

| Call | What it does |
|---|---|
| `capture(Server(url, credentials), store, now)` | reads every owned stream with read only calls and returns the manifest digest |
| `capture(Server(url, credentials, inbox=prefix), store, now, names)` | reads the named streams alone, with a login that may list nothing |
| `restore(store, set_id, server, force=False)` | recreates the captured streams in an empty server at `server.replicas`, the stores in `server.copied` with three copies, and returns their names |
| `verify(store, set_id, server)` | compares the server with the manifest and returns the status report |
| `drill(store, set_id, server, force=False)` | restores, then verifies; a stopped restore reports `failed` with its error |

Owned streams are named `AGENTIHOOKS-*` or `AGENTIHOOKS_*`; every `KV_*` stream is a KV bucket and is captured too.
Other streams on the server are left out. Capture uses `streams_info`, `consumers_info` and `get_msg` only, so it
creates no consumer and never drains a work queue. Stream and consumer listings are read page by page until a page
adds no new name, and each stream is read for at most the message count its listing reported.

A capture by names records no consumer. It reads each stream through one short lived reader that sends every message,
at most 32 MiB ahead of what was confirmed, and then asks the stream's leader for single messages until it holds no
newer one. A login that may not make a reader, and a stream that drops what was read, get `get_msg` for every
message, and so does the rest of a stream whose reader stays silent `TRIES` times in a row.
The records pass through a file and are stored chunk by chunk, so memory never holds the stream. The capture reads each
stream to its end while others write, and a record rewritten during the read is kept once, as its newest. A read the
server does not answer in time is asked again, `TRIES` times in all. A named stream that does not exist is refused.
Before a stream is done, the stored messages are compared with the state the stream reports after the read. It still
holds at least its message count less the sequences after the range that was read, and all of those were there during the
read. A copy with fewer messages from the stream's first sequence on is compared once more after `LAG_S` seconds, since a
follower may drop an aged message before the leader does, and is then refused with the stream's name and both numbers.
`compared` makes this comparison and gives both numbers. The hourly records backup calls it too, with the newest record of
each name it read, less those whose own end passed more than half a minute before.
`tell` is called with each step and its stream before the step starts. `agentihooks bus-backup` runs this mode against an
object store and drills every copy; see `docs/reference/cli-commands.md`.

The manifest holds `format`, `part`, `captured_at`, `streams` and `buckets`. Each stream records its config, its
durable consumer configs, `first_seq`, `last_seq`, `messages`, a `digest` over the messages in sequence order and the
archive digests of its `chunks` (at most 4096 messages or about 16 MiB of data each, 512 messages in older copies, holding subject, sequence, headers and base64 data).
KV streams also record `keys`, the live keys after delete and purge markers. `buckets` maps each bucket name to its
stream, `keys` and `last_revision`. Chunks keep every header as stored, `Nats-Msg-Id` and `KV-Operation` included.
Restore republishes them without the `Nats-Expected-*` publish conditions, and the digest leaves those out too,
because the server would check them again against a history that the stream limits already trimmed.

Restore refuses a server that already holds an owned stream unless `force` is set; a forced restore deletes the
owned streams the manifest names and leaves the others. Each stream is created at `server.replicas` replicas, which
defaults to the bus replica count in `AGENTIHOOKS_BUS_REPLICAS`, starting at its captured first sequence with a
temporary filler subject and without its message and byte limits, so filler messages never evict or refuse a
captured one. Every message is republished in order, and the sequences the source no longer holds are filled with
filler messages that are purged once the stream is complete, so sequences and KV revisions match the source. Every
acknowledgement is checked against the captured sequence; a mismatch stops the restore. The captured config is then
applied unchanged at the created replica count, so the bus provisions a restored stream again exactly as it does the
source. Durable consumers are recreated after the messages, except on an interest retention stream, where they are
created before the first message so the server keeps what they had not acknowledged.

A state store named in `server.copied`, which defaults to `AGENTIHOOKS_BUS_COPIED_STORES`, is created with three
replicas from the start, so the restart of the server that leads it does not stop it. While fewer than three servers are
up it is created at `server.replicas` instead, and standard error says so:
`restore: KV_names gets 1 instead of 3 copies: a server that would hold a copy is down`. The servers decide who is up:
one that was stopped counts as down at once, and one that was killed once nothing was heard of it for 150 seconds
(`orphMax` in nats-server 2.15.4). The throwaway server of `agentihooks bus-backup` is given an empty list.

| `status` | Meaning |
|---|---|
| `verified` | every stream matches the manifest in counts, sequences, digest, consumers and live keys |
| `partial` | some streams match; `lost` names each stream that does not and the facts that differ |
| `failed` | no stream matches, or the restore stopped (a missing or altered chunk, a shifted sequence, a server refusal) |

### The inbox of a swarm

The stream `AGENTIHOOKS-<swarm in hex>-h-<hash of STATE_inbox>` holds each message once and a mark for each one a seat
took. Messages reach a seat through the swarm's event stream, which is in no copy, so a restored inbox sends nothing by
itself. A message that is sent again under its own id after the restore, as the sender's side does for one still open, is
dropped when its mark says it was taken before the copy, and is delivered when it was not. So nothing that was taken,
answered or closed after it was taken before the copy comes again. What was taken after the copy was made has no mark in
it and can come a second time if it is still open.

## Restore drill in the chaos harness

`python -m tests.chaos.restore --folder <new folder>` proves the JetStream part against a live loaded swarm bus. It
is the `restore` job of the Chaos workflow, dispatched by hand beside the `chaos` job.

1. Start a pinned `nats-server`, two chaos hubs with the hub reconciler and three chaos hives, and offer one task
   every `--offer-s` seconds for the warmup.
2. Once a hive is launching, pause every hub and hive (SIGSTOP), so nothing writes to the bus between the capture
   and the restore and the capture is the recovery point.
3. Capture the set into an archive under the run folder, kill NATS, wipe its storage, start an empty server on the
   same port, restore the set and verify it against its manifest, then resume the fleet. A restore that raises is
   journalled with its error and still verified, so the audit reports it, and the drill fails.
4. Publish a `reconcile.requested` event for the swarm and wait until the hub reconciler's `completed` stamp in the
   `hub-reconciler` bucket passes the request time. The request's handler does nothing itself: the reconciler's pass
   runs on the hub loop at most once per `INTERVAL_MS` (five minutes), and the restore brings back the stamp from
   before the capture, so the pass is observed up to 330 seconds after the request.
5. Keep offering for `--window-s`, stop offering, drain, and audit the merged journals with
   `tests.chaos.audit.restore_report`.

The drill exits 0 only when every stage (capture, wipe, restore, verify, reconcile request, reconciler pass) was
journalled in that order, the restore raised no error and verified, work was offered and launched, and no offered
work was lost, still running when the drill ended, claimed by two hives at once, launched again after it completed,
or left with an exit no hub handled. Work a hive was launching at the capture can be reaped by that hive after the
restore and launched once more under the same claim; it exits and settles once, so the audit counts it as neither
lost nor duplicated, and `launches` exceeds `offered` by one for each such task. `report.json` records the verify
status, the restored stream count, any restore error, the restore duration from the wipe until the streams were
restored (verify excluded), the capture age at that point and how long after the request a reconciler pass was
observed.

With `--records <records.py>` the drill proves a kept set of the hourly records backup instead. It takes the set from
`RECORDS_FOLDER`, the newest one that holds the keys or the one `--records-set` names, makes the two record streams
with one copy each on its own empty server, loads the set with the backup's own script and only then starts the fleet.
The capture age counts from the time in the set's name. The set is `verified` when the keys and parts of each stream
equal the set, less the records whose own end passed since; `report.json` holds the counts under `records`. The audit
covers the scratch swarm's work on that server, not the production queues, which the set does not hold.

The chaos hubs keep a per process fakeredis store with no execution registry, so the drill's reconcile pass proves
the request and the pass run on the restored bus, not a repair of executions; the live restore drill reconciles a
scratch swarm with a real store.

## Limitations

- The grant's corpus gates a restore and its projects gate the query and the rebuild; its principal is not checked
  against an operator role, because no stored grant exists for backup sets yet.
- The historical query is chosen by whoever captures the set; `query_sha256` binds the restored answer to the
  answer at capture, so it catches drift and loss after capture, not a wrong query chosen at capture.
- Encryption happens in the storage layer; this module records key ids and checks them against a keyring.
- The evidence is fixture-only: local folders and a SQLite file stand in for the buckets, the central database, the
  hosted ledger, Redis and the brain export. No deployed backup has been restored.
- No scheduler runs the coordinated capture or its drills yet, and no deletion path exists: a retention collector must consult
  `retention_allowed` and `preserved` before deleting a backup set.
- Capture records the exports it is given under one capture time; taking the ledger, coordination and brain exports
  under one fence is the caller's job.
- A JetStream capture is a point in time per stream: it reads up to the last sequence listed when capture starts,
  and messages removed from the source during the read are absent from the set as they are from the source.
- A JetStream restore recreates durable consumers from their configs only: their delivered and acknowledged
  positions cannot be set through the API, so a restored consumer redelivers the messages its stream retains.
- A restore waits about a third of a second before a message whose `Nats-Msg-Id` it published just before, because the
  server would drop the second one. A stream that repeats many ids at short distance restores slowly.
- Filling a sequence gap costs one filler message per missing sequence, so a bucket with a short history and many
  updates takes longer to restore than its size suggests.

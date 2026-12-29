# Work ledger for resilience drills

Capture the live work ledger before and after a chaos or restore drill:

```bash
python -m scripts.drills.work_ledger snapshot --out before.json
# Run the separately approved drill and allow recovery to finish.
python -m scripts.drills.work_ledger snapshot --out after.json
python -m scripts.drills.work_ledger compare before.json after.json
```

Use the hub's existing NATS, swarm store and ledger environment. The snapshot opens claims, agents, reclaims and inbox items through the swarm store, so it reads them from NATS once they live there and needs no Redis then. Credentials stay in environment references and never enter the snapshot. `--swarm <slug>` limits the NATS and task capture to one swarm; use the same scope for both captures. The output file must be new.

In the cluster both steps run as suspended jobs of the swarm application, started by hand and never by themselves.
`kubectl -n agentihooks-swarm create job work-ledger-before --from=cronjob/agentihooks-swarm-work-ledger-snapshot` writes
one snapshot to a private folder on worker-001, and
`kubectl -n agentihooks-swarm create job work-ledger-compare --from=cronjob/agentihooks-swarm-work-ledger-compare`
compares the two newest snapshots of that folder, names both in its log and fails on status 1. Both run the dev build
the hub runs. Take no other snapshot between the two you mean to compare, and give every job a name of its own.

The command reads existing per swarm JetStream streams and state, the swarm store's claims and inbox records, and ledger task states. It creates no stream or key, changes no record, publishes no work and acknowledges no delivery. Listing keys in the swarm store leaves two check messages in its records stream, as any listing there does; they hold no key and expire after a minute, so that stream's counters grow between captures. Use the hub's login: one that may not list streams fails the snapshot. An unreadable or missing required source fails capture with an error that names it, and no output file is written. Unscoped legacy bus storage must be migrated before this drill.

On standard error each step says when it starts, and its seconds and processor seconds when it ends, so a run that is cut names the step it was in. Few processor seconds beside many seconds mean that the step waited for answers.

A NATS read timeout retries that named read at most three times and prints each retry immediately. The asynchronous capture has a five minute budget shared by the reads and retries; the job's deadline and guards still apply, including while synchronous store or ledger calls run. Other errors and cancellation fail the capture without a file. State listing, transfer and decoding have separate timing lines: a whole bucket's wait alone does not identify which part was slow.

The versioned JSON records stream message counts and first and last sequences, state revisions, execution starts, unacked inbox identities and claimed tasks. It excludes inbox text, launch prompts and credentials. Dead letter counts include logical letters; payload chunks remain visible in the stream counters but do not count as additional letters.

Comparison prints lists named `present`, `settled`, `reclaimed`, `lost`, `duplicates` and `dead_grew`. It returns status 1 when work is lost, multiple execution identities started for the same agent generation, or a new dead letter appeared. Status 0 means these checks found no failure.

An earlier open item is present when its durable identity remains, settled when explicit terminal state remains, and reclaimed when a later generation or recorded ownership transition takes it. An item missing without supporting evidence is lost. A missing item is never treated as settled solely because its claim expired.

State is read as the last message of each key listed when the bucket's read starts, so a key rewritten meanwhile counts with its newer value. A listed key that holds no message is read again and then looked up in a new listing, up to three times: one the bucket no longer lists was deleted during the read and is left out, and one it still lists every time that still holds no message fails the capture. Execution events and dead letters are bounded by the stream's observed sequence range; deleted sequence holes are allowed and losing a message during the read fails that capture. Other events are not read. The keys of a state bucket are read through one short lived consumer in the server's memory, which sends at most 8 MiB a second and which the server removes by itself, and claims in batches. The servers of a cluster make consumers one after the other for everybody, so one for each part of a bucket would hold up the tick. At most 16 requests are open at once. Inbox messages are listed by prefix for the swarm and for each hive in `hive-presence`; one that ended after the listing is left out. The stores are read separately, so a busy system can change between observations. Repeat a failed capture after recovery becomes quiet. Retention before the first snapshot limits what the command can prove; a green comparison alone does not establish that work already absent before capture survived.

The front door master approves the live chaos window and its lifecycle commands. This command performs no chaos or restore operations. See [Backup and restore](backup-restore.md) for JetStream backup and restore instructions.

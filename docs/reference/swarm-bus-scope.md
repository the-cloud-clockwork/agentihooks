---
title: Swarm scoped bus credentials
parent: Reference
nav_order: 50
---

# Swarm scoped bus credentials

A hive member's NATS credential reaches the event, work queue, dead letter and state resources of the swarms it belongs
to, and in each of them the execution stop consumer of its own hive, and nothing of any other swarm or hive. Every
subject a scoped member publishes or reads sits under `swarm.<swarm>.`, except its account slot request subject
`slots.<swarm>.<hive>`; see [Hub slot requests and the hive binding](#hub-slot-requests-and-the-hive-binding). The
JetStream API subjects that cannot carry that prefix are granted only for stream and consumer names that carry the swarm
id. A member credential of one swarm is refused by the NATS server on another swarm's queue, dead letter, state and
stream subjects, even when those resources exist.

## When a credential is scoped

`agentihooks hive serve` mints each member's NATS credential at `hive join` and at every refresh. The signer record
named by `AGENTIHOOKS_NATS_SIGNER` decides its shape, and the hive endpoint rereads that record on every refresh, so a
changed list applies without restarting `hive serve`:

| Signer record | Credential | `hive.env` |
|---|---|---|
| No `member_swarms` field | None. The endpoint answers 403 `the hub signer record has no member_swarms field, so it scopes no member; it mints no unscoped bus credential`, checked before it rotates the member's Redis password; `hive root-bus` refuses with the same text and writes no bus settings | Unchanged; no `AGENTIHOOKS_BUS_SCOPED` line is written |
| `member_swarms` maps the member id to a list of swarms | Publish and subscribe only under each listed swarm's prefix | `AGENTIHOOKS_BUS_SCOPED=1` |
| `member_swarms` maps the member id to an empty list | Publish denied on `>`; subscribe only on the member's own `_INBOX.<user>.>` | `AGENTIHOOKS_BUS_SCOPED=1` |
| `member_swarms` present, member id absent | None. The endpoint answers 403 `the hub record lists no member swarms for hive member <id>; it mints no unscoped bus credential`, checked before it rotates the member's Redis password | Unchanged |

The signer record field is one JSON object:

```json
{
  "member_swarms": {
    "hive-a": ["rig-grade-swarm"],
    "hive-b": ["rig-grade-swarm", "demo"]
  }
}
```

A `file:` signer reads the same object from a `member_swarms` file in its folder. `hive serve` refuses a record whose
`member_swarms` is not an object of lists with `member_swarms must map member ids to lists of swarm names`, and one
that names a swarm that is not a valid subject token with `member_swarms contains an invalid swarm name (<reason>)`. A member
picks up a changed list at its next `agentihooks hive refresh` or `hive join`, which mints a new credential.

The field is written by two commands, both with `AGENTIHOOKS_NATS_SIGNER` naming an OpenBao record under
`agentihooks/hub/`:

- `agentihooks hive scope [--swarm <swarm> ...]` creates the field and lists every existing member with the given
  swarms, or with every swarm in the store when none is given. Members already listed keep their swarms.
- `agentihooks hive invite` lists each new member the same way, and marks its invite `AGENTIHOOKS_BUS_SCOPED=1`. It
  never creates the field: on a record without it, `hive invite` and `hive create` refuse before minting a member with
  `the hub signer record <path> has no member_swarms field, so the hub scopes no member and mints no bus credential;
  run agentihooks hive scope on the hub first`. A `file:` signer is never written.

### Accounts of their own for members and services

The users file of `agentihooks hive nats-trust` may list NATS accounts beside the swarm account. Without the key
`accounts` everything is signed into the swarm account.

```yaml
accounts:
- name: MEMBERS
  api: JS.swarm.API      # what the account's logins call the JetStream API
  members: true          # the hub signs moved members in here; at most one account has it
  services: [swarm.>]    # what its logins may send into the swarm account
  streams: [agentihooks.bell.*]   # what its logins may hear from it
moved: [swarm-github-webhook]     # users whose earlier login in the swarm account ends
users:
- user: swarm-github-webhook
  openbao: k8s/agentihooks-swarm-nats-github-webhook
  account: WEBHOOK
```

Two subjects of one account may not overlap; `nats-trust` refuses such a list and names both. A login of a listed account
carries the tag `api:<api>`. It reaches a `$KV.` subject under its own name and with `<api>.` before it, because NATS
clients write either way. A user's permissions are signed as they are written, so they name the API as `api` does.
`nats-trust` writes the list into the hub signer record as `accounts`, so the hub signs the same accounts, and puts every
account into the trust file. It refuses a users file that lacks an account the record holds. It does not connect to NATS:

```bash
agentihooks hive push-accounts
# SWARM: confirmed by nats-0, nats-1, nats-2
# MEMBERS: confirmed by nats-0, nats-1, nats-2
```

hands every account of the record to the running servers, the swarm account first. Run it on the hub after a change of
the list and before a login of a new account is used, and again when a server shows an old account.

A member stays in the swarm account until the hub moves it:

- `agentihooks hive move <member>` lists it under `moved_members` in the signer record. Its next `agentihooks hive
  refresh` or `hive join` gets a login of the members account with the same rights, without any to create a consumer or
  a stream.
- `agentihooks hive move <member> --back` takes it off again, and the next refresh signs it into the swarm account.
- `agentihooks hive end-logins <member> --until <unixtime>` ends the login it had in the swarm account and leaves the
  one in the members account alone.

State admins stay in the swarm account. `agentihooks hive revoke` ends a member's logins
in both. No push may take a subject away that an account shares with another one now: such a push is refused and names
the subject.

`hive join` with an invite marked `AGENTIHOOKS_BUS_SCOPED=1` refuses an unscoped credential with `the hive offered an
unscoped bus credential; ask its hub to list this member's swarms` and writes no `hive.env`. The refresh behind it
has already rotated the member's Redis password, so the Redis URL in the invite or `hive.env` stops authenticating; run
`agentihooks hive scope` on the hub, then `hive join` again with the same invite. That refusal
guards a scoped member against a downgrade; the hub's 403 is the enforcement, since anyone holding the invite file can
edit its marker.

## Settings

| Variable | Set by | Effect |
|---|---|---|
| `AGENTIHOOKS_BUS=nats` | operator or `hive.env` | Selects the NATS backend |
| `AGENTIHOOKS_BUS_URL` | invite (`hive invite --bus-url`) | NATS address the member reaches |
| `AGENTIHOOKS_BUS_CREDENTIALS` | `hive join` | The minted credential, or an `openbao:` reference to it |
| `AGENTIHOOKS_BUS_SCOPED=1` | `hive invite` and `hive join`, when the grant is scoped | Routes every queue, dead letter and event call to the swarm's own streams; state is reached through `for_swarm(<swarm>)`, and the root bus opens no state bucket |
| `AGENTIHOOKS_BUS_BIND=1` | hive members | Binds existing streams and consumers instead of creating them; members hold no stream create grant |
| `AGENTIHOOKS_BUS_REPLICAS` | the hub, on a NATS cluster | Creates every stream and bucket at this replica count (default 1) and raises existing streams below it in place at start, never lowering one |
| `AGENTIHOOKS_BUS_COPIED_STORES` | the hub and every process that creates a state store, on a cluster of three servers or more | Creates the named state stores, such as `inbox,names`, with three replicas (default none); one that exists keeps its count, and queues, events and records ignore the list. A restore from a backup follows it while three servers are up |

The hub reads the same variables. Set `AGENTIHOOKS_BUS_SCOPED=1` on the hub, without `AGENTIHOOKS_BUS_BIND`, once
any member is scoped: it then creates each swarm's streams and reads the legacy ones beside them. Without it the hub
keeps the legacy streams only.

## Subjects and streams per swarm

Stream names carry the swarm id as the hex of its UTF-8 bytes, so `rig` becomes `726967`:

| Resource | Stream | Subjects | Consumer |
|---|---|---|---|
| Events | `AGENTIHOOKS-<hex>-EVENTS` | `swarm.<swarm>.events.>` | durable per reactor |
| Dead letters | `AGENTIHOOKS-<hex>-DEAD` | `swarm.<swarm>.dead.>` | durable per reader |
| Execution stops | `AGENTIHOOKS-<hex>-STOP` | `swarm.<swarm>.stop.>` | one durable per hive, created by the hub; see [Execution stops](#execution-stops) |
| Work queue, one per lane `eng`, `ci`, `review`, `plan` | `AGENTIHOOKS-<hex>-h-<queue-digest>` | `swarm.<swarm>.queue.<lane>.>`; offers publish to `swarm.<swarm>.queue.<lane>.work` | durable named `<lane>` |
| State bucket | `AGENTIHOOKS-<hex>-h-<state-digest>` | `swarm.<swarm>.state.<bucket>.<key>`, 64 revisions kept per key | none; reads use direct message get |

New stream and consumer names use letters, digits and hyphens. Queue and state resource components use
`h-` followed by the full SHA-256 digest of `QUEUE_<lane>` or `STATE_<bucket>`. For example,
the state stream for `other` and `spoke-work` is
`AGENTIHOOKS-6f74686572-h-bfdb74b91986464723022e957a6d5e52d6a5eb0070241ac54c0c979b13c398a6`.
Dotted subject separators remain NATS routing syntax. Valid long consumer names keep their identity;
other consumer names use the same reserved digest prefix.

Existing streams with underscore separators and their consumer cursors remain readable. A hub reuses
those stored identities, and scoped grants include both name formats for each owned resource. New global
streams use `AGENTIHOOKS-EVENTS` and `AGENTIHOOKS-DEAD`; existing `AGENTIHOOKS_EVENTS` and
`AGENTIHOOKS_DEAD` streams remain selected while present. Workspace lookups likewise reuse old labels
before creating a normalized label.

CI lab heads have their own global stream, `AGENTIHOOKS-CI-LAB-HEADS`, holding `ci.lab.head.>`. Every
provisioning bus open creates it after the events stream, so the events provisioning that resets the
legacy stream's subjects never touches it, and a restart keeps its subjects and stored heads. The bus
exposes it as `lab_heads`; the GitHub webhook receiver publishes lab heads there by stream name and
never through the legacy events stream. [Lab head intake](ci-lab.md#lab-head-intake) covers what
the receiver records there and the lab notice secret it needs.

Each swarm has a state stream for `spoke-work`, `spoke-pending`, `hive-presence`, `hive-executions`,
`execution-starts` and `inbox`.

Callers keep their logical names. A scoped bus maps `swarm.<swarm>.ready.<lane>` to the lane queue, `dead.<swarm>`
to `swarm.<swarm>.dead.event`, and an event subject such as `swarm.*.execution.>` or
`swarm.<swarm>.execution.started` to `swarm.<swarm>.events.execution.>` or
`swarm.<swarm>.events.execution.started`. The stops log maps a stop subject `swarm.<swarm>.execution.stop.<hive>` to
`swarm.<swarm>.stop.execution.stop.<hive>`. A subject naming another swarm is refused before it reaches the server:
`subject 'swarm.other.execution.started' does not belong to swarm 'rig'`. An event whose `swarm` field differs from the
bus swarm is refused on offer and publish: `event swarm 'other' does not match bus swarm 'rig'`.

## What a scoped member is granted

For each listed swarm the credential allows publishing to:

- `swarm.<swarm>.>`, except the stop and exit subjects every member is denied
- its own request subjects to the hub: `slots.<swarm>.<hive>`, `exits.<swarm>.<hive>` and `grants.<swarm>.<hive>`
- for each of the swarm's streams above: `$JS.API.STREAM.INFO.<stream>`, `$JS.API.STREAM.MSG.GET.<stream>`,
  `$JS.API.CONSUMER.INFO.<stream>.*`, `$JS.API.CONSUMER.MSG.NEXT.<stream>.*` and `$JS.ACK.<stream>.>`, except the
  stop stream
- on the stop stream, its stream info and its own hive's stop consumer only
- for each of those streams under its old name, `AGENTIHOOKS_<hex>_<resource>`, only the stream info, which a member
  asks before it binds the new one. Move retained work out of an old stream first, as
  [Migrating retained work](#migrating-retained-work) describes

and subscribing to `swarm.<swarm>.>`, except `swarm.*.stop.>`, and its own `_INBOX.<user>.>`.
[Execution stops](#execution-stops) lists the stop grants and every deny.

Once per credential, whatever its swarms, a member may also read the whole `swarm-records` bucket, which holds
the swarm's keys as records, and write there exactly the keys a member may write. A key such as
`agentihooks:hive:m1:quota` is the record `$KV.swarm-records.k.agentihooks.hive.m1.quota`, with the parts of a large
value under `$KV.swarm-records.p.agentihooks.hive.m1.quota.<generation>.<part>`. `scripts.hive.auth.writable_keys` lists the key
patterns. A state admin writes every record, `_gate` included, which says whether the keys live on Redis or
on NATS. A member also publishes to and hears `agentihooks.bell.*`.
Never write `_gate` by hand: once it says `records` the hub and the hive join endpoint remove old parts from these
buckets, whatever `AGENTIHOOKS_SWARM_STORE` says, so only the move command of release 2.17.1581, the last one that carries it, may change it, and the script
of the [Kubernetes guide](../getting-started/kubernetes-quick-start.md#bring-old-keys-into-a-store-that-is-already-in-use),
which runs on that command's code.
The login keys, `agentihooks-hive:*`, go to a bucket of their own, `swarm-login-records`, which no hive but a state admin
may read or write, because a login that may read a bucket reads all of it. The hive join endpoint reads and writes it whole.
Every hive login may also publish on `$JS.API.DIRECT.GET.KV_swarm-records`, and a state admin and the hive join endpoint
on that of the login keys too, so the record client reads keys in direct requests and lists records without a
consumer. A plain read names at most eight records beside the gate in one request, and a read of everything below a
name lists the names at the leader and reads them by name the same way: a server answers one request inside one hold
of the stream and loads the block of each record it names there, so 64 records at 60 ms a block held every other
reader and writer 3.9 seconds in one request and one second in requests of eight. Twelve such requests of a connection
are under way at once, each answer ending at 1 MiB. Only a read that must be of one
moment names up to 500 keys in one request, and a hook, which asks the leader once, still reads what lies below a
name in one answer. It shows a hive no record it could not read without it. A login signed before hives had this right lacks it
until `agentihooks hive refresh` runs on that hive and its hive service restarts; it reads keys one by one and lists
records through a consumer. With several filters such a consumer makes the server search the rest of the stream in one
hold of its lock, once the bucket holds over a million names, and every other read of it waits meanwhile.

The hub and the controllers, which sign in as `swarm-controller`, and the ledger and its API, which sign in as
`swarm-ledger`, read both buckets and write every record of `swarm-records` but `_gate`. Of the login keys each writes
the ones its Redis user may write: `CONTROLLER_LOGINS` in `scripts/hive/nats_grant.py` and `LEDGER_LOGINS` in
`scripts/ci_hive_nats_grants.py`.

Every login that reads one of the two buckets may publish on `$JS.FC.KV_<bucket>.>`. A consumer with flow control sends
about 2 MiB ahead and then waits until its reader confirms there, so a login without this right stops in a larger read.

Account slot accounting spans every swarm on a hive, so its two buckets, `account-slots` and
`hive-slot-accounts`, belong to the hub and no member credential reaches them. A member takes, renews and
returns an account slot by a request to the hub on its own hive's slot subject; see
[Hub slot requests and the hive binding](#hub-slot-requests-and-the-hive-binding). A scoped member that opens
any bucket through the root bus without selecting a swarm gets `PermissionError: select a swarm before opening
scoped state`.

Nothing grants stream or consumer creation, the legacy `AGENTIHOOKS_EVENTS` and `AGENTIHOOKS_DEAD` streams, or any
other swarm's stream names.

### A member in an account of its own

A member's login may sit in a NATS account of its own, which reaches the swarm's streams through what the account of
the streams exports. Its credential then carries the tag `api:<prefix>` in the user claims, for example
`api:JS.swarm.API`, and the client asks the JetStream API under that prefix. Such a client makes no consumer and no
stream and never purges. It lists records by the names the stream's leader gives and reads them by direct get, 500 at a
time, reads many state keys one by one, takes offers and stop orders from the consumers the hub made, and refuses a
state value that would need pages before it writes any. A credential without the tag changes nothing.

## Execution stops

The hub stops an agent by publishing an `execution.stop` event addressed to the hive that runs it;
[Stopping an agent whose work ended](../pillars/hives.md#stopping-an-agent-whose-work-ended) covers when the tick
sends one and how the hive honors it. Stops travel on a stop stream of their own in each swarm, never on the swarm's
events stream. A scoped member credential reaches only its own hive's stop consumer there and may publish no stop, so
no hive can read, acknowledge, suppress or forge another hive's stops.

Before [pull request #11233](https://github.com/the-cloud-clockwork/agentihooks/pull/11233) stops travelled on the
events stream. A member may fetch and acknowledge any consumer of that stream, because
`$JS.API.CONSUMER.MSG.NEXT.<stream>.*` covers the reactor durables of every hive, and a hive's stop consumer name is
fixed by its swarm and hive id. Any member of the swarm could therefore pull another hive's stops and acknowledge
them before that hive saw them.

### Names

| What | Name | From |
|---|---|---|
| Stream | `AGENTIHOOKS-<hex>-STOP`, holding `swarm.<swarm>.stop.>` | `scripts.hive.stop_names.stream(swarm)` |
| Subject of one hive's stops, as callers write it | `swarm.<swarm>.execution.stop.<hive>` | `scripts.hive.execution_stop.stop_subject(swarm, hive)` |
| The same subject on the wire | `swarm.<swarm>.stop.execution.stop.<hive>` | the scoped stops log |
| Durable consumer of one hive | `execution-stop-` followed by the SHA-256 hex digest of the JSON array `["<swarm>", "<hive>"]` | `scripts.hive.stop_names.durable(swarm, hive)`; `stop_names.consumer(swarm, hive)` gives the name the server holds, the durable unchanged because it already fits the consumer name pattern |

For swarm `rig` and hive `m1` the stream is `AGENTIHOOKS-726967-STOP` and the consumer is
`execution-stop-2a86bfeeb11f91465322e7471f40fc6d918465df25b25614b74cddcda7b45e1f`. To compute them for another
swarm and hive from an agentihooks install:

```bash
python -c 'from scripts.hive import stop_names; print(stop_names.stream("rig"), stop_names.consumer("rig", "h2"))'
```

### Who creates, publishes and reads

- **The hub** sends a stop with `scripts.hive.execution_stop.stop(bus, swarm, agent, reason)`. On the swarm's stops
  log it creates the hive's durable, filtered on that hive's stop subject, then publishes the stop. Its answer is
  `sent`, `pending` (the same stop went out within the bus dedupe window), `ended` or `unknown`. The hub's root bus
  creates each swarm's stop stream at `AGENTIHOOKS_BUS_REPLICAS` when it first opens that swarm, beside its events
  and dead letter streams. It does so only with `AGENTIHOOKS_BUS_SCOPED=1` and without `AGENTIHOOKS_BUS_BIND`; a
  member binds and creates none.
- **The hive** reads with `scripts.hive.execution_stop.Stopper`, one per swarm. Each pass binds the same durable and
  fetches up to 10 stops. Until the hub has sent the hive's first stop the durable does not exist, and the reader
  answers nothing until its next pass. Any other failure prints
  `hive execution stops for swarm <swarm> failed (<exception type>: <message>)` on the hive's stderr. A settled stop
  is acknowledged; a failed reap is redelivered after 30 seconds, up to 100,000 deliveries, after which the stop is
  dead lettered like an event.

`Bus.stops` is the event log for stops, beside `events` and `dead`:

| Bus | `stops` |
|---|---|
| NATS, swarm view (`for_swarm(<swarm>)`) with `AGENTIHOOKS_BUS_SCOPED=1` | The swarm's stop stream |
| NATS root bus with `AGENTIHOOKS_BUS_SCOPED=1` | Publishes to the stop stream of the event's swarm. A consumer reads every swarm's stop stream, and on the hub, where provisioning is on, the legacy events stream as well |
| NATS without `AGENTIHOOKS_BUS_SCOPED` | The legacy events stream, so an unscoped bus keeps stops where they were |
| Memory | A stops log of its own, routed per swarm when scoped, as events and dead letters are |

### What a member may do on the stop stream

For each swarm in its `member_swarms` entry, a member credential may publish only these stop stream subjects, where
`<consumer>` is the stop consumer of the hive the credential was minted for:

| Subject | Lets the member |
|---|---|
| `$JS.API.STREAM.INFO.AGENTIHOOKS-<hex>-STOP` | Read the stop stream's info when it binds |
| `$JS.API.CONSUMER.INFO.AGENTIHOOKS-<hex>-STOP.<consumer>` | Bind its own stop consumer |
| `$JS.API.CONSUMER.MSG.NEXT.AGENTIHOOKS-<hex>-STOP.<consumer>` | Fetch its stops |
| `$JS.ACK.AGENTIHOOKS-<hex>-STOP.<consumer>.>` | Acknowledge or redeliver each of them |

`scripts.hive.nats_grant.stop_publish(swarm, member)` renders these four. No grant names another hive's consumer, and
the wildcard consumer grants of the swarm's other streams do not cover the stop stream.

Every member credential denies publishing to these subjects, so stops and execution exits are published by the hub
alone:

- `swarm.*.execution.stop`, `swarm.*.execution.stop.>`, `swarm.*.events.execution.stop` and
  `swarm.*.events.execution.stop.>`
- `swarm.*.stop.>`
- `swarm.*.execution.exited` and `swarm.*.events.execution.exited`

A scoped credential also denies subscribing to `swarm.*.stop.>`, so a member cannot watch the stops of the swarm as
they are published. A pull fetch on its own consumer delivers on its `_INBOX.<user>.>` reply subject, which the deny
does not touch.

`member_claims` called without member swarms still renders the legacy unscoped grant, whose
`$JS.API.CONSUMER.MSG.NEXT.>` and `$JS.ACK.>` reach every stop consumer. No mint path issues it: the hive endpoint
and `hive root-bus` refuse a signer record with no `member_swarms` field and a member the record does not list, and
`hive invite` and `hive create` refuse a record with no `member_swarms` field, as
[When a credential is scoped](#when-a-credential-is-scoped) describes. [The grant check](#the-grant-check) renders it
only to compare it with the retired shared `swarm-hive` user.

### Checking the stop grants

From a member, with the credential `hive join` saved, a fetch on another hive's stop consumer is refused by the
server:

```bash
OTHER=$(python -c 'from scripts.hive import stop_names; print(stop_names.consumer("rig", "h2"))')
nats --server "$AGENTIHOOKS_BUS_URL" --creds "$AGENTIHOOKS_BUS_CREDENTIALS" \
  pub "\$JS.API.CONSUMER.MSG.NEXT.AGENTIHOOKS-726967-STOP.$OTHER" '1'
```

The server answers with a permissions violation for publish to that subject. It refuses
`$JS.API.CONSUMER.INFO.AGENTIHOOKS-<hex>-STOP.<other consumer>` and `$JS.ACK.AGENTIHOOKS-<hex>-STOP.<other consumer>.>`
the same way, any publish to `swarm.<swarm>.stop.execution.stop.<hive>`, and a subscription on a stop subject. The
NATS Python client lowercases the server's error line, as the stop grant regression tests expect for these refusals,
so a hive log prints the subject as `$js.api...` and `agentihooks-<hex>-stop`.

The feature map entry `hive-own-stop-consumer` lists the regression tests, which run these refusals and a member's
own fetch and acknowledgement against a live NATS server. The Semgrep incident rule `stop-on-events-log` fails code
under `scripts/` that passes a `stop_subject(...)` subject, or a durable built by any call named `durable(...)` or by
`stop_names.durable(...)`, to an events log `consumer` call, or a `stop_subject(...)` subject to an events log
`publish` call.

### Upgrading to the stop stream

- A credential keeps the grant it was minted with. A hive whose credential predates the stop stream grants logs
  `hive execution stops for swarm <swarm> failed (...)` with a permissions violation on the stop stream until it gets
  a new one. On a member hive run `agentihooks hive refresh`, then restart its hive service:
  `systemctl --user restart agentihooks-hive` on a workstation or VM, a pod roll on Kubernetes. The refresh rewrites
  the saved credential and `hive.env`, while a running hive service keeps the bus it opened when its lanes started.
  The workstation root hive re-mints its stored
  credential when `hive run` starts and finds its grant differs from a fresh mint; see
  [Troubleshooting ended agents](../pillars/hives.md#troubleshooting-ended-agents).
- Stops still unacknowledged on the events stream when the hub moves to the stop stream are not carried over, and
  the stop stream starts empty. The tick's reap step sends a new stop for an agent that is still seated on a later
  pass.

## Hub slot requests and the hive binding

The hub owns account slot admission for every hive, so one account's session cap holds across all swarms. A member
never writes the slot buckets; it sends a NATS request to the hub and reads the answer. Each request is bound to one
hive twice: by the subject the member's credential may publish, and by the `hive` field in the body, which the hub
compares with that subject.

### Subjects and grants

| Who | Subject | Granted by |
|---|---|---|
| Scoped member minted for hive `<hive>` | `slots.<swarm>.<hive>` for each swarm in its `member_swarms` entry | `member_claims` in `scripts/hive/nats_grant.py`, called by `mint` with the member id |
| Hub | Serves `slots.*.*` in queue group `hub-slots` | `scripts.hub.slots.serve`, started by the hub runner; the controller grant subscribes to `slots.*.*` |

The hive is the member id the credential was minted for. A member credential carries no slot subject of any other
hive, so the NATS server drops a request from hive `m1` on `slots.rig.m2` before the hub sees it.

The member side builds the subject with `scripts.events.subjects.slot_request(swarm, hive)`. The swarm is the first
entry of `AGENTIHOOKS_BUS_SWARMS`, or `hive` when that variable is empty; the hive is `AGENTIHOOKS_SLOT_HIVE`, which
the launch path sets for each agent it starts. A scoped bus view accepts a request on `slots.<swarm>.` for its own
swarm as it does on `swarm.<swarm>.`, and refuses any other swarm with
`ValueError: a scoped bus cannot request outside swarm '<swarm>'`.

### Request and answer

The body is JSON with an `op` and the `hive` it acts for. The hub accepts these operations:

| `op` | Further fields | Effect |
|---|---|---|
| `take` | `execution`, `harness`, `report`, optional `preferred` and `master` | Reserves an account slot for the execution; the answer's result is the account, or `null` when none has room |
| `heartbeat` | `report`, `executions` | Renews the hive's live holds, drops those whose execution exited or died, and records the hive's cap per account; the answer's result is the hub's `AGENTIHOOKS_HIVE_SESSION_CEILING`, which the hive takes over |
| `release` | `execution`, `harness`, `account` | Returns the execution's slot |
| `owned_machines` | none | Answers the name of every machine with a member record or a hive record, which a member's login may not read itself. The login clock compares them with the hives that beat |
| `install_wait` | `request` with the agent's `name`, its `task` and the `wait` it declared | Registers the wait of a hive agent on the next workstation install, which a member's login may not write itself. The hub refuses it unless the agent is placed on the sending hive, works that task and still holds that wait |
| `admit`, `reopen`, `failed` | See [Hives](../pillars/hives.md) | Launch admission on the same subject |

A member from hive `one` in swarm `rig` taking a slot sends, on `slots.rig.one`:

```json
{"op": "take", "hive": "one", "execution": "e1", "harness": "claude", "preferred": "", "report": {"slots": [], "sessions": {}}}
```

The hub answers `{"ok": true, "result": "<account>"}` on success and `{"ok": false, "error": "<text>"}` on any
refusal. `scripts.hive.account_slots.Remote` raises `Unavailable` with that error text.

From Python, with a bus opened from the member's own credential and `report` the hive's sessions report:

```python
from scripts.hive import account_slots

slots = account_slots.Remote(account_slots.asker(bus.for_swarm("rig"), "rig", "one"), "one", lambda: report)
account = slots.take("e1", "claude")
slots.release("e1", "claude", account)
```

`asker(bus, swarm, hive)` fixes the subject once; `Remote(ask, hive)` writes `hive` into every body. The launch path
passes the same hive to both, so its requests always match.

### What the hub checks

The hub reads the subject and body in this order:

1. The subject has exactly three tokens and starts with `slots`, else `not a slot request subject: '<subject>'`.
2. The `op` is a known operation, else `unknown slot operation '<op>'`.
3. The body's `hive` equals the subject's third token. A missing field answers `slot request is missing 'hive'`.
4. The operation runs against the hub's slot buckets.

A body that names another hive than its subject is refused before any bucket is read or written, for every
operation: the error is

```text
slot request names hive 'two' but the sending credential is bound to hive 'one'
```

and the hub prints one line to its standard error, which is the hub container log:

```text
hub: refused a release in swarm rig: slot request names hive 'two' but the sending credential is bound to hive 'one'
```

A member can therefore neither take a slot in another hive's name nor release or renew another hive's hold. Holds
already in the buckets are unchanged by a refused request.

### How the hub serves requests

nats-py runs the callbacks of one subscription one after another, so a handler run in the callback would hold every
later request on `slots.*.*` behind a slow one. The NATS bus therefore hands each request to its own pool of
`SERVE_WORKERS` threads, 8, and returns at once. A slow admission holds one thread while the other seven keep
answering takes, heartbeats and releases. Once all eight are busy, further requests wait in the pool's queue in the
order they arrived. The pool belongs to the bus, and the hub runner serves `slots.*.*`, its `exits.*.*` subscription
(queue group `hub-exits`) and its `grants.*.*` subscription (queue group `hub-master-grants`) from one bus, so slot,
exit and grant requests share the same eight threads.

The hub records when each request arrived. When a thread picks the request up, `NatsBus.serve` measures how long it
waited in the queue and compares that with the `wait_ms` its caller passed:

| Subscription | `wait_ms` | A request that waited `wait_ms` or longer |
|---|---|---|
| `slots.*.*`, queue group `hub-slots` | `account_slots.REQUEST_TIMEOUT_MS`, 10 000 ms: how long a hive waits for a slot answer | Dropped: its handler never runs, so it claims no account slot and no task, and nothing is sent back |
| `exits.*.*`, queue group `hub-exits` | None | Never dropped; it runs whenever a thread frees |
| `grants.*.*`, queue group `hub-master-grants` | `master_grants.REQUEST_TIMEOUT_MS`, 30 000 ms | Dropped, so no token is minted for a launch that stopped waiting |

A hub told to stop takes no new request first: it drops its subscriptions, so the other hub answers every later ask at
once. It then ends its loops and waits at most 10 seconds for the answers to the requests it already took, before it
closes the bus. One it could not answer in time is counted in `hub: <n> asks it took are not answered`.

While a hub answers a claim itself, its loops wait at their lease check and its copy of the ledgers waits before each
swarm, at most 8 seconds in one go (`GIVE_WAY_S` in `scripts.hub.claims_first`), and then run at least as long as they
gave way. All its threads share one interpreter, and the one fresh hub of a roll would otherwise start every loop beside
the claim. A hub that hands its claims to another
hub holds no loop back.

The hive has stopped waiting by the time the hub drops a request. Its own call has already raised
`TimeoutError: request to 'slots.<swarm>.<hive>' timed out after 10000 ms`. For `admit` the lane asks
again at once, every quarter second for at most 5 seconds more (`REPEAT_S` in `scripts.hive.lanes`), so an admission
the hub finished late launches without the wait for the other lanes. Still unanswered, the spoke keeps the offer as
its pending admission and asks again on its next poll. Each ask runs as a new request, so the dropped one leaves no
claim behind for it to find. The hub prints one line for each drop to its standard error, which is the hub
container log:

```text
bus: dropped a request on 'slots.rig.one' after it waited 10412 ms in the serve queue, past its requester's 10000 ms wait
```

The check runs once, when a thread picks the request up. A request picked up before its wait ran out runs to the
end, even when it finishes after the hive gave up on it.

A request that is not dropped runs with its queue wait in `scripts.events.bus.SERVE_WAITED_MS`, a context variable
the bus sets for the length of the handler call and that reads 0 everywhere else. Lane admission uses it to time its
answer budget from when the hub received the request. The budget, `ANSWER_MS` in `scripts.hub.admission`, is 8 000 ms,
2 000 ms short of the hive's wait. An `admit` that finishes past it keeps its claim, so a hive still waiting gets the
admission and a hive that gave up gets the same admission when it asks again for that offer. The hub logs:

```text
hub: events admission swarm=rig task=t1 hive=one late: finished after 9120 ms, past the 8000 ms answer budget, claim kept release=3 held=1 stopped=0 row=4 rows=5 parts=2 withdrawal=1 placement=40 cap=2 turn=0 full=1 claim=10 seat=8 execution=9 ledger=4 heads=0 copied=0 notes=2 placed=0 continuation=1 seeds=6 primed=9 transfer=2 cpu=41 runqueue=3
```

An `admit` that claims inside the budget prints `in time: finished after <n> ms` and its step timings instead.

`finished after` counts from receipt, queue wait included. The step timings after `claim kept` count from when the
handler started, so their sum falls short of `finished after` by at least the time the request spent in the queue. In this
example the request queued for 9 000 ms of its 9 120 ms. A late line with small steps therefore points at a full serve
pool, not at a slow admission step. `cpu` and `runqueue` are no steps: they split the same time by what the serving
thread did. `row`, `rows` and `parts` time the admission's narrow ledger reads, which replaced
the single `snapshot` mark of releases before pull request
[#13245](https://github.com/the-cloud-clockwork/agentihooks/pull/13245), and `heads` to `transfer`
time the work after the ledger write. `ledger_write` splits that write by its requests, steps and retries. The hives
pillar lists every mark under
[Admission timing marks](../pillars/hives.md#admission-timing-marks).

`NatsBus.close` returns without waiting for the handlers still running and cancels every queued request: those never
start and are never answered, and their hives time out.

The memory bus, `AGENTIHOOKS_BUS=memory`, runs each handler on the requesting thread with no queue. It accepts
`wait_ms` and ignores it, never drops a request, and leaves `SERVE_WAITED_MS` at 0.

### Limits

- The binding rests on the NATS publish grant. Any credential allowed `slots.*.*`, such as the hub or controller
  credential, can still ask as any hive. The shared `swarm-hive` password user, which once held that grant, is
  retired; see [No shared hive user](#no-shared-hive-user).
- A hive name must be one NATS subject token: no `.`, `*`, `>` or whitespace. `asker` raises
  `Unavailable: hive '<name>' cannot ask for account slots (invalid event subject token '<name>')` for any other
  name, and `member_claims` refuses to render a scoped grant without a member id.
- The hub drops a slot request against a fixed wait, `account_slots.REQUEST_TIMEOUT_MS`, not the requester's own
  timeout. The launch path asks with that default and, in a pane, asks again after a timeout until the launch
  deadline. A caller that builds `asker(bus, swarm, hive, timeout_ms)` with a
  shorter timeout gives up sooner, and the hub still runs its request when a thread picks it up within 10 000 ms.
- The pool size, `SERVE_WORKERS`, and both waits are constants in code; no setting changes them.
- Older members asked on `swarm.<swarm>.slots`. The hub no longer serves it and member grants no longer carry it,
  so a member running code from before the change gets no responders until it updates and runs
  `agentihooks hive refresh`.

## Existing swarms through the subject change

Unscoped credentials and scoped credentials work against the same server at once.

- **Events.** The legacy `AGENTIHOOKS_EVENTS` stream now holds `swarm.*.execution.>` and `legacy.swarm.>`; the hub
  updates an existing stream to that subject list at start. An unscoped publisher whose credential allows
  `legacy.swarm.<...>` publishes there; one that does not keeps its original subject. Hub consumers filter on both,
  and an existing durable that filters on the original subject alone is still accepted. In scoped mode the hub fans
  in the legacy stream and every swarm's own events stream, found from the `AGENTIHOOKS-<hex>-EVENTS` streams on the
  server, so existing reactor filters see both.
- **State.** Before a hub handles an event for a swarm, it creates that swarm's state streams. A scoped state stream
  is not created over a legacy `KV_<bucket>` that still holds entries: it fails with `legacy state requires explicit
  key ownership` until that bucket is migrated.
- **Inbox state.** Entries in the legacy `inbox` bucket name their owner, so there a swarm is refused only when it has a
  live message in the bucket. A swarm with none, such as a new one, gets its own empty inbox state with no command.
  Every swarm is still refused while the bucket holds an entry whose owner cannot be told or cannot be read. A
  delivery record belongs to the swarm of its message; one whose message is gone refuses nobody, because only
  `--purge-envelopes` removes messages, of a swarm that has its own state by then. The legacy bucket is only read.
- **Work queues and dead letters.** Retained legacy work is moved by the migration calls below. A member binding a
  scoped queue or state stream whose import is still marked pending fails with `scoped queue migration is
  incomplete` or `scoped state migration is incomplete`.

## Migrating retained work

The hub's root bus, opened with `scoped=True` and provisioning on, moves one swarm's retained data at a time. Quiesce
that swarm's legacy writers and consumers first.

```python
import os

from scripts.events import nats
from scripts.events.config import BusConfig, QueuePolicy, credentials_from

hub_creds = credentials_from(os.environ)

bus = nats.open_bus(BusConfig(backend="nats", url="nats://hub:4222", scoped=True, credentials=hub_creds))
bus.migrate_state("rig", "spoke-work", ["claim-1", "claim-2"])
bus.migrate_queue("rig", "swarm.rig.ready.eng", QueuePolicy())
bus.migrate_dead("rig")
bus.close()
```

| Call | Moves | Refuses |
|---|---|---|
| `migrate_state(swarm, bucket, keys)` | Every retained revision of the named keys from `KV_<bucket>`; revision numbers continue past the legacy high water mark | a changed key list or revision set (`state migration ownership or source revisions changed`), a target that already has live writes, a key written during the copy (`legacy state changed during migration`) |
| `migrate_queue(swarm, name, policy)` | Every undelivered message of the legacy lane queue, keeping each one's delivery attempt count | work for another swarm or new work past the start point (`legacy queue changed or contains work for another swarm`), work still held by a consumer (`legacy queue still has undelivered work`) |
| `migrate_dead(swarm)` | Every letter of that swarm from `AGENTIHOOKS_DEAD` into its own dead stream | a retained copy that differs from its source |

Each call is safe to repeat: a copy already present is skipped, and the pending mark clears only when the copy
completes. All three calls refuse a bus without provisioning (`migration requires privileged provisioning`) or without
scoping (`scoped migration is not enabled`).

### State migration command

`python -m scripts.events.migrate_state` runs `migrate_state` for one swarm and bucket from the hub's environment,
the same way `python -m scripts.events.migrate_ready` moves ready offers. Ownership is always explicit: name each
owned key with `--key`, or claim none with `--no-keys`, which creates the scoped stream empty and clears the hub's
`legacy state requires explicit key ownership` skip for that swarm. A swarm that owns nothing in the legacy `inbox`
bucket needs no such claim.

```bash
python -m scripts.events.migrate_state --swarm rig --bucket spoke-work --key claim-1 --key claim-2
python -m scripts.events.migrate_state --swarm rig --bucket spoke-work --key claim-1 --key claim-2 --apply --quiescent
```

The default dry run is read only; without a claim it only inventories the bucket's keys. Each run prints one JSON
report: `keys` claimed, `unowned` legacy keys left in the bucket, `retained` revisions of the claimed keys,
`imported` when the scoped stream already holds a completed import, `would_move` (claimed revisions not yet in the
scoped stream), `moved` and `failures`. A rerun after a completed move reports `imported` true and moves
nothing. `--apply` requires `--quiescent`, an ownership claim and a provisioning credential; a failed move exits 1
and leaves the import pending, and the same command resumes it.

`--purge-envelopes` clears one swarm's share of a shared legacy bucket such as `inbox`. The report adds
`envelope_keys`, the live keys whose current value decodes as an event envelope of `--swarm`, and `purged`. With
`--apply` and a clean move it purges every revision of those keys from `KV_<bucket>`; keys of other swarms and
values that are not envelopes stay. A failed move or a refused purge purges nothing further and is reported under
`failures`. It requires `--no-keys`, because it drops those keys instead of importing them:

```bash
python -m scripts.events.migrate_state --swarm rig --bucket inbox --no-keys --purge-envelopes
python -m scripts.events.migrate_state --swarm rig --bucket inbox --no-keys --purge-envelopes --apply --quiescent
```

## Check a member's scope

From the member, with the credential `hive join` saved, a foreign subject is refused by the server:

```bash
nats --server "$AGENTIHOOKS_BUS_URL" --creds "$AGENTIHOOKS_BUS_CREDENTIALS" \
  pub swarm.other.queue.eng.work '{}'
# nats: permissions violation for publish to "swarm.other.queue.eng.work"
```

`hive join` saves the credential as `hive.creds` beside `hive.env` and points `AGENTIHOOKS_BUS_CREDENTIALS` at it. The same refusal holds for `swarm.other.dead.<id>`,
`swarm.other.state.<bucket>.<key>` and the JetStream API subjects of another swarm's streams, such as
`$JS.API.STREAM.MSG.GET.AGENTIHOOKS-6f74686572-h-bfdb74b91986464723022e957a6d5e52d6a5eb0070241ac54c0c979b13c398a6`
and the legacy `$JS.API.STREAM.MSG.GET.AGENTIHOOKS_6f74686572_STATE_spoke-work`.
The pull request suite proves this against the pinned
NATS server in the scoped NATS tests, together with a member's own queue, dead letter and state round trip and a
legacy bus working beside a scoped one.

## No shared hive user

Every hive connects with the member credential `hive join` minted for it. The Anton swarm NATS server trusts only
the operator's signing key: its rendered config carries no `accounts`, `authorization`, `no_auth_user` or password,
so a connection without a signed credential is refused. The service users the hub signs with
`agentihooks hive nats-trust` are listed in antoncore `k8s/values-overlays/agentihooks-swarm-nats/users.yaml`:
`swarm-controller`, `swarm-github-webhook` and `swarm-ledger`. The shared `swarm-hive` user, which subscribed to every
`_INBOX.>` reply subject, is no longer among them, so `hive nats-trust` stops signing it. antoncore's
`test_no_shared_hive_user_remains` reads that file and fails when a user named `swarm-hive` returns, or when any user
is granted publish on the spoke execution subject `swarm.*.execution.>`.

A `swarm-hive` credential signed before the user was retired stays valid until it is revoked; removing the user
only stops new signing. To revoke it, list the user under `retired` in the same file with the OpenBao record to
delete, then rerun `agentihooks hive nats-trust`: its key joins the shared NATS revocation hash and its record is
deleted. antoncore lists no `retired` entry for `swarm-hive` yet.

## A server leaves the group

A NATS server whose pod is gone still counts in the group of servers that must agree. `agentihooks hive
nats-remove-server NAME` reads whether the stopped server can leave, prints the group and every reason against it, and
changes nothing. With `--confirm NAME` it reads all of it again and sends one removal within a second of that reading.

It refuses while the values files of the dev and the released branch differ or still run the server, while the server
answers or the group does not show it as stopped, while another server or any copy of a stream or a consumer is not
level, while anything names the server or stands on it alone, when the group would not be the servers of the values
file, when fewer than three servers would be left (at least three must stay), when the leader's answer gives the
server's name and number to different members or knows the number alone because the leader restarted since, and while a
backup named with `--backup NAME SCHEDULE` runs or starts about now. An answer that does not come is a refusal. It
signs in with the system login of the hub signer record, and reads the names of the streams and consumers with a login
of the swarm account that it signs for itself and that may read nothing else.

A backup name may be the whole connection name or its service user. For a cron job, use `PROGRAM@JOB`, such as
`records.py@agentihooks-swarm-records-backup`: it also matches that program at a pod named
`JOB-NUMBER-SUFFIX`, with a numeric job suffix and a generated pod suffix of lowercase letters and digits.
Another program or a longer job name does not match. A name without `@` gains no pod matching. The schedule still
refuses a removal when the backup starts about now, even before its connection appears.

The way back: the servers refuse a removed server for five minutes. After that it joins again on its old disk once its
pod runs, so its disk stays for seven days. A removal without an answer is never sent again: read the group first.

## The grant check

The `lint-actions` job of the agentihooks test workflow runs `scripts.ci_hive_nats_grants` on pull requests into `dev` and
admitted manual dispatches, never in a merge group or on a push. It runs from the protected grader in the
`Hold the hive member NATS grants equal to the antoncore hive user` step. It reads antoncore dev's NATS values and
users files and compares the grants agentihooks renders with the antoncore users:

| Credential rendered by `scripts/hive/nats_grant.py` | antoncore user | Outcome |
|---|---|---|
| `member_claims`, with its `_INBOX.<user>.>` read as `_INBOX.>` | `swarm-hive` | Compared while the user exists; skipped with a notice once it is gone |
| `controller_claims` | `swarm-controller` | Always compared; a missing user fails the check |

It also holds the `swarm-ci-lab-scheduler` user to the names the lab scheduler binds, its own durable and the lab
relay's. It reads `LAB_STREAM`, `LAB_CONSUMER` and `RELAY_CONSUMER` from `scripts/events/lab_names.py`, a module with
no imports, without running it; tests hold that module equal to the stream, durables and subjects
`scripts/events/nats.py`, `scripts/ci_lab/scheduler.py` and `scripts/ci_lab/relay.py` bind. Every binding of each name
must be a top level non-empty string literal assignment, and the last one is graded; a binding made only at run time,
through `globals()`, `exec` or `setattr` on the module, is outside what this read sees. For each of the two durables
the user must name `$JS.API.CONSUMER.INFO.<stream>.<durable>`, `$JS.API.CONSUMER.MSG.NEXT.<stream>.<durable>`,
`$JS.ACK.<stream>.<durable>.>`, and also `_INBOX.>`, with no deny that overlaps one of them. Other subjects on the
user stay allowed. A missing user, or a name bound any other way, fails with `::error::The swarm NATS grants cannot be
read (...)`, so renaming the stream or either durable fails the check until the users file grants the new name.

Run it from an agentihooks checkout beside an antoncore checkout:

```bash
python -m pip install "pyyaml>=6.0" "cryptography>=42"
python -m scripts.ci_hive_nats_grants --agentihooks . --antoncore ../antoncore
```

With the hive user retired the check prints:

```text
The antoncore swarm-hive user is retired, so hives connect only with minted member credentials.
The controller NATS grants match antoncore: <n> publish and <m> subscribe subjects.
```

then a line of the same form for the ledger and a last line counting the 6 publish and 1 subscribe subjects the
`swarm-ci-lab-scheduler` user grants the lab scheduler,
and exits 0. A subject granted on one side only prints one `::error::` line naming the side that grants it, for
example `publish allow <subject> is granted only by the antoncore swarm-controller user
(k8s/values-overlays/agentihooks-swarm-nats/values.yaml).`, and exits 1. A lab scheduler subject the user does not
name prints one `::error::` line naming the subject, the source file that requires it and the users file, and a deny
that overlaps a required subject prints one naming the deny pattern and the subject it blocks; both exit 1. The
missing hive user is accepted only in operator mode, where the values file has no `accounts` block and users come from
`users.yaml`; a values file that still defines the `SWARM` account without `swarm-hive` fails with
`::error::The swarm NATS grants cannot be read (ValueError: the SWARM account has no swarm-hive user).`

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `select a swarm before opening a scoped queue` | A scoped bus was asked for a queue name that is not `swarm.<swarm>.ready.<lane>` | Pass the full lane queue name or call `for_swarm(<swarm>)` first |
| `queue '<name>' does not belong to swarm '<swarm>'` | The lane is not `eng`, `ci`, `review` or `plan`, or the name names another swarm | Use one of the four lanes of the bus swarm |
| `a scoped bus cannot change its swarm` | `for_swarm` was called on a view of a different swarm | Call `for_swarm` on the root bus |
| `permissions violation for publish to "swarm.<swarm>...."` on the member's own swarm | The signer record does not list that swarm for this member | Add it under `member_swarms`, then `agentihooks hive refresh` on the member |
| Member gets `permissions violation` on every subject | `member_swarms` lists this member with no swarms | Add its swarms, then `agentihooks hive refresh` on the member |
| `hive refresh` or `hive join` answers 403 `the hub record lists no member swarms for hive member <id>` | `member_swarms` exists but omits this member id | `agentihooks hive scope` on the hub, or add the member id with its swarms |
| `the hive offered an unscoped bus credential; ask its hub to list this member's swarms` | The invite is marked scoped but the hub record has no `member_swarms` field | Run `agentihooks hive scope` on the hub, then join again |
| `hive refresh`, `hive join` or `hive root-bus` refuses with `the hub signer record has no member_swarms field, so it scopes no member; it mints no unscoped bus credential`, or `hive invite` or `hive create` with `the hub signer record <path> has no member_swarms field` | The hub signer record has no `member_swarms` field, so the hub mints no member bus credential | Run `agentihooks hive scope` on the hub, then retry. The other `hive root-bus` refusals are in [Root hive bus settings](deployment-modes.md#root-hive-bus-settings) |
| A launch fails with `slot request names hive '<a>' but the sending credential is bound to hive '<b>'`, and the hub log shows `hub: refused a <op> in swarm <swarm>: ...` | The request body names a hive other than the one in its subject: a caller built `asker` and `Remote` with different hives | Pass the member's own hive to both; the launch path does this from `AGENTIHOOKS_SLOT_HIVE` |
| `TimeoutError: no responders for 'slots.<swarm>.<hive>'` on a member | No hub serves that subject | Check the hub is running and serving the swarm's account slots |
| `TimeoutError: request to 'slots.<swarm>.<hive>' timed out after <n> ms` on a member that also logs `permissions violation for publish` | The member's credential does not grant that subject, because the hive is not the one it was minted for or the swarm is not in its `member_swarms` entry, so the server drops the request | Ask as the member's own hive and swarm; `agentihooks hive refresh` the member |
| `TimeoutError: request to 'slots.<swarm>.<hive>' timed out after <n> ms` on a member with no permissions violation | The hub most likely answered after the timeout, or dropped the request from its serve queue | Check the hub is running and not overloaded; read its log for the `bus: dropped a request` and `late:` lines below |
| Hub log shows `bus: dropped a request on 'slots.<swarm>.<hive>' after it waited <n> ms in the serve queue, past its requester's 10000 ms wait` | All eight serve threads stayed busy for the hive's whole wait, so the request reached a thread after the hive gave up; see [How the hub serves requests](#how-the-hub-serves-requests) | Nothing to undo: the request claimed nothing, and for an `admit` the lane asks again at once for 5 seconds and then on each poll. Find what holds the threads in the `late:` admission lines and their step timings |
| Hub log shows `hub: events admission ... late: finished after <n> ms` with step timings that add up to far less than `<n>` | The admission waited in the serve queue before it started; `finished after` counts that wait, the step timings do not | Treat it as a full serve pool: look for slow admissions on other threads, not for a slow step in this one |
| `TimeoutError: nats: the server at <url> did not finish the connect handshake within <n> s` on a member | The NATS server accepted the connection but did not finish the handshake within the first connect bound | Check the NATS server is running and not overloaded |
| `no responders for 'swarm.<swarm>.slots'` | The member runs code from before the slot subject moved to `slots.<swarm>.<hive>` | Update the member to current code and run `agentihooks hive refresh` |
| `Unavailable: hive '<name>' cannot ask for account slots (invalid event subject token '<name>')` | The hive name holds `.`, `*`, `>` or whitespace | Use a hive name that is one subject token |
| `scoped queue migration is incomplete` | The hub has not finished `migrate_queue` for that lane | Finish the migration on the hub, then restart the member |
| The grant check fails with `the SWARM account has no swarm-hive user` | The antoncore values file still defines the `SWARM` account, so the check expects the shared user | Finish the antoncore operator mode change, which removes the `accounts` block, or restore the user |
| The grant check fails with `the SWARM account has no swarm-controller user` | The controller user is missing from antoncore `users.yaml` | Restore `swarm-controller` there; only the hive user may be retired |
| A hive logs `hive execution stops for swarm <swarm> failed (...)` naming a permissions violation on `$js.api.consumer.info.agentihooks-<hex>-stop.<consumer>` | The hive's credential was minted before the stop stream grants | On a member hive, `agentihooks hive refresh`, then restart its hive service; on the workstation root hive, restart the hive service; as in [Upgrading to the stop stream](#upgrading-to-the-stop-stream) |
| A hive logs a permissions violation on another hive's stop consumer, or on publishing or subscribing to `swarm.<swarm>.stop.>` | Code on that hive reads or writes stops outside its own consumer, which the grant forbids by design | Read stops only through `Stopper` on the hive's own durable; only the hub publishes stops |

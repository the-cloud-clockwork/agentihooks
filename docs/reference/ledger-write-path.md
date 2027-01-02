---
title: Ledger write path
parent: Reference
nav_order: 78
---

# Ledger write path
{: .no_toc }

Every ledger write runs the ledger API route code against one shared ledger store. Agents, the tick, the hub, the
controller and every other swarm client run that code in their own process. Only a browser sends writes over HTTP,
and the public host routes them to the ledger API service. The ledger server only reads: it serves the page, the
read API and the live event stream, and answers every write method as unsupported.

There is one write path. No setting switches a client back to the ledger server, and no client falls back to it when
the database is slow. Pull request 11561 delivered it on the operator's order of 16 November 2026. A host may run one
warm ledger writer that runs the same route code for every client on that host; see
[The warm writer socket](#the-warm-writer-socket).

1. TOC
{:toc}

---

## Who writes and how

| Writer | Path | Judged as |
|---|---|---|
| `agentihooks ledger` commands, `LedgerClient`, the stop hook, proof ledgers, uploads, outbox replays | This host's warm writer socket first, else in process: `scripts.swarm_ledger.ledger.client(slug)`, which returns `scripts.tick.adapters.writer_client.client` | The pinned agent, or the swarm's own service for service writes |
| The tick pass and the tick ledger port | In process, inside `database_ledger.acting("")`, even when a writer listens | The swarm's own service |
| The hub admission claim and its release | In process; the hub sets no swarm or agent name | The swarm's own service |
| The controller's hosted ledger | In process, inside `database_ledger.acting("")` | The swarm's own service |
| The ledger page in a browser | HTTP `POST`, `PUT` or `PATCH` to the public host, routed to the ledger API service | The operator's page session or ledger token, as [Hosted ledger auth](hosted-ledger-auth.md) describes |

The in-process transport is `database_ledger.request`. Each request becomes an in-memory exchange handed to the same
route functions the ledger API service serves (`routes.ledger_get` for reads, `routes.ledger_operation` for writes),
so revision guards, operation receipts, gates and derivations apply exactly as they do over HTTP. No ledger server is
contacted. A refusal comes back as the HTTP error the service would have sent, so callers keep handling
`409 revision_conflict`, `404 ledger_missing` and the others the same way.

### The warm writer socket

`writer_client.client(base, timeout)` builds a `ResourceClient` whose transport is `writer_client.routed` bound to
the client timeout; `database_ledger` imports the client back under the same name. Each request tries this host's warm
writer first, the `agentihooks ledger writer serve` process on `ledger-writer.sock` in the agentihooks home, which
answers with the same route code as the caller it names:

| Case | What the client does |
|---|---|
| The writer answers | Returns its reply; a status of 400 or more raises the same HTTP error the in-process transport raises |
| No socket file, a refused connection, or any other connect error | Runs the request in process through `database_ledger.request`. Nothing has been sent, so nothing runs twice |
| Inside a tick pass | Runs the request in process, so every tick ledger call keeps its `swarm_tick_ledger_call` journal line and the tick never waits on the writer |
| The writer took the request and the reply is lost: it closed with no answer, the read timed out, or the status line is unreadable | Raises `TimeoutError` and never runs the request in process, because the writer may already have applied it. Callers see the error a timed out ledger request raised before: `ledger.call` exits with it and `LedgerClient` treats the ledger as unanswered |

`database_ledger.request` itself never opens the socket, so the controller's hosted ledger and the writer always
answer in process.

`scripts.tick.adapters.writer_client` imports neither the ledger API service, the ledger server nor
`database_ledger` at load; `routed` imports `database_ledger` only to run a request in process. A command line write
that the writer answers therefore loads none of them.

The console script is `scripts.entry`. For `ledger` and `api` it loads the settings files through `hooks.config`, which
the server and the store read at import, and then runs `scripts.swarm_ledger.run`; every other command goes to
`scripts.install`. The installer, jsonschema, jwt, the inbox outbox, the workflow reader, the swarm store and the route
code load only in the command or the request that uses them. `tests/test_entry_light_imports.py` holds the list of
modules no ledger command may load before its first request.

The writer saves this host's copy of a ledger behind its reply. `warm_writer.saving_behind` gives the store's
`host_entries.Copies` one worker thread, which runs the saves in the order their commits queued them. A purge deletes
the copy at once, and again behind the queued saves. The writer finishes the queued ones before it ends. Every other process saves the copy before it goes on, since a short command
would end before a worker did.

A starting writer loads before it answers. `warm_writer.load_saved` reads every stored ledger this host keeps a saved
copy of and makes the private copy its first write takes, and only then does `warm_writer.bound` put the socket at
`ledger-writer.sock`, in one step. Until then the writer before it goes on answering, or,
where none runs, a client finds no socket and runs its request in process. A ledger that
cannot be loaded is logged and loads at its first request.

On a git checkout `agentihooks ledger writer serve` is a supervisor, `warm_writer.supervise`, that runs the writer as a
child process. A host with no checkout, such as a hive image, never moves, so the command is the writer itself.

| When the checkout moves | What happens |
|---|---|
| The next writer starts from the new code | It loads beside the running writer, which goes on answering |
| The next writer is loaded | Its socket takes the place of the running writer's, so new requests go to it. The supervisor ends the old writer, which finishes the requests it took and leaves the new socket in place |
| The next writer fails before it answers | The supervisor ends the running writer too and exits with the failed one's code, so the service starts the writer again |

Both writers hold their ledgers in memory while the next one loads. The supervisor keeps the code and the environment
it started with; restart the service to change either.

`host_entries.write` stores a copy piece by piece: the generation line, then the compact JSON of the ledger, one stored
part at a time, so a save never holds the text of the whole ledger. The pieces go to a staged file that replaces the
earlier copy only once it is whole. A save cut by any error removes the staged file and keeps the earlier copy.

### Where the time of a warm write goes

Measured on one hive on 23 December 2026, on a 77 MB ledger and a loaded host
([issue 16140](https://github.com/the-cloud-clockwork/agentihooks/issues/16140)):

| Cost | Time | State |
|---|---|---|
| Client imports in each command | about 0.9 s of CPU | Since 24 December the command loads only its own code, about half the processor time ([issue 16523](https://github.com/the-cloud-clockwork/agentihooks/issues/16523)) |
| Compiling the standard library at each start, since the hive image held no bytecode of it | about 0.3 s of CPU, measured 25 December | Since 25 December the worker base image compiles it once at build; the fresh check `ledger-start-from-bytecode` holds it ([issue 16748](https://github.com/the-cloud-clockwork/agentihooks/issues/16748)) |
| Client name lookup: a NATS connection that waited for the server's greeting | 0.36 to 0.40 s | `scripts.events.tls_first` starts TLS at once; since 24 December the client asks the writer, 0.01 s |
| The write itself in the writer | 0.26 to 0.54 s | Every write |
| Refresh of the writer's copy after another process wrote | 0.30 to 0.50 s | Reads only new events and reached records. Since 25 December `refresh.read_ahead` reads those records in two queries for both copies, and one more for each container those two did not foresee, such as one that gained a key before its last, where one query per container took 32 to 55 round trips |
| Rewrite of the host copy before the reply | 2.03 s | Runs behind the reply |
| Wait for the ledger lock another process holds | up to 2.40 s | Some writes |
| Talk count: 5 state store trips under the ledger lock, measured 24 December | 0.03 to 0.69 s | Runs after the commit, behind the reply |

A write to the swarm records that the login's own rights do not allow is refused before it is sent, with one log line,
`record write not sent`, that names the record. The message server never answers such a write. Before this check
each close of a fix from a hive, whose login may not write the list of pending session checks, held the ledger lock for
five seconds and agent starts waited behind it ([issue 18003](https://github.com/the-cloud-clockwork/agentihooks/issues/18003)).
The merge pass of the controller writes that list for it.

Two questions to the writer are no ledger API requests. A command's name is one: `writer_client.resolved` sends the
path `names` and the writer answers the name the swarm holds now, over the names store connection it keeps open. The
client looks the name up itself inside a tick pass, when no writer listens, or when an older writer answers `404`.

The other is what a close needs from GitHub. A fix that landed only tests closes on a green dev run that executed them,
and reading that took 72 to 108 seconds for one task, longer than a write waits for its answer
([issue 17358](https://github.com/the-cloud-clockwork/agentihooks/issues/17358)). So before an operations write that
closes a task, `writer_client.routed` sends the path `landings` with that write and waits up to 300 seconds. The writer
reads GitHub itself, takes nobody's word for the answer, and keeps it for 300 seconds. The write takes the kept answer
and asks GitHub nothing. A refusal is asked afresh by the next try. When the writer sends no answer, nothing is written.
An older writer answers `404`, and the write then reads GitHub before it takes the ledger lock, as one inside a tick
pass or with no writer does.

The reader first selects up to four successful `dev` Proofs runs whose current report names the changed tests.
It lists artifacts for at most twenty Proofs runs, reads smaller report sets first and downloads at most twenty
report records to find those selections. Selection reads no source archives or job logs. It then takes
up to four fallback candidates in turn from the landed commit and the newest green `dev` push and Proofs runs. Each run
is judged once, and all eight candidates share the same 90-second deadline. A small focused proof can therefore close
the task before an unrelated push with many reports is read. Selection alone never counts: the current attempt must
show passed execution, and the run head must hold the fix.

Discovery makes at most five workflow-list requests, each asking for twenty rows: one for focused proofs, then the
existing four fallback lists. Selection adds at most twenty artifact-list requests, one page of at most one hundred
rows per run; larger listings are left to the fallback. It follows no discovery pages. Up to twenty selection report
downloads precede the eight run judgments. Each judged run retains the existing limits of thirty
pages for its artifacts and thirty for its jobs; source archives are shared by head. Report and log downloads retain
their existing limits and share the same deadline. For a one-leg focused proof that closes immediately, discovery
uses one workflow-list request, up to twenty artifact-list requests, up to twenty report downloads, and up to twenty
ancestry comparisons; verification reads the
source archive, artifacts list, attempt jobs list, report archive and job log.

A refusal names each run the reader looked at and why it did not count: its source archive or its test report was not
read, with the reason, such as time was up, or it did not execute the changed test. The process that judged, the api
service or the writer of a host, logs the same line with the seconds spent.

Which sources of a landed commit only CI runs is read from GitHub once. The swarm store keeps the answer for 30 days for
that repository, commit, set of changed scripts and version of the judge, so the merge pass does not read them again in
every pass. The judge asks for the file list and one archive of the commit, 29 MB and about six seconds on 28 December
2026. A read that failed keeps nothing.

On a hive on 24 December 2026, at a load of 13 on 16 processors, 14 comment writes 0.7 s apart took a median of 0.73 s,
11 of them under one second: 0.46 s of client imports, 0.22 s in the writer and 0.05 s for the rest. The three slower
ones were the first write of a new writer, 2.6 s, which reads the host copy and makes its own copy of it, a 1.7 s wait
for the ledger lock, and a pause of the host. Two processes that write to the same thread also slow each other: a
revision conflict costs a retry, and the refused write used up the writer's private copy, 0.6 s to make again. Since
27 December a refused write gives the copy back: on the content of a 91 MB ledger in a SQLite store the write after a
refused one took a median of 0.48 s, 1.58 s before, and copied nothing under the ledger lock, 0.93 s before
([issue 17118](https://github.com/the-cloud-clockwork/agentihooks/issues/17118)). The first write of a process that
holds no copy still makes one, but now makes it before it takes the ledger lock. On a synthetic SQLite ledger of 15000
tasks that write held the lock for a median of 0.30 s, 2.82 s before. A write that publishes a plan no longer copies the
ledger to be able to undo it: 0.41 s under the lock, 0.48 s before
([issue 17156](https://github.com/the-cloud-clockwork/agentihooks/issues/17156)). Every write now brings its copy up to
date before the lock. A copy more than 256 writes old used to be loaded whole again under it, which held the live ledger
for 22.8 s on 27 December and one agent start for 11.4 s
([issue 17209](https://github.com/the-cloud-clockwork/agentihooks/issues/17209)).

`agentihooks ledger time-writes` reports the whole process time of such a write. It cannot split it, because a request
the writer answers records no substep; the probe scripts on the issue do.

### Slow writes

Two log lines name where a slow write spent its time. Neither holds a payload, a statement or an address.

| Line | Printed for | Holds |
|---|---|---|
| `ledger-write` | A write over one second that a process answers itself, such as every claim of the hub | The ledger, `outcome`, `wall_ms`, `waited_ms` for the ledger lock and a connection, `worked_ms` for the rest, each step, and for a claim of the hub the `holders` of a lock it waited over half a second for |
| `ledger-lock` | A hold of the ledger lock over half a second, the warm writer's included | The writer's identity, `phases` with the time of each step, `statements` with the count, time and longest statement of each phase, `collections` with the count and time of the memory collections of each generation that ran in the writer's thread, and `backend` |

`backend` is filled once a hold is two seconds old. A thread beside the write opens one short connection of its own, asks
once what the write's database backend waits on, and closes it. One process makes one look at a time.

| Field of `backend` | Meaning |
|---|---|
| `phase`, `held_ms` | The step the write was in and the age of the hold at the look |
| `state`, `state_ms` | What the backend did and for how long. `idle in transaction` means the database waited for the writer |
| `wait_type`, `wait_event` | What an `active` backend waited on, such as `Lock` or `IO`; both empty while it computed |
| `blockers` | The programs that held a lock it waited for |
| `active` | How many backends of the database server were active |
| `opened_ms`, `asked_ms` | How long the look's own connection and its query took |
| `failed` | The kind of the error when the look got no answer, or `unanswered` when the hold ended first |

`holders` names the writes the waiter stood behind. Inside one process the lock keeps the operation of its holder, so
each hold it waited for is named, one of them where several ledgers hold up a write of the whole store. Across processes each writer marks its process and its operation as shared advisory locks in the
lock statement itself, without another round trip. Once the wait is half a second old, a thread beside the claim reads
them every 0.1 s over one short connection of its own, so a hold that ended earlier, or between two reads, is not named.
The claim never waits for that thread, and one process makes one such look at a time; a claim beside it says `another look
runs`. A claim that queues behind a waiting write of the whole store names who holds that one up. A line keeps 20 holders.

The start line of an agent carries the same parts for its claim, see
[Admission timing marks](../pillars/hives.md#admission-timing-marks).

### Parity with the in-process call

`tests/swarm_ledger/test_warm_writer_parity.py` holds the warm writer to the in-process answer for each refusal and
audit effect in the tables below. Each case creates two ledgers from the same content in one store and sends the
same request twice: to the first ledger in process through `database_ledger.replied`, the route call the in-process
transport makes, and to the second over the socket through `writer_client.ask` to a `warm_writer.serve` thread. It then
requires both to match on:

- What the caller got: the status and decoded body, or the error class and message the request raised.
- The ledger state, the `events` rows (key, revision, position, value) and the `outbox` rows (revision, subject,
  value).
- The `relay_to_inbox`, `doctor_phrase` and `deliver_alerts` hooks the write fired, each with the state it received.
- The request metric samples the request left.

Each ledger's own slug, every clock field (`at`, `time` and any key ending in `_at`) and each outbox envelope's `id`
are blanked before the comparison, because the two ledgers are written moments apart. The suite stubs the authority
fence, Redis, the talk budget marks and the duplicate finder, so only the case under test can refuse.

Each of these refusals answers alike on both paths:

| Case | The write | Both paths answer |
|---|---|---|
| Schema | A comment with no `operation_id` | `400` with code `schema_invalid` |
| Authority | A comment sent by a caller acting as the agent `eng@ab-1` | `403` with code `forbidden` |
| Duplicate | A task add the duplicate finder matches to the ledger's first task | `200` with nothing applied, the operation rejected and `task t2 repeats task t1 "Parity task"` |
| Write gate | A comment from a worker that spent its talk budget after its last outcome | `200` with nothing applied, the operation rejected and `talk refused: <worker> made 10 talk writes` |
| Revision | A comment whose guard names a revision the thread never had | `409` with code `revision_conflict` |
| Writer floor, Postgres only | A task add after the stored writer floor is raised one version above the writer's | Both raise `Refused` with a message that starts `ledger writer version 1 is below version 2`; neither ledger's generation moves and the floor stays raised |

A conflicting write retries and lands alike. Both ledgers get a `ResourceClient`, one over `database_ledger.request`
and one over the socket. Before the first write lands, one comment is slipped into the thread in process, so the
revision the client read is stale. Both clients send the same four requests: read the thread (`200`), write
(`409 revision_conflict`), read the thread again (`200`), write (`200`). The retried comment is applied, and both
ledgers hold the same state, events and outbox rows. `ResourceClient.mutate` retries a `409 revision_conflict` only on a
path it read itself, up to five times with a jittered backoff that doubles from at most 0.25 seconds, and re-reads the
path's revision before each retry.

Each of these audit effects is left alike. One write adds a task, adds a comment and acknowledges events through
revision 1 as the swarm's own service. Both paths answer `200` with all three operations applied and the same reply,
and then each effect matches:

| Effect | What the suite requires on both ledgers |
|---|---|
| `events` | The same event rows, at least one |
| `outbox` | The same outbox relay rows, at least one; the ledgers are created at swarm size, so each write leaves outbox rows |
| `request-metrics` | No request metric sample on either path: both answer through `database_ledger.replied`, which records none |
| `inbox-relay` | The same inbox relay, doctor phrase and alert hook calls, at least one |
| `ack` | The same `events_ack` in the ledger's metadata |
| `write-ack` | The same reply to the write |

The suite runs on the SQLite test store, and also on shared Postgres when `LEDGER_TEST_POSTGRES_URL` names a database.
For Postgres it migrates a `PostgresLedgerRepository` on that URL and binds it into the ledger server's route code as
the publishing repository. With the URL set, 25 cases run: five refusals and six audit effects on each store, the retry
on each store, and the writer floor on Postgres. Without it, 12 run on SQLite and pytest skips the writer floor test
for its empty parameter set.

The `Run the idle writer lock holder scenario` step of the `Writer lock` workflow runs the suite against its Postgres
after the other Postgres scenarios and fails with
`The warm writer parity scenarios on SQLite and Postgres did not all run.` unless the log reports ` 23 passed`; see
[Verification in CI](shared-ledger-database.md#verification-in-ci). Run it the same way against a Postgres test
database of your own, in one process with no test workers as the workflow does, because the writer floor case changes
the floor row every writer on that database reads:

```bash
LEDGER_TEST_POSTGRES_URL=postgresql://postgres@127.0.0.1:5432/ledger \
  python -m pytest tests/swarm_ledger/test_warm_writer_parity.py -n 0 -v -rs --tb=short
```

Leave `LEDGER_TEST_POSTGRES_URL` unset to run the SQLite cases only. The writer floor test restores the floor to the
required version when it ends, so point the URL only at a test database. In an agent session the
[Local test guard](local-test-guard.md) blocks this command unless `AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN` is `true`.

### The store a write lands in

The route code writes the store the process is configured for:

- Postgres when `AGENTIHOOKS_SWARM_DATABASE_URL` is set, through `PostgresLedgerRepository`. Every process that
  writes a ledger must carry the same URL; [Shared ledger database sessions](shared-ledger-database.md) covers the
  writer lock, session limits and the writer floor.
- Otherwise the SQLite store in the `LEDGER_DIR` folder. Only processes that see the same folder share it, as the
  services of one Compose stack do through their shared data volume.

Since every writer reaches the store directly, access to the shared database is the write trust boundary. A process
holding the database URL can write any ledger on it.

A process that sets `LEDGER_DIR` itself to a folder other than `~/development-ledger`, with
`AGENTIHOOKS_SWARM_DATABASE_URL` unset or empty, keeps its ledgers in that folder: the files under `~/.agentihooks` do
not fill the URL for it. With the URL in the process environment the database decides the store, and a swarm session, a
master included, that runs `agentihooks ledger new` or `agentihooks swarm init` with both set is refused. Unset
`LEDGER_DIR` for the shared store, or unset the URL to keep the proof in its folder. A folder under `~/scratchpad` keeps
its own store even with the URL set.

A host that keeps its ledger folder elsewhere and shares the database names both `LEDGER_DIR` and the URL in
`~/.agentihooks/.env`, or exports both. `AGENTIHOOKS_SCRATCH_SHARED_DATABASE=1` asks for the shared database from any
folder.

Test runs drop the URL and the addresses of the ledger servers (`LEDGER_URL`, `SWARM_URL`) before collection, and a
test that connects to a database on another machine fails.

### Who a call acts as

`database_ledger.principal()` names the caller the route code judges, in this order:

1. The name set by `database_ledger.acting(name)`. The empty name is the swarm's own service.
2. A pinned agent, by its name. A process is pinned when it carries both a swarm and an agent name: a registered
   agent session, or `AGENTIHOOKS_SWARM` with `AGENTIHOOKS_AGENT_NAME`.
3. Otherwise the swarm's own service.

Two refusals protect this:

- When the process acts as a named principal, a pinned agent or an `acting` name, a request that names another
  agent in `X-Ledger-Agent` is refused with `403 forbidden` and `this process acts as <principal>, not <claimed>`.
  A process acting as the swarm's own service admits any `X-Ledger-Agent`.
- A pinned agent on a remote host that asks for a service write without the tick's credential is refused with
  `a remote ledger client cannot make service writes; the operator credential stays on its host`
  (`authority_context.service_refused`). `LedgerClient` raises it as a `SwarmError`, the ledger command exits with it
  and the stop hook raises it as a `PermissionError`.

`X-Ledger-Token` is checked only behind the HTTP service. In process the store access is the credential, so a join
or acknowledgement probe reports only refused and unreachable faults.

### Use it

The ledger command runs the route code in process. Reads and writes look the same as before the change:

```bash
agentihooks api --slug my-swarm get tasks/t-docs
agentihooks api --slug my-swarm --as engineer@host-1 comment tasks/t-docs "The reference page landed"
```

Python code takes the same client. A tick, hub or other service caller wraps its calls in `acting("")`:

```python
from scripts.swarm_ledger import ledger
from scripts.tick.adapters import database_ledger

with database_ledger.acting(""):
    api = ledger.client("my-swarm")
    state = api.snapshot("my-swarm")
```

Never build a `ResourceClient` without `transport=`: the `ledger-client-in-process` rule refuses it (see
[Guards](#guards)).

## The ledger API service

`scripts.swarm_ledger.api_service` is the one process that takes ledger writes over HTTP. It serves the ledger page's
writes, runs the schema migration and runs the write side upkeep.

```bash
python -m scripts.swarm_ledger.api_service --serve
```

`--serve` is the only mode; without it the command exits with `--serve is the only mode`.

### Routes it answers

| Method and path | What it does |
|---|---|
| `POST`, `PUT`, `PATCH` under `/api/v1/` | The version one API: operations, saves and setting changes, through `api.handle` |
| `PUT /api/<slug>` | A legacy whole page save |
| `PUT /api/layout` | The viewer's page layout |
| `PUT /api/swarm/<slug>` | A swarm control from the page: start, pause, stop, close, reopen, autonomy, scaling, models and the others the page sends |
| `POST /api/media/<slug>/...`, `POST /api/artifacts/<slug>/...` | A media or artifact upload |
| `POST /api/<slug>/session` | Opens the operator's page session as an `HttpOnly`, `SameSite=Strict` cookie, `Secure` under TLS or edge auth |
| `POST /api/bin` | Moves a ledger to the bin, stopping its swarm, or restores it |
| `GET /healthz` | `200` with `{"dir": "<LEDGER_DIR>"}` |
| `POST /healthz` | Writes the `.healthz` probe file in `LEDGER_DIR`, then answers as `GET /healthz` |
| `OPTIONS` | A CORS preflight for the write routes |

Any other `GET` answers `404` with `the ledger API service takes writes; read from the ledger server`. The service
defines no `DELETE` handler; no ledger write uses that method, so a `DELETE` gets `501` from the HTTP server.

### Settings

| Setting | Default | Meaning |
|---|---|---|
| `LEDGER_API_HOST` | `127.0.0.1` | Address to listen on; containers set `0.0.0.0` |
| `LEDGER_API_PORT` | `8766` | Port to listen on |
| `LEDGER_DIR` | `~/development-ledger` | The ledger folder: the SQLite store without a database URL, plus media, artifacts and the probe file |
| `AGENTIHOOKS_SWARM_DATABASE_URL` | unset | The shared Postgres ledger database |
| `LEDGER_TLS_CERT`, `LEDGER_TLS_KEY` | unset | Serve https with this certificate and key |
| `SWARM_PUBLIC_URL`, `SWARM_ALLOWED_HOSTS` | the ledger server's defaults | The public origin and the `Host` values the service answers; it always adds `localhost` and `127.0.0.1` on its own port |
| `SWARM_AUTH_MODE` | `local` | `edge` marks the page session cookie `Secure` |

The service reads the same Redis and bus settings as the ledger server for the swarm controls and relays it runs.

### Host check

Every request is refused unless its `Host` header equals an allowed value exactly, port included. The service starts
from the ledger server's list, `ledger_link.allowed_hosts()`: `LEDGER_HOST`, `127.0.0.1` and `localhost` on
`LEDGER_PORT` (default 8765, and always 8765 for the shared ledger folder), the host and port of `SWARM_PUBLIC_URL`
and each comma separated `SWARM_ALLOWED_HOSTS` entry. That list names the ledger server's port, so before it listens
`serve()` adds `127.0.0.1` and `localhost` on `LEDGER_API_PORT`. A health probe sent to the service's own loopback
port, such as the Compose health check's `http://127.0.0.1:8766/healthz`, is answered with `200`.

With the Compose `api` settings the list is `api:8766`, `127.0.0.1:8765`, `localhost:8765`, `127.0.0.1:8766` and
`localhost:8766`, plus the `SWARM_PUBLIC_URL` host and port and any `SWARM_ALLOWED_HOSTS` entries. Before
[pull request 11667](https://github.com/the-cloud-clockwork/agentihooks/pull/11667) the two `8766` loopback entries
were missing, so the Compose health check got `403`, `api` never turned healthy and `front` never started.

A refused request gets `403` with the text `host not allowed`; under `/api/v1/` it gets `403` with error code
`forbidden` and the message `Host not allowed`.

### Start and stop

At start the service:

1. On the shared database, runs `migrate()`: the schema and the writer floor. Clients never create or change the
   shared schema, so start the API service before any other writer on a new database. On a SQLite folder it takes the
   folder's writer lease instead, without waiting. A second writer on the same folder exits with
   `ledger folder <dir> already has an active writer, pid <pid> on <host>; a second writer is refused`.
2. Adopts legacy ledger files into the store and reloads the operator writes an earlier server recorded as not yet
   relayed to the inbox, so the upkeep loop replays them.
3. Starts the upkeep loop, every two seconds: [the ledgers' clock](#the-life-of-a-ledger) and alert expiry every
   fifteen passes; the unrelayed write replay every five passes.
4. Starts the outbox relay to the bus.

It then prints one start line that names the methods it answers, so a method routing rule can be read against it:

```text
ledger API service on http://0.0.0.0:8766 answering GET, POST, PUT, PATCH, OPTIONS, dir /data
```

`SIGTERM` stops the listener, ends the upkeep loop and, on a SQLite folder, releases the writer lease.

### The life of a ledger

A ledger stands on HOME, in the archive or in the bin, the trash. The active check, which somebody sets and nothing
sets by itself, decides how long. The rules hold for a ledger with a swarm and for one without.

| Where | Without the active check | With it |
|---|---|---|
| HOME | 8 hours after it was created or restored: to the archive | Stays while it works; 30 days paused, stopped or closed without a break: to the archive |
| Archive | 7 days after it came there: to the bin | Stays until a person moves it |
| Bin | 30 days after it came there: deleted from the database for good | The same; only a person brought it there |

- A swarm still running when its ledger leaves HOME is told to stop first, and the tick keeps running it until it is
  stopped. A ledger whose swarm cannot be told to stop, or cannot be read, stays and is tried again.
- A ledger without a swarm works when it is changed, so its 30 days count from its last change.
- Restoring from the archive or the bin gives 8 new hours and keeps the check. Clearing the check starts the time
  again from that moment: 8 hours on HOME, 7 days in the archive.
- The first turn of a new installation moves nothing: ledgers already there count from that moment. A ledger that
  arrives by an import or a swarm restore counts from its arrival, and a swarm snapshot carries its check.
- The operator sets the check on the page, a master with `agentihooks swarm <id> set active=on|off` or `--active` at
  creation. Every other lane is refused.

The clock turns every thirty seconds in the ledger API service, by the time of the shared database. With several
services one does the work of a turn, and a turn with nothing to do takes no writer lock. On a ledger folder without a
shared database, which may be a copy, it moves ledgers but sends no stop: the tick stops a swarm whose own ledger left
HOME. Each move writes one line to the service's log:

```text
ledger demo-swarm from home to archive: 8 hours without the active check
```

`POST /api/v1/bin/actions` takes `delete`, `restore`, `archive`, `activate` and `deactivate` with a `slug`.
`GET /api/v1/ledgers`, `/api/v1/archive` and `/api/v1/bin` list the three places, and `GET
/api/v1/ledgers/<slug>/life` tells where one ledger stands and when it moves next.

## The read only ledger server

The ledger server (`scripts.swarm_ledger.ledger_server`) keeps every read: the page, `GET /api/v1`, the event
stream, media files and exports. Its HTTP handler defines only `GET` and `OPTIONS`:

- `POST`, `PUT`, `PATCH` and `DELETE` get `501 Unsupported method` from the HTTP server. So does `HEAD`, which the
  fronts send to it.
- Its CORS preflight allows only `GET`.
- Its ledger services carry no write hooks: each hook (bin, layout, write gate, inbox relay, alert delivery, swarm
  control and its arguments, lifecycle, quota refresh, the doctor stop phrase) raises `405 method_not_allowed` with
  `The ledger server only reads; the ledger API service takes writes`, and it holds no doctor controls.

The ledger server and the API service build their services through the same factory, `ledger_server.api_services`;
the API service passes every write hook and the ledger server passes none.

## Route page writes by method

Every deployment puts one front on the public address and splits requests by method: `GET` and `HEAD` go to the
ledger server, every other method to the API service.

| Deployment | Front | Reads to | Writes to |
|---|---|---|---|
| Compose stack from `agentihooks swarm init` | nginx service `front` on `${SWARM_BIND:-127.0.0.1}:${SWARM_PORT:-8765}` | `${SWARM_LEDGER_SCHEME:-http}://swarm:8765` | `http://api:8766` |
| Local ledger Compose file `deploy/compose/ledger.yaml` | nginx service `front` on `127.0.0.1:${LEDGER_PORT:-8765}`, host network | `127.0.0.1:${LEDGER_READ_PORT:-18765}` | `127.0.0.1:${LEDGER_API_PORT:-8766}` |
| Workstation stack adopted with `agentihooks swarm init --adopt` (adopt overlay) | nginx service `front` on `127.0.0.1:8765`, host network | `127.0.0.1:18765` | `127.0.0.1:8766` |
| `agentihooks-swarm` chart | Traefik `IngressRoute` `<fullname>-api` on `api.publicRoute.host` | The existing ledger ingress | `<fullname>-api` port `http` for `POST`, `PUT`, `PATCH`, `DELETE` and `OPTIONS` |

Clients never use the front for writes; only the browser does. A smoke check of the front must read and write
through it, since every other client bypasses it.

### Compose stack

`agentihooks swarm init` copies the stack and starts `swarm` (the ledger server), `api`, `front`, `controller`,
`redis` and `nats`, and waits until `redis`, `nats`, `swarm`, `api` and `controller` report healthy. The `swarm`,
`api` and `controller` services mount the same `swarm-data` volume at `/data`, so without a database URL they share
one SQLite folder, and the `api` service holds its writer lease. With `AGENTIHOOKS_SWARM_DATABASE_URL` in the stack
`.env`, all of them use that database.

```yaml
  api:
    command: [python, -m, scripts.swarm_ledger.api_service, --serve]
    environment:
      LEDGER_API_HOST: 0.0.0.0
      LEDGER_API_PORT: "8766"
      LEDGER_DIR: /data
      SWARM_ALLOWED_HOSTS: api:8766,${SWARM_ALLOWED_HOSTS:-}
    volumes:
      - swarm-data:/data
  front:
    image: mirror.gcr.io/library/nginx:1.27-alpine
    ports:
      - "${SWARM_BIND:-127.0.0.1}:${SWARM_PORT:-8765}:8765"
    volumes:
      - ./deploy/compose/ledger-front.conf:/etc/nginx/templates/default.conf.template:ro
```

The front's routing, from `deploy/compose/ledger-front.conf`:

```nginx
resolver 127.0.0.11 valid=1s;
location / {
    set $upstream ${SWARM_LEDGER_SCHEME}://swarm:8765;
    if ($request_method !~ ^(GET|HEAD)$) {
        set $upstream http://api:8766;
    }
    proxy_pass $upstream;
    proxy_set_header Host $http_host;
}
```

- `proxy_set_header Host $http_host` forwards the `Host` the client sent, port included. Both services compare it
  exactly with their allowed values ([Host check](#host-check)). For a client using a non-default port, nginx's
  `$host` drops that port and fails to match the corresponding `host:port` entry.
- `proxy_pass` names a variable, so nginx resolves `swarm` and `api` at request time. The `resolver` line sends those
  lookups to Docker's embedded DNS server and caches each answer for one second. Requests after cache expiry resolve
  the name again, allowing nginx to discover a recreated container's new address without restarting the front.
  Cache validity does not set a recovery deadline. Without the resolver every request answers `502` and the front logs
  `no resolver defined to resolve swarm`.

The packaged stack, `scripts/swarm/stack/deploy/compose/ledger-front.conf`, is the same file byte for byte, and the
repository root `compose.yaml` has the same services for a source build. The host names a browser may use are listed
in the [Compose quick start](../getting-started/compose-quick-start.md#host-names-the-services-answer).

### Local ledger Compose file

`deploy/compose/ledger.yaml` runs the workstation ledger as three host network services: `ledger` on
`LEDGER_READ_PORT` (default 18765), `api` on `LEDGER_API_PORT` (default 8766) and `front` on `LEDGER_PORT` (default
8765), which keeps the address clients and the browser already use. The front renders
`deploy/compose/ledger-local-front.conf.template` with only the three port settings, and waits until `ledger` and
`api` are healthy.

This front forwards `Host $http_host` as well, so the services see `127.0.0.1:8765` when the browser uses the
default address. For the shared ledger folder the ledger server's own address is port 8765 whatever its listen port,
so both services admit that value. Its upstreams are loopback addresses rather than names, so it needs no
`resolver` line.

### Adopted workstation stack

`agentihooks swarm init --adopt` adds `deploy/compose/adopt.yaml` to the stack, and the overlay runs the same three
services on the host network from the adopted checkout: `swarm` (the ledger server) on its read port 18765, `api` on
8766 and `front` on 8765, the shared folder's fixed address, rendering `deploy/compose/ledger-local-front.conf.template`.
The front reads that template from the stack folder, where swarm init writes it beside the overlay, never from the
checkout: the template and the front command that fills it always come from the same copy, so a dev pull cannot hand
the front a template variable its command does not set. Run `agentihooks swarm init --adopt` again to take a newer
template.

The adopted ledger serves the shared ledger folder, whose address is pinned to 8765 whatever `LEDGER_PORT` says. The
ledger server therefore binds `LEDGER_READ_PORT` when it is set and keeps 8765 as its own address for links, the
shared server identity and the `Host` check. It also admits `127.0.0.1`, `localhost` and `LEDGER_HOST` on the read
port, so the `swarm` health check, a `GET /healthz` sent to the read port, answers `200` instead of waiting on the
front. Without `LEDGER_READ_PORT` the ledger server binds and admits only its own address, as before.

## Helm chart configuration

The chart's `api` block deploys the API service. It renders only when `api.enabled` is true and `hiveOnly` is false.

| Value | Default | Meaning |
|---|---|---|
| `api.enabled` | `false` | Deploy the API Deployment, Service and NetworkPolicy |
| `api.replicas` | `2` | Replica count; at least 1 |
| `api.rollout.maxSurge`, `.maxUnavailable` | `0`, `1` | The Deployment's rolling update for every replica count. The default needs no room beyond the replica count and keeps `replicas - 1` pods serving; set `1`, `0` where the node has room for a surge pod |
| `api.port` | `8766` | Container and Service port, named `http` |
| `api.env`, `api.secretEnv` | `{}`, `[]` | Settings for the API container only, added after `ledger.env` and `ledger.secretEnv` |
| `api.podDisruptionBudget.enabled`, `.maxUnavailable` | `true`, `1` | A PodDisruptionBudget, rendered only with more than one replica |
| `api.publicRoute.host` | `""` | The public host; when set, the chart adds the Traefik `IngressRoute` for write methods |
| `api.publicRoute.priority` | `1000` | Traefik route priority among IngressRoutes on the host; the route matches only write methods and `OPTIONS`, so reads keep the ledger's Ingress |
| `api.publicRoute.entryPoints` | `[]` | Traefik entry points |
| `api.publicRoute.serversTransportName` | `""` | A Traefik `ServersTransport`, for example one that trusts the ledger certificate |
| `api.publicRoute.tls` | `{}` | The route's `tls` block |
| `api.affinity`, `api.tolerations` | `{}`, `[]` | Pod scheduling |
| `api.priorityClassName` | `""` | The pod's PriorityClass; empty renders none |
| `api.resources` | requests cpu `50m`, memory `256Mi`, ephemeral storage `64Mi`; limits memory `1Gi`, ephemeral storage `256Mi` | Container resources |

The API container runs `python -m scripts.swarm_ledger.api_service --serve` with `LEDGER_API_HOST=0.0.0.0`,
`LEDGER_DIR=/data` on an `emptyDir` volume, `SWARM_PUBLIC_URL` and `SWARM_ALLOWED_HOSTS` built from the release, and
readiness and liveness probes on `GET /healthz`. When `ledger.tls.secretName` is set it mounts that secret, serves
https, probes over https and the `IngressRoute` sends to it with `scheme: https`.

An overlay that turns it on:

```yaml
ledger:
  secretEnv:
    - name: AGENTIHOOKS_SWARM_DATABASE_URL
      secretName: agentihooks-swarm-database
      key: url
api:
  enabled: true
  publicRoute:
    host: swarm.example.com
    entryPoints: [websecure]
    serversTransportName: ledger-tls
    tls:
      secretName: swarm-example-com-tls
```

The chart refuses to render:

| Message | Fix |
|---|---|
| `api.enabled needs the shared database: set AGENTIHOOKS_SWARM_DATABASE_URL in ledger.env or ledger.secretEnv, since the api service writes the ledger over it` | Add the database URL to `ledger.secretEnv` (or `ledger.env`). The API Pod's `/data` is an `emptyDir`, so only the shared database keeps its writes |
| `api.replicas must be at least 1` | Set `api.replicas` to 1 or more |

### The database URL every component receives

Every component that writes the ledger runs the route code in process, so it needs the database URL. The chart
copies `AGENTIHOOKS_SWARM_DATABASE_URL` from `ledger.secretEnv` (as a secret reference) or `ledger.env` into the hub,
the controller, `worker` Pods and worker hives. A component that sets the variable in its own `env` or `secretEnv`
keeps its own value. A worker hive with `envFromSecrets` gets none from the chart; put the URL in one of those
secrets.

### Network policy

With `networkPolicy.enabled` and `api.enabled`, the `<fullname>-api` NetworkPolicy admits the release's own Pods and
`networkPolicy.ingressFrom` on the `http` port. Add the ingress controller there so the public route reaches the
API Pods.

### Hosted hub

A hosted hub writes task claims in process, so `agentihooks hub run` refuses to start when the ledger is remote and
no shared database is set. It prints this line and exits 2:

```text
hub: a hosted hub writes task claims in process over the shared database and needs AGENTIHOOKS_SWARM_DATABASE_URL
```

The ledger is remote when `ledger_link.remote()` says so: outside local client mode, with `SWARM_URL` set, or with a
hosted ledger that answers at `AGENTIHOOKS_HOSTED_LEDGER_URL` for an agent or hive ledger credential ([Client mode
resolution](deployment-modes.md#client-mode-resolution)).

## Guards

| Guard | What it holds |
|---|---|
| `tests/swarm_ledger/test_ledger_write_cutover.py` | The hub claim and release land in the store with no ledger server request; a stale hub claim is refused by the route; the ledger server answers `POST`, `PUT`, `PATCH` and `DELETE` with `501`; every write hook of the read only ledger server refuses with `405`; a hosted hub without the shared database refuses to start |
| Feature map entry `swarm-ledger-api-writes` | The behaviour, its operator words and its tests; its Semgrep rule `feature-ledger-api-writes` holds `client` to the warm writer first transport, `partial(routed, timeout)`, and the hub's database check |
| `tests/tick/test_database_ledger_writer_route.py` | A request goes to a listening writer; an absent or refusing socket runs it in process; a lost reply after send raises `TimeoutError` with the route code never called; a writer refusal raises the in-process HTTP error; a tick pass stays in process and journals while a writer listens |
| Feature map entry `ledger-slim-write-client`, `tests/swarm_ledger/test_writer_client.py` | A write through `ledger.client(slug)` goes to a listening writer as the caller with the worktree header and never runs in process; a fresh interpreter that sends one such write leaves the ledger API service, the ledger server and `database_ledger` unloaded |
| `tests/swarm_ledger/test_warm_writer_parity.py` | Each listed refusal and audit effect, and the revision conflict retry, answer and leave rows alike over the warm writer socket and in process, on SQLite and on shared Postgres in the `Writer lock` workflow; see [Parity with the in-process call](#parity-with-the-in-process-call) |
| Feature map entry `ledger-warm-writer` | The warm writer's behaviour and its tests: the socket tests in `tests/swarm_ledger/test_warm_writer.py` and the refusal, retry and audit effect parity tests; the Postgres only writer floor parity test carries no feature marker |
| Feature map entry `compose-api-health-and-front-proxy` | The API service answers a health probe sent to its own loopback port (`test_the_api_service_answers_a_health_probe_sent_to_its_own_loopback_port`); every front config forwards `Host $http_host` and never `$host` (`test_the_front_forwards_the_host_the_client_sent_with_its_port`); both Compose front configs resolve `swarm` and `api` through `127.0.0.11` (`test_the_front_resolves_the_swarm_and_api_names_through_the_compose_dns_at_request_time`) |
| Feature rule `feature-tick-database-ledger` | The tick route acts as `database_ledger.acting("")`, the tick ledger port builds its client with `ledger.client`, and `ledger.client` returns `writer_client.client` with no other path |
| Rule `ledger-server-reads-only` | No `do_POST`, `do_PUT`, `do_PATCH` or `do_DELETE` in the ledger server module, whether defined, assigned or set with `setattr`, and no `setattr` under a computed name there |
| Rule `ledger-client-in-process` | No `ResourceClient` anywhere in the tree without a transport, by keyword or position, and none with `transport=None`; the warm writer first transport of `writer_client.client` is the one transport beside the in-process one |
| Incident rule `ledger-write-switch` | No `database_ledger.serving()` or `database_ledger.scoped(...)` under `scripts/` or `hooks/`: no switch to the ledger server |

`ledger-server-reads-only` and `ledger-client-in-process` run in the whole tree scan from
`.semgrep/ledger-server-writes.yml`, with red and clean fixtures in `.semgrep/ledger-server-writes.test.py`.
`ledger-write-switch` is in `.semgrep-incidents/ledger-server-write.yml` with its fixtures in
`.semgrep-incidents/ledger-server-write.py`.

## What was removed

These no longer exist; an older page or note that names them describes the previous write path:

- The HTTP write transport in the ledger client (`server_call`, `remote_call`), the `talk` queue that waited for a
  down ledger server, and ledger server autostart from a write.
- The ledger server's write routes, its writer lease and its write upkeep.
- The cutover switch: the `ledger_cutover` module, the `api-url` and pending API url swarm settings, the
  `ledger-ready` command and scoped routing.
- Schema creation by clients on the shared database; only the API service migrates it. A SQLite folder still sets up
  its tables on first open.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| A write gets `501 Unsupported method` from the ledger server | The writer runs a release from before the write path change and still posts to the ledger server, as hive Pods on an older image do. Check the release with `agentihooks hive list` and roll the hives onto the current release. A browser seeing it means the front sends writes to the ledger server: check the method routing above |
| The page reads fail with `404` and `the ledger API service takes writes; read from the ledger server` | The front sends `GET` to the API service. Route `GET` and `HEAD` to the ledger server |
| `this process acts as <principal>, not <claimed>` | The request names another agent in `X-Ledger-Agent` than the pinned agent or the `acting` name. Write as the process's own agent |
| `a remote ledger client cannot make service writes; the operator credential stays on its host` | A pinned agent on a remote host asked for a service write. Write as the agent; service writes belong to the tick, hub and controller |
| `agentihooks hub run` exits 2 naming `AGENTIHOOKS_SWARM_DATABASE_URL` | A hosted hub has no shared database. Set the URL on the hub; the chart copies it from `ledger.secretEnv` |
| The API service exits at start with `already has an active writer` | Another process holds the SQLite folder's writer lease. Stop that writer by its process id, or move both onto the shared database |
| A controller, hub or worker gets `404 ledger_missing` (`No such ledger`) for a ledger the page shows | Its process writes a different store: it has no database URL and opens an empty SQLite folder of its own, or the shared schema was never migrated. Give it the shared URL and start the API service against that database first, since only the API service creates the schema |
| `server refused: 500` with `storage_error` and `Resource could not be read or written` | The route code could not read or write the store. Check that the process's database URL or `LEDGER_DIR` names the shared store and that the database answers |
| Compose `swarm init` stops with `api is <state>` | Read `docker compose --project-name agentihooks-swarm logs api`; the API service starts once Redis and NATS are healthy. Log lines `"GET /healthz HTTP/1.1" 403` mean the image predates the [Host check](#host-check) entries for the service's own port: run an image built after pull request 11667 |
| Every request through a front answers `403 host not allowed`, or under `/api/v1/` `403 forbidden` with `Host not allowed` | The `Host` the client sent is not listed: add the `host:port` to `SWARM_ALLOWED_HOSTS` or set `SWARM_PUBLIC_URL`. When the address is listed, the front forwards `$host` and drops the port; forward `$http_host` |
| A Compose front answers `502` and logs `no resolver defined to resolve swarm` | The front config has no `resolver` line, so nginx cannot resolve the variable upstream. Add `resolver 127.0.0.11 valid=1s;` and restart the front |
| The `scenario` job of the `Writer lock` workflow fails with `The warm writer parity scenarios on SQLite and Postgres did not all run.` | Fewer than 23 parity cases passed. A failed case means the socket answer, the rows or the hooks differ from the in-process call: read its assertion in the job log. Exactly 11 passed with the writer floor test skipped means `LEDGER_TEST_POSTGRES_URL` was not set for the step |

## Related pages

- [Service split design record](service-split.md): where the API service sits in the planned service split.
- [Deployment modes](deployment-modes.md): moving a swarm to the hosted ledger and which work runs where.
- [Shared ledger database sessions](shared-ledger-database.md): the writer lock, session limits and the writer floor.
- [Hosted ledger auth](hosted-ledger-auth.md): page and agent credentials behind the HTTP services.
- [Docker Compose quick start](../getting-started/compose-quick-start.md): the stack `swarm init` starts.

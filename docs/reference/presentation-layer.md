---
title: Presentation layer architecture
parent: Reference
nav_order: 12
---

# Presentation layer architecture

The ledger pages, HOME and BIN form the presentation layer of agentihooks. Since 2026-10-06 the operator treats them as a product in their own right. This page records the constraints, the system as it runs today, what limits it, the target architecture, and the order of migration.

For heartbeat handling, reconnect examples and the live replay regression, see
[Ledger watcher replay verification](watch-ledger-replay.md).

## Constraints (operator decisions)

| Decision | Detail |
|---|---|
| Stack | Plain HTML, CSS and vanilla JavaScript. No frameworks (React, Next, Vue), no bundler, no build step. |
| API | A proper, versioned API layer between the pages and the store. |
| Database | A real database. Start on SQLite behind a storage interface so a later move (for example to Postgres) is a swap, not a rewrite. |
| Design | `DESIGN.md` at the repo root: design system 2026-001 structure, colours only in `palette.css`, no glow, near-black canvas. |

## Today

| Concern | How it works now |
|---|---|
| Page load | Every page is a static shell of about 22 KB: `shell.html` for a ledger, `home.html` for HOME and BIN. A shell carries the page version, slug and token in meta tags and links its CSS and JS under `/static/<page version>/`, served with an immutable cache; it holds no ledger record and no inline script or style. Serving it never writes the record. Every HTML response carries an enforced Content-Security-Policy: scripts, styles, images and connections from the same origin only. |
| Page rendering | The ledger page reads its metadata from `GET /api/v1/ledgers/{slug}` and its state from the event stream snapshot, then renders only what is visible: closed sections, folded comment dropdowns and hidden panels render nothing until opened, lists show 50 items per page, the operator notes list and question answers the latest 50, and every comment dropdown its newest eight ([Comment list paging](#comment-list-paging)). A task's work folder lines load from `GET /api/v1/ledgers/{slug}/tasks/{id}/workspace` when the operator asks for them in its Contract and proof block. Phase status and labels come from the served view's `phase_status`, and tooltip numbers from `GET /api/v1/tips`. A deep link `#item-<list>-<id>` opens the section and page that hold its target. HOME, ARCHIVE (`/?view=archive`) and BIN (`/?view=bin`) are one static shell whose script builds the view and reads `GET /api/v1/ledgers`, `/api/v1/archive`, `/api/v1/bin` and `/api/v1/tips` through the shared API module. The Active check in a HOME or ARCHIVE row and in the Swarm tab sends `activate` or `deactivate` to `POST /api/v1/bin/actions`; the Swarm tab reads its state from `GET /api/v1/ledgers/{slug}/life` on load, once a minute and after each change. A ledger HTML file left from the old format is read only for its seed and token on import. |
| Page code | Native ES modules under `static/js/` for the ledger page and `static/home/home.js` for HOME, ARCHIVE and BIN; stylesheets under `static/css/` beside `palette.css`. |
| Operator write | The page sends `PUT /api/<slug>` with `{changes, ops}` and an `X-Ledger-Token`. The public host routes it, with every other write method, to the ledger API service, which answers with a bounded acknowledgment (applied and rejected ids, rev, warnings); the page takes the new state from the event stream served by the ledger server. `GET /api/<slug>` is retired and answers 410. |
| Agent write | The `agentihooks ledger` CLI runs the same `POST /api/v1/ledgers/{slug}/operations` route in process, over the shared ledger database, as schema checked operations; no network write leaves the agent's host. `agentihooks ledger --slug <slug> show` prints the whole ledger for an agent to read, the same way. `watch_ledger` follows the ledger server's event stream over the network and, when it names a newer revision, reads only the parts it prints from in process over the shared ledger database; on a remote host it asks that database at each interval instead. |
| Live refresh | Server push: each tab holds one `GET /api/v1/ledgers/{slug}/events` stream (fetch streaming, token in a header). It receives one snapshot of the ledger and the swarm status, then patches of them as they change, and a heartbeat every 5 s. The server samples swarm status once per ledger while a stream is open. Quota refresh keeps its own five minute cadence. |
| State | `ledgers.sqlite3` in the ledger folder is the record, behind `LedgerRepository`: one row per JSON value of each ledger (fields, collection items, threads), an append only event table, the page token and a summary row per ledger, and the bin and restore registries. No ledger JSON or HTML file is written. Hooks and gates read only the parts they need through a read only connection. Swarm, inbox and health live in Redis. `localStorage` keeps only per-viewer folds, layout and caches. |
| Concurrency | One `BEGIN IMMEDIATE` transaction per mutation applies the ops, derived priorities, notifications and alerts, the revision and its events, then writes only the rows whose values changed. WAL lets readers run beside the writer; the in process lock only orders the server's own threads. A generation number per ledger tells each process when its cached copy is stale. |

## Comment list paging

Every comment dropdown on the ledger page opens on its newest eight comments:
the comments under a task, a phase, a follow up, a question and the comments
on an operator note. A **Show N older comments · M left** control sits under
the list. Each click adds the next ten older comments above the ones already
shown; the last click shows what remains and the control disappears. The
summary line reads **Comments**, followed by **· N** once the item has
comments, where N counts every comment that is not deleted.

| Comments on the item | Shown on open | Control |
|---|---|---|
| 8 or fewer | All of them | None |
| 25 | Newest 8 | `Show 10 older comments · 17 left` |
| 25, after one click | Newest 18 | `Show 7 older comments · 7 left` |
| 25, after two clicks | All 25 | None |

The ledger server appends each new comment to the end of its thread, so
comments render oldest at the top and newest at the bottom, above the
**Add comment** button.

### Behaviour while the page is open

- The count of shown comments is kept per list. Opening more on one task
  leaves every other dropdown at eight.
- A comment arriving from the event stream keeps that count: the list still
  shows the same number of comments, now ending at the new one, and **M left**
  grows by one.
- Folding a dropdown and opening it again keeps its count. Reloading the page
  or opening it in another tab starts every list at eight again; only the
  open or folded choice of each dropdown is remembered per viewer.
- Deleted comments are not shown and are not counted.

### Show all comments and Hide all comments

The per section **Show all comments** and **Hide all comments** toggles, and
the page wide one, only open or fold the dropdowns. They do not change how
many comments each list shows: an opened dropdown still starts at its newest
eight.

### Other lists

The same pager drives every list on the page with a different page shape.
Sections and the outline show 50 items per page with **Show 50 more …** under
the list. The operator notes list and question answers show the latest 50
with **Show 50 older …** above the entries. A deep link `#item-<list>-<id>`
pages its target in.

| Shape | First page | Per click | Control |
|---|---|---|---|
| `COMMENT_PAGE` | 8 newest | 10 older | below the comments |
| `FULL_PAGE` (threads) | 50 newest | 50 older | above the entries |
| `FULL_PAGE` (lists) | 50 first | 50 next | below the items |

Both shapes live in `static/js/pages.js`. `commentsView` in
`static/js/threads.js` passes `COMMENT_PAGE` to `threadView`, so every
comment dropdown pages through one helper. The sizes are constants in the
page code, not settings: changing them is a code change on `dev`.

### Troubleshooting

| Report | Cause and check |
|---|---|
| A dropdown shows eight comments while its summary counts more | Expected: press **Show N older comments** under the list. |
| The control vanished before the oldest comment | It disappears only when every comment that is not deleted is shown. Compare the summary count with the comments shown; deleted comments are not counted. |
| A list went back to eight comments | The page was reloaded or opened in a new tab, where every list starts at eight. |
| **Show all comments** did not show older comments | That toggle only opens the dropdowns; use **Show N older comments** inside each one. |

## Write thread and stream publication

An operations write (`POST /api/v1/ledgers/{slug}/operations`, and the page's
`PUT /api/<slug>`) does only the work its reply needs on the request thread:
copy the stored ledger, apply the operations, write the changed rows and answer.
Building the page stream view and diffing it against the last frame happens on
one background thread. Delivered by
[pull request 5136](https://github.com/the-cloud-clockwork/agentihooks/pull/5136).

Before that change, a profile of the recorded operations corpus (issue 4980)
showed each write doing work proportional to the whole ledger four times on the
request thread: the stream view rebuild and diff (32 percent of write CPU), the
stored fragment rebuild (33), a whole document encode and parse to get a
mutable copy (19) and the mutation itself (12). The change removes the first and
the third from the request thread; the fragment rebuild and the mutation stay.

### Stream publication

The server's repository is wrapped by `Publishing`, which hands each new stored
generation of a ledger to the stream publisher:

| Step | What happens |
|---|---|
| Write or read | `apply_ops`, and any read through `current`, compares the stored generation with the last one published for that ledger. A newer one is queued and the caller returns at once. |
| Queue | One entry per ledger. A newer generation replaces an older one still waiting, so a burst of writes publishes only the newest state. |
| Thread | One daemon thread named `ledger-publish`, started on the first queued generation, publishes each queued generation to every stream publisher and records it as published. |
| Failure | The write has already returned its reply. The thread writes `stream publish for <slug> generation <n>: <error>` to the server's stderr and the stream keeps its last frame. The next read or write of that ledger queues the generation again. |

Acceptance, refusal, revision, persistence and relay outcomes of a write do not
depend on the publisher. One outcome changed on purpose: a publication failure
used to raise into the writer after the write had committed; now the writer
never sees it.

Stream subscribers therefore see a write as a patch shortly after its reply,
not before it. A client that needs the result of its own write reads the reply,
which carries the applied and rejected ids and the revision.

### Mutable copy

A write needs a copy of the stored state that the operations may change. It
used to get one by encoding the whole ledger to JSON text and parsing it back.
`Entry.mutable()` now copies the state structurally with the same result a JSON
round trip gives:

| Value | Copy |
|---|---|
| list | A new list of copied items |
| dict whose keys are all strings | A new dict of copied values |
| `str`, `int`, `float`, `bool`, `None` | Shared, since they cannot change |
| Anything else: a tuple, a dict with a non string key, a subclass | Encoded and parsed on its own, as before |

`apply_ops` applies operations to the writer copy the previous write left
([Writer copy rebuild](#writer-copy-rebuild)). Only when there is none does it
copy the stored entry this way, sharing its stamp records instead of copying
them. It copies the written entry again for the caller
unless it passes
`copy_state=False`. On the recorded 8.2 MB corpus the structural copy took 34 ms
of thread CPU against 79 ms for encode and parse.

### Stored fragment reuse

The repository keeps each cached ledger as a tree of fragments (the
`fragments` module of the ledger repository): one fragment per top level key,
per row of a top level list, and per `_meta` member, with `_meta.events` as a
list and `_meta.stamps` as a map of records. A list nested inside a row is
part of that row's fragment. An export joins each fragment's UTF-8
bytes, which are kept on the fragment once built, so the export of a later
generation that shares a fragment joins its bytes without encoding it again.
The stored text is encoded again from the fragments each time it is read.

Each new generation builds its fragment tree from the new state and the
previous tree. A value keeps its previous fragment when:

| Check, in order | Cost | Result |
|---|---|---|
| The value is the very object the previous fragment holds | None | The previous fragment is reused. Delivered by [pull request 8569](https://github.com/the-cloud-clockwork/agentihooks/pull/8569) |
| The value equals the previous value and its `orjson` encoding hashes to the previous signature | One encode of that value | The previous fragment is reused |
| Neither | One `orjson` encode for the signature, then one strict encode | A new fragment. The strict encoder refuses NaN and Infinity, which `orjson` would write as `null` |

A list or map whose parts all come back as the previous fragments, in the same
order and number, returns the previous fragment itself, so an unchanged
subtree costs one identity check per part. A value `orjson` cannot write, such
as an integer outside 64 bits, takes its signature from the strict encoder.
Stamp records were already reused by identity
([pull request 8441](https://github.com/the-cloud-clockwork/agentihooks/pull/8441)),
and a write encodes only the stamp records it replaced or added
([Writer copy rebuild](#writer-copy-rebuild)).

Identity reuse is safe because a stored fragment value is never changed in
place: a write applies its operations to a separate writer copy of thawed
values, and the stored tree is replaced, not edited. Stamp records are the one
exception: the writer's stamp map shares its records with the stored tree, and
a write replaces a stamp record, never edits one.

Three cases build a new tree:

| Path | Previous tree | What the change saves |
|---|---|---|
| A write on this server (`_write`) | The cached entry's tree | Rows the operations did not replace are shared objects, so they skip the encode |
| A refresh after another server wrote (`_entry`, through the changed rows in `row_changes`) | The cached entry's tree | The refreshed state shares every unchanged row with the cached state. Before the change each of them was encoded only to compare its signature |
| A whole rebuild: no cached entry, a gap in `row_changes`, a generation outside the kept window, or a write that changed more than 5000 paths (recorded as `null`) | None | Nothing; every value is encoded once |

The hosted ledger runs several ledger servers on one
[shared database](shared-ledger-database.md#the-writer-floor), so every write
on one pod is a refresh on the others, under the per ledger load lock that the
next request on that pod waits for. The figures below are recorded in
[pull request 8569](https://github.com/the-cloud-clockwork/agentihooks/pull/8569).
On a saved copy of the hosted ledger the refresh thread CPU per refresh was
between 0.040 and 0.049 s before the change and between 0.017 and 0.021 s
after it, and the full export stayed byte equal to one built by a fresh
reader. Before the change, the hosted write p95 over the live hour from 00:55
to 01:55 UTC on release 2.17.466 was 1.334 s, against the 0.82 s write p95
baseline. The hour after the
change is measured with the command in
[Measuring operations writes](#measuring-operations-writes).

`tests/swarm_ledger/test_fragment_encoding.py` guards the behaviour: it builds
a document whose state shares one row and the title with the previous one,
counts every `orjson.dumps` call and fails unless the only one is for the
changed row, the shared fragments are the previous objects, and the joined text
equals a fresh encode of the whole state.

### Writer copy rebuild

A write leaves two things for the next write on the same process: the new
fragment tree and a writer copy, the private state the next write applies its
operations to. `Entry.for_write()` hands the writer copy over once. When there
is none, it builds a fresh copy whose stamp map shares its records with the
stored state.

Before it takes the ledger's locks, `apply_ops` brings the entry this process
holds up to date, however old it is, and has `Entry.prepare()` make the writer
copy when there is none, as on the first write of a process. An entry more than
`CHANGES_KEPT` writes old is loaded whole again, also before the locks. Writes
that start at once share that one copy, and a write that waits while another has
the copy out makes none. When another process writes between the copy and the
lock, the write reads the changed rows into the stored state and into the copy
under the lock, as every refresh does.

`apply_ops` takes the copy through `Entry.lent()`. A write that raises, such as
one refused for a revision conflict, gives it back equal to the stored state:
each leaf that still holds its stored fragment stays the same object, and every
other leaf is made again from its fragment. The next write then copies no whole
ledger while it holds the ledger's locks. The copy stays lent until the write is
committed and cached, so a write that fails at its commit or after it gives it
back too, equal to the generation still cached.

A batch with a `plan_add` lands whole or not at all. `mutation.snapshot` keeps
each leaf with its stored fragment before the operations run and copies only the
leaves that hold none, such as one a checkbox change of the same write reached.
`mutation.roll_back` makes the changed leaves again the same way.

`writer_copy.written(state, previous)` builds both from the state the
operations produced and the previous tree. `_write` calls it inside the
transaction `apply_ops` opens, so it runs while the write holds that ledger's
locks: the process lock for the ledger and, on the
[shared database](shared-ledger-database.md#the-writer-lock), the shared
writer lock with the ledger's own advisory lock (`lock_ledger`). On a SQLite
folder the transaction holds the `BEGIN IMMEDIATE` write lock of the database
file. Every other write of that ledger waits until it finishes, and on SQLite so
does every write to another ledger in the same file.

`written` runs three steps:

1. `fragments.document(state, previous)` builds the new tree, reusing previous
   fragments as [Stored fragment reuse](#stored-fragment-reuse) describes.
2. `writer_copy.detached(tree, previous, state)` keeps the stored tree and the
   writer copy apart. A fragment built in this write gets one thawed copy of its
   value for the tree and another for the writer copy, so the next write's
   operations never reach a stored value, except the stamp records step 3
   shares. A fragment reused from the previous tree keeps its stored value, and
   the writer copy keeps its own.
3. When the stored `_meta.stamps` is a map of record fragments, the writer
   copy's `_meta.stamps` becomes a shallow copy of it, so the two share every
   stamp record. Otherwise the writer copy keeps the copy step 2 made.

A task write replaces one or two stamp records, and a busy ledger holds tens of
thousands of them. Before
[pull request 12050](https://github.com/the-cloud-clockwork/agentihooks/pull/12050)
steps 1 and 2 both walked every record: `fragments.document` called `stamp`
once per record, and `detached` recursed into every child of every mapping,
changed or not. Now both rebuild only the records the write replaced or added.

#### Finding the replaced records

`fragments.replaced(new, old)` compares two mappings by key order and object
identity:

- It returns `None` when `new` does not start with `old`'s keys in `old`'s
  order: a key was dropped, the keys were reordered, or a key was inserted
  before the stored ones.
- Otherwise it returns `old`'s keys whose value in `new` is a different object,
  then the keys `new` adds after `old`'s, in order.

The scan uses `islice`, `compress` and `map(operator.is_not, ...)`, so it runs
in C and makes no Python call per kept record. It compares identity only, so a
replaced record equal to the stored one is still named; the encode step then
finds it equal and keeps the stored fragment. With
`old = {"a": first, "b": second}`:

| `new` | `replaced(new, old)` |
|---|---|
| `{"a": first, "b": second}` | `[]` |
| `{"a": first, "b": {"rev": 1}}` | `["b"]`, though the new record equals `second` |
| `{"a": {"rev": 1}, "b": second, "c": first}` | `["a", "c"]` |
| `{"b": second, "a": first}` | `None`: the stored order moved |
| `{"a": first}` | `None`: `b` was dropped |

#### Rebuilding the stamps fragment

`fragments.meta_part` sends a `_meta.stamps` mapping to `fragments.stamps(value,
previous)`:

| Case | What it builds |
|---|---|
| No previous stamps fragment, or a previous one that is not a map of record fragments, such as a scalar or a leaf | The whole map: one `stamp` call per record, each record encoded |
| `replaced` returns `None` | The whole map in the new order. A kept record's fragment is reused by identity, but each record still costs one Python call |
| Every named record comes back as its stored fragment, or none is named | The stored stamps fragment itself |
| Otherwise | A new fragment holding copies of the stored parts and values, with a fresh `leaf` for each replaced or added record |

`writer_copy.detached` handles every mapping fragment the same way. It copies
the mapping's parts, values and writer dict, which runs in C, and recurses only
into the keys `replaced` names between the new and the previous parts. When
`replaced` returns `None` it recurses into every key. Unchanged children carry
over with no recursive copy. A list still walks every item, so a changed tasks
list costs one `detached` call per task.

Both rely on the rule the stamp records already followed: a write replaces a
stamp record with a new object and never edits one in place. The writer copy
shares its stamp records with the stored state. An in-place edit changes the
writer copy and the stored state together, so the write neither encodes nor
writes that record, and the database keeps the old value.

#### Measured cost

All figures come from pull request 12050, on a scratch copy of the
rig-grade-swarm ledger with 5964 tasks, 75966 stamp records and 62 MB, imported
into a SQLite repository. The harness called `apply_ops` the way the API does:
three single task writes, the second under `cProfile`, then a burst of 20
concurrent task writes. The host ran at a load average of 12 to 23, so each
measurement is a pair: the harness on dev at `1b19d6f0ef`, the code before the
change, then on the code after it. The table shows the two pairs whose after
run used the merged code, which the pull request labels C and D. The pull
request also lists a first profile on dev alone and two pairs, A and B, whose
after run used an earlier cut that looped over the records in Python.

| Run | Single write CPU, s (unprofiled, profiled, unprofiled) | Burst max lock wait, s | Burst median lock wait, s |
|---|---|---|---|
| First pair, before | 0.87, 1.22, 1.64 | 17.21 | 7.38 |
| First pair, after | 0.33, 0.62, 0.33 | 9.19 | 4.26 |
| Second pair, before, during a load spike | 1.96, 3.08, 2.64 | 32.50 | 17.84 |
| Second pair, after | 0.63, 0.70, 0.48 | 11.04 | 5.84 |

- In the profiled write before the change, `writer_copy.written` took 1.225 of
  1.720 s and `detached` made 81954 calls. After it, `written` took 0.205 and
  0.247 s in the two profiled writes, and `detached` made 5972 calls, one per
  task in the changed tasks list.
- On a ledger of stamp records only, with one record replaced per write, the
  pull request's `stamps_scale.py` harness took the median of seven writes. The
  stamps rebuild took 0.51 and 0.61 s at 76000 records and 1.60 and 1.59 s at
  152000 before the change. After it, it took 0.10 and 0.11 s at 76000 and
  0.17 and 0.22 s at 152000. The remaining cost is the scan and a few dict
  copies, all in C.
- 14 writes at a fixed clock, a comment add and an update that changes nothing
  among them, produced identical stored text, cached state, writer copy, stored
  field rows and reloaded text before and after the change.

The change left these passes over the whole ledger in every write: task leaf
hashing in `fragments.document` (about 0.08 s on that copy),
`hierarchy.sync`, `outbox.changed`, `ledger_core.earliest` and the derive
passes in `mutation.apply`.

#### Profile one rebuild

This script times one writer copy rebuild on a synthetic ledger of 76000 stamp
records and 6000 tasks, after a write that changes one task and replaces one
stamp record. Save it as `profile_write.py` outside the checkout and run it
from the checkout root with `PYTHONPATH=. python profile_write.py`, so it
imports that checkout's code. Under `python -I` the path is ignored and an
installed copy of the package is profiled instead.

```python
import cProfile
import pstats

from scripts.swarm_ledger.repository import writer_copy

records = {f"tasks/t{n}/done": {"at": n, "rev": 1, "by": "swarm"} for n in range(76000)}
state = {"_meta": {"rev": 1, "stamps": records}, "tasks": [{"id": f"t{n}", "state": "open"} for n in range(6000)]}
stored, writer = writer_copy.written(state, None)

writer["_meta"]["rev"] = 2
writer["tasks"][0]["state"] = "claimed"
writer["_meta"]["stamps"]["tasks/t0/done"] = {"at": 99, "rev": 2, "by": "engineer"}

profile = cProfile.Profile()
profile.runcall(writer_copy.written, writer, stored)
stats = pstats.Stats(profile)
print(f"{stats.total_calls} calls, {stats.total_tt:.3f} s")
stats.sort_stats("cumulative").print_stats(r"writer_copy|fragments", 6)
```

Two runs of each on one host gave, Before on dev at `157164982`, the parent of
the commit that merged pull request 12050, and After on dev at `848f98e4d`:

| Code | Calls | `detached` calls | `written`, s |
|---|---|---|---|
| Before pull request 12050 | 352149 | 82005 | 0.312, 0.529 |
| After | 48172 | 6006 | 0.067, 0.051 |

The call counts are exact for this input. The times move with host load.

#### Guards

| Guard | What it holds |
|---|---|
| `tests/swarm_ledger/test_writer_stamp_cost.py` | One write makes as many Python calls on 4000 kept stamp records as on 2000. The rebuilt writer copy stores what a fresh encoding of the written state stores. Kept records reuse their fragments, and an unchanged map or an equal replaced record keeps the stored stamps fragment. Reordered, added and dropped records build a new fragment in the new order, and a write that reorders the ledger and its stamp records stores the new order in both the stored tree and the writer copy. A scalar or leaf stamps value before the write leads to a full encode. A write leaves the stored fragments and the state it started from unchanged |
| Feature map entry `ledger-write-stamp-cost` | The behaviour and its seams: `writer_copy.written` and `detached`, `fragments.document`, `stamps` and `replaced` |

The call count test read red on the code before the change with
`assert 8088 == 4088`
([Proofs run 44327740072](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44327740072)):
before the change each extra stamp record added two Python calls.

### Measuring operations writes

The live server records CPU and wall time of every write in its
[request metrics](ledger-request-metrics.md) journal. Operations write CPU
median and wall p95 over one fixed hour:

```bash
END=$(date +%s)
python -m scripts.swarm_ledger.request_metrics --writes --hours 1 --end "$END" --limit 10000 \
  | jq -c '{matched, truncated, complete: .coverage.complete},
      (.routes[] | select(.route == "/api/v1/ledgers/:slug/operations") | {method, count,
        cpu_median: ([.records[].cpu_seconds] | sort | .[(length/2|floor)]),
        wall_p95: ([.records[].wall_seconds] | sort | .[(length*0.95|ceil)-1])})'
```

A read of the live server on 2026-10-23:

```json
{"matched":154,"truncated":false,"complete":true}
{"method":"POST","count":96,"cpu_median":0.31858792599999997,"wall_p95":3.658822054974735}
```

The targets set for this change were a CPU median below 0.433 s and a wall p95
below 1.37 s, compared over equal hours before and after the server restarted on
the change. CPU is time on the request thread only, so publication work no
longer counts toward it; wall time also includes lock wait and the time other
threads hold the CPU, which the `lock_wait_seconds` field separates.

In CI, the `operations-cpu` proof replays the recorded corpus on the base and on
the head, on one runner, and compares every outcome, CPU per write and peak
memory:

```bash
gh workflow run proofs.yml --ref "<branch>" -f proof=operations-cpu -f base=origin/dev
```

The replay waits for queued publications (`Publishing.drain`) before it reads
the stream, so stream outputs compare exactly. On pull request 5136 the outputs
were identical, CPU per write fell from a mean of 0.247 s to 0.200 s and a p95 of
0.351 s to 0.263 s, and peak memory stayed at 313 MB
([run 39375266112](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39375266112)).
That job stays red on a fixed halving bar set by an earlier task, which needs the
fragment rebuild gone too.

`tests/swarm_ledger/test_writer_thread_work.py` guards the behaviour: it
profiles the request thread during a replay and fails if whole ledger encoding
runs there or if the stream publisher runs on the writer's own thread. It read
red on the code before the change
([run 39375053092](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39375053092)).
The [ledger load gate](ledger-load-gate.md) stayed green
([run 39375289330](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39375289330)).

### Troubleshooting

| Symptom | Cause and fix |
|---|---|
| A write returned but the page did not change | The publication is still queued or failed. Look for `stream publish for <slug> generation <n>` on the server's stderr; the next read or write of that ledger retries. A failure on every retry is a bug in the stream view, not in the write. |
| A test reads the stream right after a write and sees the old frame | Publication runs on another thread. Call `drain(timeout)` on the repository first; it raises `TimeoutError` when publications are still pending after the timeout. |
| Operations CPU median stayed near 0.43 s | The server still runs code from before pull request 5136. Restart it on current code and read a fresh hour. |
| Refresh CPU per cross pod write near 0.045 s on a large ledger | The pod still runs code from before pull request 8569, or every refresh is a whole rebuild. Check the release, then check that writers record their changed rows: an unrecorded generation bump forces a whole rebuild on every other pod ([writer floor](shared-ledger-database.md#the-writer-floor)). |
| Wall p95 high while CPU median is low | The time is spent outside the request thread's CPU: read `lock_wait_seconds` and `other_wall_seconds` in the [request metrics](ledger-request-metrics.md#summary-view) before blaming the write path. |
| A task write spends about a second of CPU on a ledger with tens of thousands of stamp records, and bursts of task writes wait ten seconds or more for the ledger's lock | The writing process runs code from before pull request 12050 and rebuilds every stamp record under the lock. Every writer runs the write in its own process ([Who writes and how](ledger-write-path.md#who-writes-and-how)), so check the release of every process that writes the ledger: the ledger API service, agents' ledger commands, the tick, the hub and the controller. Hive Pods run their own release; `agentihooks hive list` shows it, as the [write path troubleshooting](ledger-write-path.md#troubleshooting) describes. To check a checkout, run the [profile](#profile-one-rebuild) on it: about 82000 `detached` calls instead of about 6000 mean the old code |
| One write takes much longer than a task write on the same ledger | It dropped or reordered stamp records, or inserted one ahead of the stored keys, so `replaced` returned `None` and the stamps rebuild walked every record. This is expected for such a write. A task write that only replaces records or adds them at the end takes the short stamps path, while the whole ledger passes listed under [Measured cost](#measured-cost) still run |
| A stamp record changed in the writer's state but the database and the page keep the old one | Code edited the record in place. Assign a new record to its key instead: `stamps[key] = {**stamps[key], "rev": 2}` |

## What limits it

| Severity | Finding |
|---|---|
| Resolved | Every op rewrote the whole document. On a copy of the largest live ledger one chat line wrote 16.6 MB and took 0.73 s; now it writes about 150 KB of database pages and takes 0.09 s, and twenty writes from four threads wait 0.41 s at the median instead of 1.90 s. |
| Resolved | Each operations write built the page stream view and encoded the whole ledger on the request thread. Both now stay off it ([Write thread and stream publication](#write-thread-and-stream-publication)). |
| Resolved | Each write rebuilt every stamp record of the stored tree and the writer copy while it held the ledger's lock: about one second of CPU per task write on a copy of a ledger with 75966 records, and burst lock waits up to 17.21 s, 32.5 s under a load spike. It now rebuilds only the records it replaced or added: 0.33 to 0.63 s per write and burst lock waits up to 9.19 s, 11.04 s under the load spike, on the same copy ([Writer copy rebuild](#writer-copy-rebuild)). |
| Resolved | Whole-document polling, replaced by the event stream: idle tabs and watchers transfer only heartbeats, and a change sends a patch of the changed items. |
| P1 | One monolithic inline script with no module boundaries; behaviour cannot be tested in isolation from the page. |
| P1 | HTML built by placeholder substitution in Python, with escaping done by hand at each call site. |
| P1 | No API version and no schema: routes are string matches and bodies are validated by hand. |
| P2 | CSS and JS are inlined per page rather than served as cacheable files. |
| P2 | The ledger page response carries no Content-Security-Policy; only media and artifacts do. |
| P2 | One static bearer token per ledger, embedded in the page. Host and origin checks are the real CSRF defence. |
| Resolved | The 2 s scan of every ledger HTML file and the merge of hand edited seeds are gone; agents change the ledger through the CLI. |

Not yet measured: writes per minute in a busy swarm.

## Target

```
 browser (static HTML + CSS + ES modules, no build)
   │  GET /app/*.html  /static/*.css  /static/js/*.js     (cacheable files)
   │  fetch /api/v1/...                                   (JSON resources)
   │  fetch stream /api/v1/ledgers/{slug}/events          (server push)
   ▼
 ledger server  (Python stdlib HTTP, one process)
   ├─ API layer: routes → handlers → validation (JSON schema per resource)
   ├─ domain: ledger_core pure functions (apply_op, apply_changes, validate)
   ├─ LedgerRepository (interface)
   │     ├─ SQLiteLedgerRepository   (WAL, the record)
   │     └─ PostgresLedgerRepository (later, same interface)
   └─ swarm / inbox / health readers → Redis (unchanged)
```

### Front end

- Pages are plain HTML files with no Python templating: `ledger.html`, `home.html`, `bin.html`. Each page fetches its data from the API after load.
- `palette.css` plus one stylesheet per page, served as files. Colours stay in `palette.css`.
- JavaScript as native ES modules loaded with `<script type="module">`: `api.js` (fetch and errors), `events.js` (event stream over fetch), `store.js` (in-page state), and one module per area (`tasks.js`, `phases.js`, `chat.js`, `swarm.js`, `outline.js`, `layout.js`). Repeated markup uses `<template>` elements.
- Impeccable live mode works on static HTML files with no build step, so this layout is its best case.

### API

- Versioned under `/api/v1`, one resource per path: `ledgers`, `ledgers/{slug}`, `…/phases/{id}`, `…/tasks/{id}`, `…/tasks/{id}/comments`, `…/questions`, `…/followups`, `…/notes`, `…/chat`, `…/artifacts`, `…/swarm` (control), `…/swarm/health`, `quota`, `bin`.
- `GET` returns one resource or a page of a collection; `POST`/`PATCH` change one thing and return it. No whole-document replies.
- A JSON schema per request body, checked in one place.
- `GET /api/v1/ledgers/{slug}/events` with `Accept: text/event-stream` is a server-sent event stream; without that header the same route stays the paginated events collection. Each event carries an opaque cursor as its id; a reconnect sends `Last-Event-ID` and gets the retained events after it (256 per ledger). A cursor from another server start, another ledger or past retention answers 410 `cursor_expired`, and the client reconnects without it to get a fresh snapshot. It replaces both pollers and the file re-read in `watch_ledger`.
- The CLI moves to the same endpoints, so agents and the page share one contract.

### Database

| Option | Fit today | Limit |
|---|---|---|
| **SQLite** (stdlib `sqlite3`, WAL) | One host, one server process, writes already serialized through that process. WAL lets readers run while one writer writes. Row updates make I/O proportional to the change. No new dependency or service. | Single host and single writer process. Running more than one server process, or moving into the cluster, brings the ceiling back. |
| Postgres (already runs in `anton-prod`) | Many processes, network access, mature tooling. | Adds a network dependency: the operator's local tool would depend on the cluster being up. |
| Redis as the record | Already carries swarm, inbox and health; a good bus for event fan-out. | Key-value shape fits phases → tasks → threaded comments → event log poorly. Keep it as transport, not as the record. |

**Decision: SQLite first, behind `LedgerRepository`.** A later move to Postgres means a second implementation of the same interface plus a one-time data copy.

Tables: `ledgers(slug, revision, generation, token, summary, touched_at)`; `fields`, `resources` and `threads(slug, path, parent, key, position, kind, value)`, one row per JSON value, where `resources` holds collection items and `threads` holds comments and answers; `events(slug, key, revision, position, value)`; `registry(slug, path, value)` for the bin and restore marks; `revisions`, `seed_base` and `seed_deltas` keep the seeds an imported ledger carried, read only by an explicit export.

`LedgerRepository` methods: `get_document`, `read` (named parts only), `apply_ops`, `list_summaries`, `exists`, `token`, `create`, `delete`, `restore`, `export_document`, `import_document`. `agentihooks ledger storage export SLUG` and `import PATH` move a complete document in and out losslessly; an imported document must export equal to its source or nothing is stored. A ledger JSON or HTML file found in the ledger folder is imported once: it is first copied into `.imported/` and the copy checked byte for byte, then imported and verified, then removed. `agentihooks ledger storage cutover` does that for the whole folder.

## Migration (one PR per step, every step keeps today's pages working)

1. **Split the page script into ES modules.** Move the inline script of `template.html` into `static/js/*.js` loaded as modules; same placeholders, same API. Proof: the existing browser tests pass unchanged.
2. **Introduce `LedgerRepository` over the current files.** Done 2026-10-07.
3. **Add `SqliteLedgerRepository` and an import script.** Done 2026-10-07 as a shadow; the shadow is retired by step 8.
4. **Serve CSS and JS as files** with cache headers, and add a Content-Security-Policy to page responses. Done 2026-10-07.
5. **Add `/api/v1` resources** beside the old `PUT /api/<slug>`, one area at a time (tasks first), with JSON schemas. Done 2026-10-07.
6. **Add the event stream** and move the page and `watch_ledger` off polling. Done 2026-10-07.
7. **Make the pages static HTML** that load data from `/api/v1`; retire placeholder rendering and the HTML seed. Done 2026-10-07.
8. **Retire the old endpoints and the per-ledger JSON files** once nothing reads them. Done 2026-10-08: SQLite is the record, every hook, gate, swarm and CLI reader goes through the repository, the whole document `GET /api/<slug>` is gone and the page write route answers with a bounded acknowledgment.

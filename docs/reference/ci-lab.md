---
title: CI lab service contract
parent: Reference
nav_order: 90
---

# CI lab service contract
{: .no_toc }

The CI lab runs as two services, the scheduler and the worker. This page lists what each one
exposes and reads: its entry point, environment, ports, metric names and capacity document.
Every name lives in `scripts.ci_lab.contract`; the services and the platform tests are to
import these constants by name, so a rename fails an import instead of dropping a series. The
worker's PriorityClass is a cluster object outside that module;
[Worker scheduling priority](#worker-scheduling-priority) covers it, and
[Worker Deployment](#worker-deployment) covers the chart objects that run the worker.

## Entry points

| Command | Module form | What it does today |
|---|---|---|
| `agentihooks ci lab flakes --out FOLDER [--hours N] [--objects ROOT]` | none | Copies the flake rows the lab stored in the window into `FOLDER/lab-flakes.jsonl` for the flake budget (see [Export the lab flake rows](#export-the-lab-flake-rows)) |
| `agentihooks ci-lab-scheduler --self-test` | `python -m scripts.ci_lab scheduler --self-test` | Checks the scheduler contract offline and prints it as JSON |
| `agentihooks ci-lab-scheduler [--interval S] [--passes N]` | `python -m scripts.ci_lab scheduler [--interval S] [--passes N]` | Runs the scheduler service: reads the runtime config, serves the lease API, `/capacity` and `/grades/<sha>` on port 8800, the [control routes](#control-routes) `POST /priority`, `POST /pause`, `POST /resume` and `POST /flakes` on 8801, and `/metrics`, `/capacity` and `/grades/<sha>` on 9108, and runs one grading pass every interval (2 seconds), forever unless `--passes` is set |
| `agentihooks ci-lab-worker --self-test` | `python -m scripts.ci_lab worker --self-test` | Refuses any GitHub App variable, checks the worker contract offline and prints it as JSON |
| `agentihooks ci-lab-worker` | `python -m scripts.ci_lab worker` | Runs the worker service: builds the pod from the worker environment, leases units from the scheduler and runs each through the adapter of its kind (see [Worker executors](#worker-executors)) until SIGTERM, then lets running units drain; serves `/metrics` on 9108 from its own registry until the drain ends, and exits at start when it cannot bind 9108 |
| none | `python -m scripts.ci_lab.load_measure [--builds N]` | Reads only: runs `Scheduler.load` N times, 3 by default, against the lab's records in NATS and prints each build's processor and wall seconds, grade documents fetched and demand record bytes read, the live grade count and the grade parses as JSON (see [Load snapshot](#load-snapshot)) |

The self tests make no network, store, object store or GitHub calls. They exit 0 when the
contract holds and 1 with the reason on standard error when it does not. A self test fails when
a metric name is not a valid Prometheus name starting with `ci_lab_`, a port repeats or falls
outside 1 to 65535, or the worker environment grants `GITHUB_APP_`. `-h` prints usage. The
scheduler and the worker without `--self-test` run their services (see [Scheduler loop](#scheduler-loop)
and [Worker executors](#worker-executors)).

Both services run from the installed wheel, which ships `hooks`, `scripts` and `profiles` and no
`tests` package, so lab code imports only from those packages. The dependency manifest lives in
`scripts.dep_manifest` and the shard sizing the lab shares with the test shards in
`scripts.shard_sizing`. Three checks hold it:

| Check | Where | Red when |
|---|---|---|
| `tests/ci_lab/test_wheel_imports.py` | Pull request tests | Any module of `scripts.ci_lab`, or `scripts.ci_test_plan`, imports the `tests` package |
| `shipped-code-imports-tests` | Semgrep incident rules | New code under `scripts` or `hooks` imports the `tests` package |
| Import the lab scheduler's modules inside the swarm image | Swarm container smoke | `python -m scripts.ci_lab_smoke` in the built swarm image cannot import a module the `scripts.ci_lab` package walk finds, the executors and mutation expansion the scheduler loads at call time included, or the CI test planner |

`docker/ci-lab/smoke.sh` also runs `python -m scripts.ci_lab_smoke` inside the built CI lab image,
which imports every module the `scripts.ci_lab` package walk finds, then pytest, xdist, redis,
nats, yaml and boto3. It also runs `semgrep --version` and `helm version` on a static
unit's `PATH` with a writable temporary `HOME`, so an image without either tool is never published.
The image carries the GitHub client at the version and checksum the swarm image's `Dockerfile` pins,
and the smoke refuses an image whose `gh version` names another one: a unit has no network to fetch it.
It then starts the worker as the lab chart runs it, as user and group 1001 with
a read only root filesystem, every capability dropped and no network, on a work root owned by root
that holds a sealed tree, a locked folder and a file. The smoke fails when the worker does not reach
its first lease call, leaves a planted entry in the root or does not exit 0 on SIGTERM, each within
two minutes, so a release whose worker cannot start in the lab pod never moves the release tag.

## Run the scheduler service

`agentihooks ci-lab-scheduler` starts both HTTP listeners and the grading loop. Before starting
it, provision the lab heads bus and its scheduler and relay consumers, the bucket of the
[lab's records](#keep-the-queue-on-the-bus), the object store, and a readable shared git mirror. The scheduler also needs a writable private mirror store and
access to the repository's `dev` branch to read its runner trust list and retry policy. Startup
binds the listeners only after these clients and the scheduler have been built.
A new pod keeps the git mirrors of the pod before it when a
[cache policy](#bound-a-persistent-scheduler-cache) is set, so its first fetch brings only new
commits, and the [kept facts](#shared-stats-records) of its source files, so its first grade parses only the files that changed.
Without the mirrors the first fetch brings the whole repository, so it has
`START_FETCH_TIMEOUT_S`, 300 seconds; the fetches of the passes keep `FETCH_TIMEOUT_S`, 60 seconds.
While the start reads `dev`, a git call that still runs past its bound (30 seconds for the branch
listing) does not end it: the scheduler prints `reading <repository> again in 2s: <error>`,
waits and reads again until the remote answers. The listeners stay closed and the pod is not ready
until then. A call the remote refuses still ends the start.
A store that does not answer while the start opens it, rebuilds the verdict index or indexes the
live grades does not end the start either: the scheduler prints `starting again in 2s: <error>`
and runs that step again. It exits once the errors of one step have lasted `CI_LAB_REDIS_GRACE_S`.

The swarm image includes the locked `git` package. A different image or a host running the
installed wheel must provide `git` on `PATH`: the mirror expander invokes it during startup.
The offline `--self-test` checks the contract without starting either listener or checking these
dependencies. Run it separately from service options such as `--interval` and `--passes`.

### Runtime configuration

Mount a YAML file and set `CI_LAB_RUNTIME_CONFIG` to its path:

```yaml
classes:
  - hotfix
  - pull_request
  - queue
  - promotion
  - backfill
backfill:
  auditShare: 0.1
  moduleSweeps: false
```

The required top level fields are `classes` and `backfill`. Classes must be unique names from
the list above; `auditShare` ranges from 0 to 1 and `moduleSweeps` is a boolean. Admission uses
queue priority, available worker slots and the worker's free memory. Per class runtime measurements remain in
`ci_lab_core_seconds_total`; see [Scheduler loop](#scheduler-loop).

Memory admission: each unit carries a charge, `requirements.JOB_MEMORY` by the workflow job a static unit's first
member names, else `requirements.MEMORY` by kind (`memory_for` charges an unknown kind the largest entry). A `lint`
unit is charged 1 GiB; a `semgrep` unit is charged 1.5 GiB; the `type-gate` and `test-count` units keep the 3 GiB of
their kind. On 24 December 2026 the reports of one day held no lint process above 536 MiB, and the size check, the one
lint gate that starts a process pool, reached 681 MiB over its whole process tree on 32 processors, the count of the
largest lab node, so the lint charge leaves a margin of 343 MiB, about half the measured figure. That pool starts one
process per processor, so a node with more of them needs a new reading. A worker with the chart's 20 GiB limit,
16 GiB until 30 December 2026, lends at most 19.5 GiB. A `stats` or `mutant` unit is charged 4 GiB, 3 GiB until that
day, so that worker runs four of them at once: the 22 mutant units of one commit held 3.4 GiB at the median and 5.0
GiB at most over their whole process tree and 10 of the first 12 stats units of another held 4.0 GiB, and with up to five of
them on a worker four workers were killed for memory that day. The 254 Semgrep units read live in one hour of 26 December 2026 held
at most 1116 MiB over their whole process tree, so the Semgrep charge leaves a margin of 420 MiB, over a third of the
measured figure. The own rules scan starts about one
process per processor too, so a node with more than 32 needs a new reading. The test count held 1995 MiB at most in
about 41 units read over three hours of that day, so its 3 GiB leave a margin of 1077 MiB, about half the measured
figure as for lint. Whole worker pods, whose limit was 4096 MiB then, held at most 2958 MiB resident in the 90 minutes
to 19:26 UTC, with two Semgrep units allowed on one.

A worker fixes its budget at startup: its cgroup limit minus the larger of its current usage and `OVERHEAD`, read from
`memory.max` and `memory.current` (cgroup v2) or `memory/memory.limit_in_bytes` and `memory/memory.usage_in_bytes`
(cgroup v1). Each lease request offers `free_memory_bytes`, the budget less the charges of the units it runs, and
`memory_bytes`, the whole budget; the claim script grants a unit only while the charges of every lease the worker holds
plus the new charge fit `memory_bytes`. A unit whose worker vanished with no reason posted, as when the kernel kills it
for memory, returns to the queue with at least the largest charge in `requirements.MEMORY`; one that posted a crash reason keeps its charge. A worker that runs a unit and has less free memory than the least charge
(`requirements.LEAST`) waits up to its lease wait for a unit to end; if none ends it asks with a wait of zero, which keeps
its offer fresh without the scheduler holding a request nothing can fill. An unlimited or unreadable cgroup is a zero
budget, never host memory: that worker leases nothing and prints `ci-lab worker: memory budget is zero` once, so it must run with a memory limit, as
the chart and the image smoke's `--memory 8g` give it. Every unit report carries `peak_memory_bytes`, the largest
resident set of any one process its sandboxed runs reaped, and the scheduler publishes it per kind as
`ci_lab_unit_peak_memory_bytes`. A gate that runs processes side by side holds more than its largest one, so the report
also carries `tree_peak_memory_bytes`, the highest of readings taken every 0.1 seconds over every live process of the
unit's tree: the share each has of its resident pages, so pages that forked children share count once, plus what it once
held above them, so a peak between two readings still counts. A helper borrows its parent's memory until it starts its own
program, and that memory counts once too. A child also inherits the peak the worker process itself once held, so a
single process figure no larger than that peak is cut to the figure of the tree, when a reading of the tree exists. On 26 December 2026 the own rules scan of Semgrep ran 34
processes whose high water marks added up to 3257 MiB while [they held 1075
MiB](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51948706321). The figure can lie below the need: a
process that lives less than one reading, grows after its last one or leaves both the tree and the session is missed, and program files a
neighbour also maps count in part, so a charge needs a margin. The scheduler publishes the highest of a kind and job
since it started as `ci_lab_job_memory_high_bytes` and the units read as `ci_lab_job_memory_readings_total`: the two
figures a new charge is set from. A run whose processes hold more than `requirements.RUN_LIMIT` together, 6 GiB, is
ended at the next reading: its log says so, its code is that of a killed process, -9, and its unit ends red while the
worker and the units beside it go on. The largest honest unit of the seven days to 29 December 2026 held 2.9 GiB. That
day [one mutant that never ended](https://github.com/the-cloud-clockwork/agentihooks/runs/160924913425) grew by 2 GB a
minute, took two workers with it at their 16 GiB, one after the other, and nine units beside it had to run again. The
reading of an ended run stays in the published highest figure.

Read the worker process's own `VmRSS` and `VmHWM` in `/proc/<worker pid>/status` separately from a unit's report and
the pod's cgroup memory. On 27 December 2026 one worker process held 1603796 KiB resident with a high water mark of
1657320 KiB after about an hour, including 1584888 KiB of private dirty anonymous memory across seven threads.
Another reading 13.6 minutes later found 1602676 KiB resident and the same high water mark while units ran. Its
allocating operation remains unknown; large anonymous mappings alone do not identify it. The readings and the
existing small-unit red and green proofs are recorded in [the investigation](https://github.com/the-cloud-clockwork/agentihooks/issues/17086).
Twenty stored small static reports read live ranged from 12554240 to 298002432 bytes, but their worker identities
were unavailable: they establish individual unit figures, not twenty units from that same worker.

The worker emits JSON lines beginning `ci-lab worker memory ` at the start and end of units and allocating stages:
`bundle`, `trampolines`, `trampoline-copy`, `static-report`, `mutation-report` and `upload`, inside the wider
`executor`, `delivery` and `cleanup` intervals. Each event reads only the worker's own resident and high-water
bytes, never its children. The process identity is `worker`, `pid` and `trace_started_ns`; the last identifies
this trace instance, rather than the operating system's process start time. A report's separate `worker_process`
object carries the same identity and process readings. It does not contribute to `peak_memory_bytes` or
`tree_peak_memory_bytes`. Twenty reports with the same process identity can therefore establish the same-worker
proof without reading lease values.

Events carry a sequence, span and the other active intervals so concurrent work remains visible. A high-water
increase with overlapping units identifies candidate intervals, not a unique allocating unit. At most 64 active
intervals are printed; `active_omitted` names any truncation, which also prevents exclusive attribution. Missing
process readings stay unknown. Neither unavailable diagnostics nor a closed diagnostic stream changes the unit's
outcome. The trace contains no lease tokens, URLs, payloads, environment or exception text. A trace must name the
cause before an allocator repair is justified; adding the trace alone does not close the investigation.

A job's `lease_history` keeps every
attempt: a reaped lease records `reaped_ms`, a finished attempt returned to pending by a retry records its `outcome`,
each with `leased_ms`, `heartbeat_ms`, `expires_ms` and `worker`. A lost job's history is printed as
`ci-lab lost <job>: lease_history=<json>`.

A unit whose worker raises posts why to `POST /crash` with `job`, `token` and `reason`: the exception, any URL query
left out, and its last frames. The scheduler keeps at most 2000 characters of it for the live lease token only, `403`
for any other, and the reaped attempt carries it as `crash` in `lease_history`. The pass that reaps the lease prints
`crash of <job>: <json string>`. An attempt with no `crash` ended with no reason posted: its pod was killed, or the
scheduler did not answer.

A worker whose offline venv build missed packages adds their names to that post as `missing`, a list of strings. The
scheduler keeps the names as the job's `crash`, ends the lease at once with the outcome `unbuilt` and refuses the
[whole head](#a-head-whose-packages-the-cache-lacks).

The mounted file loader and validation command discard a legacy `budget` block before checking
the remaining fields. This lets the scheduler release precede the chart cleanup. The direct
`delivery.runtime(document)` schema accepts only the new configuration. Historical daily
counters expire through their existing TTL; the scheduler leaves them untouched.

Validate the mounted file without connecting to the service dependencies:

```bash
export CI_LAB_RUNTIME_CONFIG=/etc/ci-lab/runtime.yaml
python -m scripts.ci_lab runtime "$CI_LAB_RUNTIME_CONFIG"
```

Valid input exits 0 without output. A schema error exits 1 and names the failing field on
standard error, for example `runtime backfill: 'auditShare' is a required property`. An unreadable file
or invalid YAML also prevents startup. The service reads and validates the file once, before
creating its store, object store or bus clients; restart the service to apply a changed file.

### Environment and launch

Set the nonsecret addresses and mounted paths for your deployment, for example:

```bash
export CI_LAB_RUNTIME_CONFIG=/etc/ci-lab/runtime.yaml
export CI_LAB_URL=http://lab:8800
export CI_LAB_MINIO_ENDPOINT=http://minio:9000
export CI_LAB_MINIO_BUCKET=ci-lab
export AGENTIHOOKS_BUS=nats
export AGENTIHOOKS_BUS_URL=nats://nats:4222
export CI_LAB_GIT_MIRROR=/data/git-mirror.git
export CI_LAB_MIRROR_STORE=/data/scheduler-mirrors
export CI_LAB_REPOSITORY=https://github.com/the-cloud-clockwork/agentihooks.git

agentihooks ci-lab-scheduler
```

`CI_LAB_URL` is the address consumers can reach: the grade links and the unit report links on check runs
and pull requests take their host from it. Name an address those readers can open; a name that only the
cluster resolves gives links that open nowhere else. It is required at startup and does not change the
listener's bind address.

The deployment must also inject `CI_LAB_MINIO_ACCESS_KEY`, `CI_LAB_MINIO_SECRET_KEY`, the
scheduler's `GITHUB_APP_*` identity and any bus or repository authentication. Keep their values
in the deployment's secret mechanism. Set `CI_LAB_CONTROL_TOKEN` there when the swarm needs the
[control routes](#control-routes); without it those routes refuse requests. The
[Environment](#environment) table lists the other service settings.

The default loop runs indefinitely with a two second sleep after each pass. To run three real
grading passes with a half second sleep, then exit:

```bash
agentihooks ci-lab-scheduler --interval 0.5 --passes 3
```

`--passes 0` also runs indefinitely. A finite run starts all three listeners, consumes heads, grades
work and ticks the relay just like the service; use `--self-test` for an offline check. Each
pass prints its scheduler and relay actions to standard output. The CLI has no host or port
options: it binds all interfaces on 8800, 8801 and 9108. The chart or container network controls
which clients can reach them.

### Bound a persistent scheduler cache

The optional cache policy requires all three settings: `CI_LAB_CACHE_ROOT`,
`CI_LAB_CACHE_LIMIT_BYTES` and `CI_LAB_CACHE_POD_UID`. The root must be an existing,
absolute directory owned by the scheduler user, with no group or world write permission.
It must be empty or already owned by this policy. The limit is a positive decimal byte count;
the Pod UID comes from Kubernetes `metadata.uid`.

Run the scheduler as PID one in its private PID namespace and pass `--require-cache-policy`
when deployment storage depends on these controls. Missing or partial settings then refuse
startup. Older images reject the flag before constructing the service. With no policy settings
and no required flag, existing paths and startup behavior remain unchanged.

The policy derives `CI_LAB_GIT_MIRROR` and `CI_LAB_MIRROR_STORE` under a Pod-specific
generation in the root. An exclusive root lock protects ownership. A container restart in
the same Pod retains healthy cache data. A replacement Pod starts a fresh generation, moves the
git mirrors in the store of each earlier healthy generation into it without the `*.lock` files a
killed git left, moves the `*.facts` files of its `walks` folder unread, and removes the rest, leftover checkouts
included, of every earlier generation marked as owned. A broken line of a facts file is read again
from its source file. A linked `walks` folder or facts file is never adopted. An invalid
generation, a symlinked store or mirror, and a mirror in which git cannot read the object of every
ref, as after a pack was cut short, are never adopted. Foreign directories and symlink
targets are preserved. A force-deleted Pod's generation is reclaimed when its successor starts.
A generation is marked invalid before it is deleted and loses its owner mark last, so the next start removes
what a killed deletion left and takes nothing from it. An empty Pod folder without the mark is removed too.
A scheduler that ends on a failed local git call marks its generation invalid, so the next start has
an empty mirror. A failed `git ls-remote`, as in a GitHub outage, keeps it, and so does a failed
`git fetch` unless `git fsck --connectivity-only` then finds an object missing.

Allocated blocks are scanned every ten seconds plus scan time, without following symlinks
or counting hardlinks twice. This is an asynchronous threshold, so usage can overshoot the
limit. Excess usage or a measurement error marks the generation invalid and exits PID one
nonzero, ending all private-namespace children, including detached Git processes. The next
start resets the invalid generation before constructing cache consumers. Healthy service
exit stops the scanner before releasing ownership.

Every enabled startup also measures usage under the ownership lock before consumers start.
It resets an over-limit owned generation and refuses an unmeasurable or still-over-limit root.
This protects restart when filesystem failure prevented the invalid marker from being saved.
A prior error whose marker could not be saved cannot be distinguished from healthy data
when the next startup successfully measures usage below the limit.

Release runtime support before deploying a chart that requires the policy. An availability
rollback restores the former bounded `emptyDir` chart through Git before runtime support
is removed. The required flag makes a runtime-only rollback refuse startup.

### Verify the running service

Run these requests from a client that can reach the scheduler. Replace `lab` with its service
address and the sample sha with the full commit you want to inspect:

```bash
curl -fsS http://lab:8800/capacity \
  | jq '{slots, pull_request: .classes.pull_request}'
curl -fsS http://lab:9108/grades/0123456789abcdef0123456789abcdef01234567 \
  | jq '{head, grades}'
curl -fsS http://lab:9108/metrics \
  | grep --line-buffered -E '^ci_lab_(slots_total|slots_busy|queue_wait_seconds)'
```

`/capacity` returns the [capacity document](#capacity-document). Ports 8800 and 9108 share the
last load built from queue, lease, live grade and recent worker offer state.
Port 9108 answers `/metrics` and `/capacity` from that same snapshot, refreshed by its serve
loop, and `ci_lab_load_age_seconds` gives that load's age at each metrics port read. It answers
`/grades/<sha>` as port 8800 does.
Without recent worker
offers and leased jobs, a running scheduler can report zero total slots. Offers expire after
60 seconds, and unit estimates remain fixed at 60 seconds per slot.

The grades reply is `{"head": "<sha>", "grades": [...]}`. An ungraded commit returns 200 with
`grades: []`; an unfinished grade has a null conclusion. A short or uppercase sha returns 400
with `{"error": "a grade lookup names one full commit sha"}`. See
[Grades of a commit](#grades-of-a-commit) for open and closed grade lookup and fields.

### Scheduler startup troubleshooting

| Symptom | Check and action |
|---|---|
| Startup fails before either listener appears | Check that `CI_LAB_RUNTIME_CONFIG` names a readable YAML file and run the runtime validator; missing required environment names also prevent startup |
| The pod stays unready and its log repeats `reading <repository> again in 2s` | The remote does not answer git within the bound; check the network from the pod to the remote. A fetch that is cut starts from zero, so a whole repository that needs more than 300 seconds never arrives. The start goes on by itself once the remote answers |
| Startup fails while reading the repository | Check `git` on `PATH`, the shared mirror mount, private mirror store permissions, repository authentication and access to `dev` |
| Startup fails with a `jsonschema.ValidationError` | Dev's `delivery.yaml` breaks its schema; the retry policy read validates it. See the troubleshooting table of [Retry policy](#retry-policy) |
| Startup ends with `CI_LAB_REDIS_URL names a Redis` or `set AGENTIHOOKS_BUS=nats` | The lab keeps its queue in NATS only; see [Leave a lab Redis behind](#leave-a-lab-redis-behind) |
| Startup cannot reach a dependency | Check the bus and object store settings and bus authentication; provision the lab heads stream and consumers before starting the scheduler |
| The scheduler port is reachable but metrics are not | Route port 9108 separately and request `/metrics`; port 8800 serves the scheduler API |
| Capacity shows zero slots or an estimate differs from observed duration | Check worker lease polls and their free slot offers; the load discards stale offers and uses fixed unit estimates |
| Grades returns an empty list | Confirm the full lowercase commit sha and that the lab received and graded that head |

The [node cache DaemonSet](ci-lab-node-cache.md) prepares each CI node's bare mirror and uv
cache. Its reference covers Helm values, placement, refresh stamps, lockfile warming and
per-node verification; a Ready cache pod alone does not prove either cache is warm.

## Environment

| Name | Scheduler | Worker | Meaning |
|---|---|---|---|
| `AGENTIHOOKS_BUS*` | yes | yes | Event bus connection settings |
| `CI_LAB_MINIO_*` | yes | yes | Object store endpoint, bucket and credentials, passed by reference |
| `CI_LAB_SECRET_*` | no | yes | A secret a static unit's step reads by name: `CI_LAB_SECRET_<NAME>` is `${{ secrets.<NAME> }}`, passed by reference and given only to a step whose env reads it (see [What a gate's steps read](#what-a-gates-steps-read)) |
| `GITHUB_APP_*` | yes | never | GitHub App identity used to post check runs, send the relay's `lab-check` repository dispatches and read gate run manifest artifacts; the App needs checks write, contents write and actions read |
| `CI_LAB_REDIS_URL` | yes | no | Must be unset. Release 2.17.1581 is the last whose lab kept its queue in this Redis; a lab that still names one does not start. See [Leave a lab Redis behind](#leave-a-lab-redis-behind) |
| `CI_LAB_REDIS_GRACE_S` | yes | no | Seconds of store errors on every pass the scheduler rides out, 120 when unset or empty. A pass that a store error cuts short prints `pass N skipped on <error>` and the next pass runs on schedule; once every pass has failed for the whole window, the pass prints one line naming the grace window and the scheduler exits with code 1 so its pod restarts. A pass with no store error, one that fails only on the verdict index included, starts the window again, and a value of 0 or less ends the scheduler on its first failed pass |
| `CI_LAB_REINDEX_ON_START` | yes | no | Only the literal string `true` rebuilds missing verdict index entries from report objects before the listeners start and prints `reindexed N verdicts`; unset or any other value skips it. See [Recovery](#recovery) |
| `CI_LAB_VERDICTS_ON_BUS` | yes | no | Only the literal string `true` keeps the verdict index in two event bus buckets of its own instead of the lab's records; see [Keep the index on the bus](#keep-the-index-on-the-bus) |
| `CI_LAB_RUNTIME_CONFIG` | yes | no | Path of the mounted runtime config the scheduler validates at start before it connects anywhere; `python -m scripts.ci_lab runtime <path>` validates it separately |
| `CI_LAB_URL` | yes | no | The lab scheduler address the relay builds each relayed check run's and draft pull request's grade link from, `/grades/<sha>` on port `9108` of its host, whatever port it names; check runs link stored unit reports on port `9108` of its host |
| `CI_LAB_SCHEDULER_URL` | no | yes | Base address of the scheduler lease API |
| `CI_LAB_SLOTS` | no | yes | Number of units the worker runs at once |
| `CI_LAB_GIT_MIRROR` | yes | yes | Path of the shared git mirror the worker cuts worktrees from and the scheduler borrows objects from |
| `CI_LAB_NODE_NAME` | no | yes | Name of the node the worker runs on; it labels the worker's `ci_lab_node_mirror_age_seconds` sample, and a worker without it exports no mirror age |
| `CI_LAB_WORK_ROOT` | no | yes | Folder of the worker's private git store, its trees, venvs and unit runs and reports |
| `CI_LAB_FLAKES` | no | yes | Path of the flake ledger a test unit appends to when its retry passes |
| `CI_LAB_MUTATION_CACHE` | no | yes | Folder of the mutation stats cache, keyed by tree content |
| `CI_LAB_KILLERS` | no | yes | Path of the kill memory that orders a mutant's tests, its remembered killer first |
| `CI_LAB_MUTATION_BUDGET` | no | yes | Seconds a mutant unit may take before its mutants run side by side |
| `CI_LAB_MUTATION_CAP` | no | yes | Most mutants a mutant unit grades at once |
| `CI_LAB_MINIO_ENDPOINT`, `CI_LAB_MINIO_BUCKET`, `CI_LAB_MINIO_ACCESS_KEY`, `CI_LAB_MINIO_SECRET_KEY` | yes | no | The object store names the scheduler reads |
| `CI_LAB_MIRROR_STORE` | yes | no | Folder of the scheduler's private git stores, one per repository, that borrow the mirror's objects |
| `CI_LAB_REPOSITORY` | yes | yes | Repository URL whose dev runner trust list admits head actors; on the worker, the repository its node mirror holds, which the lab remote URL must name |
| `CI_LAB_SERVED_REPOSITORIES` | yes | no | Repository URLs the scheduler serves, separated by commas or white space; unset or empty, it serves the one repository `CI_LAB_REPOSITORY` names. Intake ignores a head of any other repository |
| `AGENTIHOOKS_LAB_REMOTE`, `AGENTIHOOKS_LAB_REMOTE_TOKEN` | yes | yes | The lab remote URL a mirror fetches a sha GitHub or the node mirror lacks from, and its token, passed by reference; unset, the mirrors fetch from GitHub and the node mirror only. On a workstation or hive the same pair gives workspaces the `lab` remote; see [Workspaces that carry the lab remote](#workspaces-that-carry-the-lab-remote) |
| `CI_LAB_IMAGE` | yes | no | Worker image name keyed into static unit keys; empty when unset. Also the image the lab wants: a worker whose pod names a floating tag and runs another digest is answered `426` on its next lease and restarts in place, see [Worker executors](#worker-executors) |
| `CI_LAB_IMAGE_FILE` | yes | no | Path of a file that holds the worker image `CI_LAB_IMAGE` otherwise names, such as a mounted config map key. The scheduler reads it at each use, so a new worker image needs no restart: the next expansion keys its units on it, the next lease call compares workers with it, and an open lease wait ends without a grant. A missing, unreadable or empty file keeps the last value read, then `CI_LAB_IMAGE`, and is logged once. Unset, `CI_LAB_IMAGE` applies as is. A `subPath` mount never receives updates, so mount the whole folder |
| `CI_LAB_CONTROL_TOKEN` | yes | no | Bearer token the [control routes](#control-routes) require, passed by reference; unset, they refuse every request. The swarm host that presses panic or merge priority holds the same variable |
| `PLAYWRIGHT_BROWSERS_PATH` | no | yes | Folder of the Chromium the worker image holds, which the image itself sets. Every unit receives it; unset, a browser test fails in its unit because it finds no Chromium, and under a mutant it skips |
| `UV_CACHE_DIR` | no | yes | The node's read only uv cache. [Head venv builds](#head-venv-builds) run offline on a writable copy of it, and no ordinary unit receives the variable; unset, builds use the network |

A worker started with any `GITHUB_APP_*` variable, or any variable with `REDIS` in its name, in its
environment refuses to start. It exits 1 and names each variable it found. Only the scheduler holds the App key.

## Ports

| Port | Service | Serves |
|---|---|---|
| `8800` | scheduler | The lease API workers call: `POST /lease`, `POST /heartbeat`, `POST /complete`, `POST /crash`, `POST /bundle`, `POST /stats-urls` and `GET /upload-url`; also [`/capacity`](#capacity-document) and [`/grades/<sha>`](#grades-of-a-commit). A control path answers `404 {"error": "not found"}` here, with or without the token |
| `8801` | scheduler | The [control routes](#control-routes) a swarm calls, `POST /priority`, `POST /pause`, `POST /resume` and `POST /flakes`, and nothing else |
| `9108` | scheduler and worker | Prometheus metrics at `/metrics`; on the scheduler also [`/capacity`](#capacity-document), [`/grades/<sha>`](#grades-of-a-commit) and the [stored unit reports](#how-a-completed-check-run-names-its-failed-and-lost-units) check runs link |

## Control routes

The control port, `8801`, serves four routes a swarm calls with `Authorization: Bearer <token>`, the token being the
scheduler's `CI_LAB_CONTROL_TOKEN`. The lease port does not serve them, so a network policy can open the control
port to hive pods while the lease port stays closed. A head is a pull request head commit or its head branch. The
state lives in the lab's records.

| Route | Body | Effect | Reply |
|---|---|---|---|
| `POST /priority` | `{"heads": [...], "class": "hotfix"}` | Marks the heads hotfix for six hours; a marked head is received in the hotfix class, with no quiet window | `{"priority": [...], "class": "hotfix", "expires_ms": <ms>}` |
| `POST /pause` | `{"class": "<class>", "except": [...]}` | Holds every waiting head of the class but the excepted ones until resume | `{"paused": "<class>", "except": [...]}` |
| `POST /resume` | none | Lifts every pause and answers the classes it held | `{"resumed": [...]}` |
| `POST /flakes` | none | Changes nothing; reads the flaky rows of the last 168 hours from the lab object store, as [the export](#export-the-lab-flake-rows) does, and answers each row's test, unit key and the UTC time its flakes object was written alone | `{"flakes": [{"test": "<test id>", "run": "<unit key>", "at": "<ISO time>"}, ...]}` |

A control route answers only `POST` on its exact path. Every refusal changes nothing:

| Request | Answer |
|---|---|
| A `GET`, or a `POST` to any other path, lease routes included | `404 {"error": "not found"}` |
| A missing or wrong bearer token, or a scheduler with `CI_LAB_CONTROL_TOKEN` unset | `401 {"error": "control token refused"}` |
| `/priority` without the class `hotfix` and a `heads` list of strings, or `/pause` without a delivery class (`hotfix`, `pull_request`, `queue`, `promotion` or `backfill`) and an `except` list of strings | `400 {"error": "bad request"}` |
| A `Content-Length` that is no number or is over 65536 bytes, on any path and before the token check | `400 {"error": "bad request"}` |

`agentihooks swarm <slug> panic on --fix <url>` marks the fix branches and the recorded fixer branches hotfix and
pauses `pull_request` except them, printing `lab paused pull request grading except <heads>`; `panic off`, and the
release of an automatic panic, resume the lab only when that swarm's panic paused it. `agentihooks swarm <slug> merge priority <url>` marks
the pull request head hotfix and records the lab's reply under `lab` in the queue journal. The swarm sends these
orders to the host of the lab address set with `agentihooks swarm <slug> set lab-url=<address>`, with the token from
`CI_LAB_CONTROL_TOKEN` on its own host. `scripts.swarm.lab_control.lab` rebuilds that address on port `8801`, dropping
any port and path it names, so one `lab-url`, whatever port it names, serves these orders, the [capacity read](#how-the-swarm-reads-it) and the [grade reads](#grades-of-a-commit). Each order times out after 3 seconds, the flake read after 60.
An object store that cannot be read ends a `/flakes` request with no answer, which the swarm reads as a lab it cannot
reach.

## Metrics

| Name | Labels | Constant |
|---|---|---|
| `ci_lab_units_queued` | `class` | `UNITS_QUEUED` |
| `ci_lab_units_running` | `class` | `UNITS_RUNNING` |
| `ci_lab_slots_total` | | `SLOTS_TOTAL` |
| `ci_lab_slots_busy` | | `SLOTS_BUSY` |
| `ci_lab_slots_wanted` | | `SLOTS_WANTED` |
| `ci_lab_queue_wait_seconds` | `class` | `QUEUE_WAIT_SECONDS` |
| `ci_lab_unit_wait_seconds_total` | `class`, `kind` | `UNIT_WAIT_SECONDS_TOTAL` |
| `ci_lab_unit_waits_total` | `class`, `kind` | `UNIT_WAITS_TOTAL` |
| `ci_lab_unit_wait_seconds_bucket` | `class`, `kind`, `le` | `UNIT_WAIT_SECONDS_BUCKET` |
| `ci_lab_unit_duration_seconds` | `kind` | `UNIT_DURATION_SECONDS` |
| `ci_lab_unit_peak_memory_bytes` | `kind` | `UNIT_PEAK_MEMORY_BYTES` |
| `ci_lab_job_memory_high_bytes` | `kind`, `job` | `JOB_MEMORY_HIGH_BYTES` |
| `ci_lab_job_memory_readings_total` | `kind`, `job` | `JOB_MEMORY_READINGS_TOTAL` |
| `ci_lab_cache_hits_total` | `cache` | `CACHE_HITS_TOTAL` |
| `ci_lab_cache_misses_total` | `cache` | `CACHE_MISSES_TOTAL` |
| `ci_lab_mirror_age_seconds` | | `MIRROR_AGE_SECONDS` |
| `ci_lab_node_mirror_age_seconds` | `node` | `NODE_MIRROR_AGE_SECONDS` |
| `ci_lab_core_seconds_total` | `class` | `CORE_SECONDS_TOTAL` |
| `ci_lab_heads_graded_total` | `class`, `conclusion` | `HEADS_GRADED_TOTAL` |
| `ci_lab_units_redelivered_total` | | `UNITS_REDELIVERED_TOTAL` |
| `ci_lab_units_lost_total` | | `UNITS_LOST_TOTAL` |
| `ci_lab_units_overdue` | `kind`, `middle`, `slow`, `limit` | `UNITS_OVERDUE` |
| `ci_lab_oldest_unit_age_seconds` | `kind`, `middle`, `slow`, `limit` | `OLDEST_UNIT_AGE_SECONDS` |
| `ci_lab_workers_ready` | | `WORKERS_READY` |
| `ci_lab_github_rate_remaining` | | `GITHUB_RATE_REMAINING` |
| `ci_lab_verdict_mismatch_total` | `gate` | `VERDICT_MISMATCH_TOTAL` |
| `ci_lab_load_age_seconds` | | `LOAD_AGE_SECONDS` |

The scheduler sets every metric its queue, lease and worker state answers, the node mirror's age,
the served load's age and the GitHub calls left, on one `scripts.ci_lab.metrics.Registry` the
`Scheduler` builds and `listen` serves on 9108:

| Metric | Set from |
|---|---|
| `ci_lab_unit_wait_seconds_total`, `ci_lab_unit_waits_total`, `ci_lab_unit_wait_seconds_bucket` | `metrics.observe_wait` on each successful first `Queue.claim`: seconds from the persisted initial enqueue time, counted by queue class and unit kind |
| `ci_lab_slots_wanted` | `scripts.ci_lab.capacity.slots_wanted`: running and pending slots of every class but backfill, so backfill never raises it |
| `ci_lab_workers_ready` | The workers that offered free slots on a lease poll within `READY_MS` |
| `ci_lab_units_overdue` | Per unit kind, the leased units whose lease started, as `Queue.claim` stores it, longer ago than the [limit of the kind](#limit-per-kind); the labels name the kind, its measured seconds and its limit; a lease claimed before the start was stored is not counted |
| `ci_lab_oldest_unit_age_seconds` | Per unit kind, the seconds since the earliest stored lease start of its leased units, under the labels of `ci_lab_units_overdue`; 0 while no unit of the kind is leased. Units that follow each other keep the overdue count above zero, but never add up to one age |
| `ci_lab_core_seconds_total` | Each finished attempt's slots times its report's `seconds`, counted once (`Queue.tally`) in the most urgent class of the live grades holding its job; an attempt whose worker uploaded no report adds nothing |
| `ci_lab_unit_duration_seconds` | The last finished attempt's report `seconds` per unit kind |
| `ci_lab_unit_peak_memory_bytes` | The last finished attempt's report `peak_memory_bytes` per unit kind: the largest resident set of any one process the unit's sandboxed runs reaped, read through `os.wait4`; a report with no positive peak sets nothing |
| `ci_lab_job_memory_high_bytes` | The highest `tree_peak_memory_bytes` a finished attempt of the kind and job reported since the scheduler started; `job` is the workflow job of a static unit and empty for every other kind |
| `ci_lab_job_memory_readings_total` | One per finished attempt whose report held a positive `tree_peak_memory_bytes` |
| `ci_lab_cache_hits_total`, `ci_lab_cache_misses_total` | `cache="verdict"`: each verdict store lookup a grade's placement makes; `cache="git"` and `cache="uv"`: the lookups a finished attempt's report carries under `caches` |
| `ci_lab_heads_graded_total` | Each grade a pass closes, by class and conclusion |
| `ci_lab_units_redelivered_total`, `ci_lab_units_lost_total` | Each expired lease a pass requeues or marks lost; both start at 0 when the scheduler is built |
| `ci_lab_mirror_age_seconds` | `metrics.observe_mirror` at each GET of `/metrics` or `/capacity` on 9108: the seconds since the epoch second in the `fetched-at` stamp under `CI_LAB_GIT_MIRROR`, never below zero; no sample while the stamp is missing or holds no whole number. The node cache writes that stamp; the scheduler's own fetch writes none |
| `ci_lab_load_age_seconds` | `metrics.observe_age` at each GET of `/metrics` or `/capacity` on 9108: the seconds since the build of the load snapshot the port serves started, never below zero; see [Capacity document](#capacity-document) |
| `ci_lab_github_rate_remaining` | `metrics.observe_rate` on every check runs answer the scheduler's `Checks` poster gets and every dispatch answer the relay's `Dispatches` poster gets, retries and refusals included: its `x-ratelimit-remaining` header when that holds a whole number; an answer without one keeps the last value |

A worker unit's report carries `caches` from `scripts.ci_lab.caches.report`: per revision it
leased, a git hit when the pod store already held the commit and a miss when `Mirror.fetch`
fetched it; per venv, a uv hit when it reused one and a miss when `venvs.venv_for` built it.
`ci_lab_verdict_mismatch_total` answers from no queue, lease or worker state: `shadow.Shadow.record`
counts each turn of a gate and head into a mismatch on the scheduler's registry.
`scheduler._shadow_observer` feeds that recorder the completed checks of the scheduler's repository,
and `scheduler.build` installs the observer only while `AGENTIHOOKS_LAB_APP` names the lab App, so a
scheduler started without that setting holds no sample of it. The counters live in the
scheduler process and start from zero when it restarts, so KEDA triggers and alerts read them
through `rate()` or `increase()`.

`METRICS` maps each name to its label names. Environment names have constants too:
`BUS_PREFIX`, `MINIO_PREFIX`, `GITHUB_APP_PREFIX`, `REDIS_URL`, `RUNTIME_CONFIG`,
`SCHEDULER_URL`, `SLOTS`, `GIT_MIRROR`, `BROWSERS` and `UV_CACHE_DIR`, with `SCHEDULER_PORT` and
`METRICS_PORT` for the ports.

[Alerts and dashboard](#alerts-and-dashboard) lists the series the scheduler sets today and the
alerts and panels that read each one.

### Observed unit queue wait

`Queue.enqueue` stores `enqueued_ms` when a fresh unit enters the queue. Duplicate enqueues and
rank changes keep it. The first successful claim records its elapsed seconds through
`metrics.observe_wait`, wired to the scheduler's registry. Failed claims, retries, old records
without an entry clock and clocks that moved backwards add no observation. A replacement of a
unit that ended without a verdict gets a fresh entry time. The observation ends at successful
lease claim, before the worker receives the grant or starts its process.

The three observed wait series are cumulative counters. Buckets are inclusive at 1, 5, 15, 30,
60, 120, 300, 600, 900, 1200, 1800 and 3600 seconds, plus `+Inf`. Labels contain queue class,
unit kind and the bucket bound only. A scrape retains claims made between scrapes; counters
reset with the scheduler process. `ci_lab_queue_wait_seconds` remains the capacity forecast.

Read a day's observed p90 by class after the series has been collected for a full day:

```promql
histogram_quantile(0.9, sum by (class, le) (increase(ci_lab_unit_wait_seconds_bucket[24h])))
```

Keep the observation count beside the percentile:

```promql
sum by (class) (increase(ci_lab_unit_waits_total[24h]))
```

Absent samples mean no measured first claim, not zero wait. Pending units have no completed
wait observation. Compare the same series before and after a capacity change; neither this
measurement nor the forecast authorizes one. Historical waits from before the entry clock
cannot be reconstructed. Lease grant lines can identify the kinds and static jobs granted,
but naming the exact longest slot holders requires contemporaneous lease records.

## Capacity document

`GET /capacity` answers with one JSON document: the lab's queue and slots at one instant and a
predicted queue wait per scheduling class. `scripts.ci_lab.capacity.document` builds it from a
`Load` snapshot, and `scripts.ci_lab.metrics.respond` serves it; a `GET /metrics` on the same
snapshot sets the queue, slot and `ci_lab_queue_wait_seconds` gauges through
`scripts.ci_lab.metrics.observe_load`. The swarm tick reads the document for the Doctor's
[lab behind](swarm-thresholds.md#lab-behind) verdict.

The scheduler service builds the snapshot with `scripts.ci_lab.scheduler.Scheduler.load` and
serves it through `scripts.ci_lab.scheduler.listen`. Ports 8800 and 9108 serve `/capacity`
from the same last snapshot a `scripts.ci_lab.metrics.Latest` holds; port 9108 also serves
`/metrics` from it. `listen` starts the first build with `Latest.start` right after it binds the
three ports, in the same daemon thread a refresh uses, and no read waits for it: until that build
finishes, `/capacity` on either port answers 503 with
`{"error": "the load snapshot is not built yet"}` and `/metrics` answers 200 with the registry
alone, so the lab series stay without samples until then. A failed first build leaves both answers
in place until the serve loop's next refresh builds again. Every capacity read after the first
build answers at once with the last finished build. Reads on port 9108 set
`ci_lab_load_age_seconds` to the seconds since that build started. Between requests that port's serve loop runs `Latest.refresh`,
which starts one background build, a daemon thread named `ci-lab-load-refresh`, once the last
build started `REFRESH_MS` (15 seconds) ago and no build runs. The serve loop checks after each
request and at least every half second, and builds run one at a time, back to back while one takes
longer than 15 seconds, so the served snapshot is at most one build plus the longer of 15 seconds
and one build, plus that half second, old. A failed build keeps the last snapshot, and the next
waits until 15 seconds have passed since the failed one started.

`Scheduler.load` builds each field from:

| Field | Built from |
|---|---|
| `pending` | Each pending queue job, in the most urgent class of the live grades holding it, estimated at `UNIT_ESTIMATE_S` (60 seconds) per slot it takes; a `stats` or `mutant` job whose most urgent such class is hotfix or pull request counts in backfill (`scheduler._load_class`), so pull request mutation units raise neither the pull request wait the claim hold reads nor `ci_lab_slots_wanted` |
| `running` | Each leased queue job, counted in the same class |
| `slots_busy` | The slots every leased job takes, whether or not a live grade holds it |
| `slots_total` | `slots_busy` plus the free slots each worker offered on its latest lease poll, no more than its free memory holds units of the least charge (`requirements.slots_for`), when that poll is at most `READY_MS` (60 seconds, twice the longest lease wait) old |
| `cache_hits`, `cache_misses` | The live grades' units the verdict store answered, and those it sent to the queue, per class |
| `frees_in` | One `UNIT_ESTIMATE_S` entry per busy slot |
| `running_slots`, `pending_slots` | The slots each leased and each pending job takes, in the class `running` and `pending` count it |
| `workers_ready` | The workers whose latest lease poll is within `READY_MS` |
| `image` | The image the scheduler's own pod runs, with its digest, read over the Kubernetes API from the pod `HOSTNAME` names, at most once a minute until it is known and never again after; the document leaves the field out while it is unknown and outside a cluster |
| `overdue` | Per unit kind, the leased jobs whose lease started longer ago than the [limit of the kind](#limit-per-kind) |
| `oldest` | Per unit kind, the seconds since the earliest stored lease start of its leased jobs (`unit_limits.oldest`) |

A worker's lease poll records the free slots its free memory can fill when the poll starts and what
its grants leave when it returns (`Queue.offer`); each load forgets the offers older than the ready window with
`Queue.prune`, one step that reads and deletes, so an offer a worker renews meanwhile stays.
A queue job no live grade holds counts toward the busy slots only. The load reads the slots
and lease start of each leased job with `Queue.slots`, HMGET in one pipeline that opens no transaction, and the slots of the pending jobs come from the queue the scheduler keeps in memory ([Keep the queue on the bus](#keep-the-queue-on-the-bus)).
Every estimate of the queue forecast is the fixed `UNIT_ESTIMATE_S`.

#### Limit per kind

`scripts.ci_lab.unit_limits.overdue` alone decides that a leased unit runs too long: past twice the seconds the
slowest twentieth of its kind starts at. The figures were read from `ci_lab_unit_duration_seconds` over the day that
ended on 26 December 2026 at 19:40 UTC. That gauge holds the last unit of a kind, so they are a sample of the day.

| Kind | Units read | Middle | Slowest twentieth from | Limit |
|---|---|---|---|---|
| `static` | 389 | 2 s | 135 s | 270 s |
| `test` | 156 | 14 s | 156 s | 312 s |
| `stats` | 52 | 51 s | 154 s | 308 s |
| `mutant` | 18 | 169 s | 317 s | 634 s |

`CILabUnitsOverdue` holds for 15 minutes and a run is stopped after `worker.UNIT_TIMEOUT_SECONDS`, 30 minutes, so a
limit must stay well under 15 minutes for a unit that hangs to be named before it is stopped.

### Load snapshot

`scripts.ci_lab.capacity.Load` is a frozen dataclass.

| Field | Default | Meaning |
|---|---|---|
| `pending` | required | Estimated seconds of each queued unit, keyed by class |
| `running` | required | Units running now, keyed by class |
| `slots_total` | required | Slots in the pool |
| `slots_busy` | required | Slots running a unit; `slots_free` is `slots_total - slots_busy`, never below zero |
| `cache_hits`, `cache_misses` | `{}` | Verdict cache lookups, keyed by class |
| `frees_in` | `()` | Seconds until each busy slot frees, one entry per busy slot; an entry at or below zero counts as a slot free now |
| `running_slots`, `pending_slots` | `{}` | Slots running and pending units take, keyed by class; `scripts.ci_lab.capacity.slots_wanted` reads them for `ci_lab_slots_wanted` |
| `workers_ready` | `0` | Workers that offered slots within the ready window |
| `overdue` | `{}` | Leased units past the limit of their kind, keyed by kind |
| `oldest` | `{}` | Seconds the oldest leased unit has run, keyed by kind |

`python -m scripts.ci_lab.load_measure [--builds N]` measures what one load build costs. It runs
`Scheduler.load` N times, 3 by default, on a scheduler over the lab's records and prints
one JSON object:

| Field | Meaning |
|---|---|
| `builds` | Load builds run |
| `grades` | Live grades, the size of the live grade set; a live run whose grade document is gone counts here and is never parsed |
| `process_seconds`, `wall_seconds` | Each build's `time.process_time` and `time.perf_counter` seconds, one entry per build |
| `parses` | Calls of the scheduler's grade parser during the builds; a build parses only live grades that have a stored document and no demand record, so it is 0 once every live grade has a record |
| `documents_fetched` | Grade documents each build read, one entry per build; only a live grade with no demand record is read from its document, on every build until a save records it, and a read that finds no document counts nothing |
| `record_bytes_read` | Demand record bytes each build read, one entry per build; the first build reads every live grade's record and later builds read only records whose revision moved |
| `leaves_out` | What the figures leave out: the offer prune round trip of each build |

The command reads only. A load prunes stale worker offers through the queue's prune script, its one write, so the
measured scheduler's queue keeps every offer; the offers read keeps only offers made inside the ready window, so
each build returns the load the scheduler builds, and the figures leave out that one prune round trip per build.
Every build reads the whole pending and leased queues, the live grade set and the whole grade revisions hash. A
build keeps each live grade's demand contribution while its stored revision equals the revision kept with it; for
every other live grade it reads the demand record with one `HMGET` per grade in one pipeline that opens no
transaction, and keeps the contribution under the revision the record carries. A live grade with no demand record,
saved by a release before demand records, is read from its grade document and parsed on every build until a save
records it; a live grade with neither counts nowhere. No build reads or hashes a grade document that has a record.
The first build runs on a cold demand cache and reads every live grade's record; builds after the first run on the
warm demand cache, so the first `process_seconds` and `wall_seconds` entries are the cold cost and later entries
the warm cost.
To measure the live scheduler, run it in the scheduler pod, which carries the lab's NATS login, with few builds,
since it shares the pod's memory limit:

```bash
kubectl -n ci-lab exec deploy/ci-lab-scheduler -- python -m scripts.ci_lab.load_measure --builds 3
```

### Document fields

A pool of two slots, both busy with merge queue units that free in 300 and 60 seconds, with two
pull request units of 120 and 60 seconds queued:

```json
{
  "classes": {
    "hotfix": {"pending": 0, "running": 0, "predicted_wait_s": 0.0, "verdict_cache_hit_ratio": null},
    "pull_request": {"pending": 2, "running": 0, "predicted_wait_s": 240.0, "verdict_cache_hit_ratio": null},
    "queue": {"pending": 0, "running": 2, "predicted_wait_s": 0.0, "verdict_cache_hit_ratio": null},
    "promotion": {"pending": 0, "running": 0, "predicted_wait_s": 0.0, "verdict_cache_hit_ratio": null},
    "backfill": {"pending": 0, "running": 0, "predicted_wait_s": 0.0, "verdict_cache_hit_ratio": null}
  },
  "slots": {"total": 2, "busy": 2, "free": 0},
  "utilisation": 1.0
}
```

| Field | Meaning |
|---|---|
| `classes` | One entry for every class in `scripts.ci_lab.delivery.CLASSES`, in the order `hotfix`, `pull_request`, `queue`, `promotion`, `backfill` |
| `classes.<class>.pending` | Queued units of the class |
| `classes.<class>.running` | Running units of the class |
| `classes.<class>.predicted_wait_s` | Seconds until the class's queued work drains; `0.0` with nothing queued, `null` when no slot is free and `frees_in` is empty |
| `classes.<class>.verdict_cache_hit_ratio` | Verdict cache hits over lookups; `null` with no lookups |
| `slots` | `total`, `busy` and `free` slots |
| `utilisation` | Busy slots over total slots, at most `1.0`; `0.0` for a pool with no slots |

### Predicted wait

`scripts.ci_lab.capacity.predicted_wait(estimates, free_slots, frees_in)` computes each class's
`predicted_wait_s`:

1. `work` is the sum of the class's pending estimates. With no work the wait is `0.0`.
2. Each free slot starts at 0 seconds and each busy slot at its `frees_in` entry, raised to 0
   when negative. The start times are sorted, earliest first.
3. With the `k` earliest slots working, the work drains at `(work + their k start times) / k`.
   The wait is the least of these over every `k` from one to the number of slots.
4. With no start time at all, no free slot and an empty `frees_in`, the wait is `null`.

The rule shares a class's queued seconds across the slots as one body of work, so it predicts
when that queue drains, not when a given unit starts: one 45 second unit on two slots freeing
in 10 and 20 seconds predicts 37.5 seconds. Each class is predicted against the whole pool on
its own; a queued hotfix does not add to the pull request wait.

| Pending seconds | Free slots | `frees_in` | Wait | How |
|---|---|---|---|---|
| 120, 60 | 0 | 300, 60 | 240 | The slot free at 60 takes all 180 seconds; adding the slot at 300 gives (180 + 360) / 2 = 270, a longer wait |
| 60 | 0 | 300, 100 | 160 | The slot free at 100 alone: 100 + 60 |
| 600 | 0 | 300, 100 | 500 | Both slots share the work: (600 + 100 + 300) / 2 |
| 90 | 1 | 30 | 60 | The free slot and the slot free at 30: (90 + 0 + 30) / 2 |
| 50, 50 | 0 | 40, -30 | 70 | The overdue unit's slot counts as free now: (100 + 0 + 40) / 2 |
| none | 0 | 100 | 0 | Nothing queued |
| 10 | 0 | none | `null` | A full pool with no free time known |

### A wait the lab cannot predict

| Surface | A `null` wait shows as |
|---|---|
| `GET /capacity` | `"predicted_wait_s": null` |
| `ci_lab_queue_wait_seconds{class="<class>"}` | `+Inf` |
| The swarm's `lab_capacity` ClickHouse row | `-1.0` |
| The ledger page Lab stat | `no free slot` beside the class |
| The Doctor's lab behind verdict | 0 minutes, so it never fires |

### How the swarm reads it

Point a swarm at the scheduler with its `lab-url` setting, an `http` or `https` address with a
host and no credentials:

```bash
agentihooks swarm example-swarm set lab-url=http://lab:8800
```

Each tick pass, `scripts.swarm.lab_capacity.capture` reads `/capacity` on the metrics port, `9108`, of the
host `lab-url` names, dropping any port and path it names, with a three second timeout. A network policy
can therefore keep the lease port, `8800`, closed to the swarm. It stores the swarm's lab block in
Redis as `url`, `at`, `capacity`, `error` and
`error_at`, and ships one `lab_capacity` row per class. A failed read keeps the last capacity
and records the error; a changed `lab-url` drops the capacity read from the old address. The
Doctor reads `capacity.classes.pull_request.predicted_wait_s` from that block while it is
at most ten minutes old.

### A lab that runs an old build

When the document names the scheduler's `image`, `capture` also stores a `build` in the lab block: `running`, the
image; `published`, the digest the registry gives the tag that image names, or `lab` when the image is pinned by
digest alone, or the running digest when both hold the same images, since the `lab` tag carries notes of its own that
change its digest; `read_at`, when the registry was asked, at most once in five minutes; and `since`, when the running
build was first seen to be no longer the published one, `0` while they are level. A lab that rolls to another build
starts `since` anew. A registry that does not answer keeps the last digest, and a reading without an `image` keeps
the last `build`.

The swarm status holds one `lab build behind` finding while `since` is more than one hour ago and the lab reading
is at most ten minutes old. The lab follows its own published `lab` tag, which advances only to a build with green
short checks; development moving ahead while that tag stays level causes no finding. Once the lab tag moves, a
scheduler that remains on the old build is found after an hour. It clears by itself once the lab runs the published
build. A rise reaches the master seat's inbox like every other health finding and goes to no alert topic. Read the
scheduler's Argo CD Application when it stands: a sync that hangs keeps the old image.

```bash
agentihooks swarm example-swarm status --json | jq '.lab.build'
```

The feature map entry `lab-build-behind` lists the regression tests.

### Verify

The capacity document needs no service to check: build a snapshot and print the pull request
class.

```bash
python -c 'import json; from scripts.ci_lab.capacity import Load, document; print(json.dumps(document(Load(pending={"pull_request": (120.0, 60.0)}, running={"queue": 2}, slots_total=2, slots_busy=2, frees_in=(300.0, 60.0)))["classes"]["pull_request"]))'
```

```json
{"pending": 2, "running": 0, "predicted_wait_s": 240.0, "verdict_cache_hit_ratio": null}
```

Read what a swarm last captured:

```bash
agentihooks swarm example-swarm status --json \
  | jq '.lab | {at, error, slots: .capacity.slots, pull_request: .capacity.classes.pull_request}'
```

The feature map entry `lab-full-pool-wait` lists the regression tests: the drain rule, the full
pool document, the queue wait gauge and the swarm reading the claim hold reads.

### Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| A full lab reads `null`, `+Inf` or `no free slot` and never holds claims | The snapshot carries no `frees_in` | Fill one entry per busy slot with the seconds until the unit on it ends |
| The predicted wait is shorter than the longest queued unit | The rule shares queued seconds across slots | Expected; read it as when the class's queue drains |
| `predicted_wait_s` is `0.0` while every slot is busy | Nothing of that class is queued | Expected; only queued work of the class adds wait |
| A long hotfix queue leaves the pull request wait unchanged | Each class is predicted on its own | Expected; read each class's wait |
| The lab block shows an `error` and an old `at` | The last read failed and the last capacity was kept | Check `lab-url` and that the scheduler's port `9108` answers `/capacity` from the swarm's controller; a reading older than ten minutes never holds a claim |

## Alerts and dashboard

11 Prometheus alerts and a row of lab panels in Grafana watch the lab. They read the lab
[metrics](#metrics) from the scheduler's metrics port, `9108`, and the kube-state-metrics and
cAdvisor series of the `ci-lab` namespace. Both live in the deployment repository, where they
first landed in its pull request 1825 on 18 November 2026. Every alert is a `warning` and reaches the
ntfy warning topic through the cluster's existing Alertmanager.

The alert `CILabVerdictMismatch` shares its name with the [reuse audit](#reuse-audit)'s exception.
The alert reads `ci_lab_verdict_mismatch_total`, which the [shadow comparison](#shadow-comparison)
counts. The exception is raised in Python by `scripts.ci_lab.audit` and never reaches Prometheus.

### Where they live and how they deploy

| File in the deployment repository | What it holds | How it reaches its target |
|---|---|---|
| `k8s/manifests/ops/ci-lab-prometheusrule.yaml` | The PrometheusRule `ci-lab`: one group, `ci-lab`, evaluated every 60 seconds, labelled `release: kube-prometheus-stack` | The `ops-config` Argo CD Application syncs `k8s/manifests/ops` recursively from `dev`, with automated prune and self heal. The `kube-prometheus-stack` Prometheus sets no rule selector, so the chart default loads every PrometheusRule labelled with its release name, as it does the `ci-delivery` rule file beside this one |
| `stacks/observability/provisioning/dashboards/CI/ci-delivery.json` | The CI Performance dashboard, uid `ci-delivery`, whose `CI lab` row holds the [lab panels](#lab-panels) | A push to `dev` under `stacks/` runs the `build-and-deploy.yml` workflow, which deploys the observability compose stack. Grafana mounts `provisioning/` read only. Its file provider sets `foldersFromFilesStructure: true`, so the dashboard lands in the `CI` folder |
| `tests/prometheus/ci-lab.test.yml` | promtool cases: each alert fires on one input and stays silent on at least one other | The `Prometheus rule tests (promtool)` job of the CI Validate workflow |
| `tests/unit/ci_lab/test_observability.py` | Pins every alert name, their two labels, a non-empty summary and description on each, each promtool case's labels and description against its rule, the ntfy route of each, the `absent()` guard, a firing and a silent promtool case per alert, the metric names against a copy of the lab contract, and the lab row of the CI Performance dashboard | The `Python tests (pytest)` job of the CI Validate workflow |

Both reach their targets on merge into `dev`, with no promotion step. Self heal reverts a hand
edit of the live PrometheusRule, so change the file by pull request.

### Routing

Every rule carries the labels `severity: warning` and `component: ci-lab`. The Alertmanager
configuration sits in the values of the `kube-prometheus-stack` Argo CD Application,
`k8s/argocd/apps/kube-prometheus-stack.yaml`. The parts a lab alert passes through:

```yaml
route:
  receiver: ntfy-alerts
  group_by: [namespace, alertname]
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 6h
  routes:
    - receiver: ntfy-critical
      matchers: ['severity = critical']
      continue: false
    - receiver: ntfy-alerts
      matchers: ['severity =~ "warning|info"']
      repeat_interval: 6h
inhibit_rules:
  - source_matchers: ['severity = critical']
    target_matchers: ['severity = warning']
    equal: [namespace, alertname]
```

- `ntfy-alerts` is a webhook receiver that posts to the ntfy warning topic with its alerts
  template. `ntfy-critical` posts to the critical topic at urgent priority.
- The first notice of a group leaves 30 seconds after its first alert, a change to the group
  leaves after 5 minutes, and a group that keeps firing repeats every 6 hours.
- No lab expression keeps a `namespace` label, so the firing series of one alert, such as two
  classes of `CILabQueueWaitHigh`, share one notification.
- No lab alert is `critical`, so the inhibit rule silences none of them. Moving one to the
  critical topic changes its `severity` label, and the unit test that pins `warning` with it.

### The alerts

The adjacent [alert inventory](ci-lab-alerts.json) lists the deployed names. The documentation
check requires both this table and the expression declarations below to match that list.

| Alert | Fires when | Holds for | One alert per | First check |
|---|---|---|---|---|
| `CILabQueueWaitHigh` | The predicted wait of the hotfix or queue class is over 1200 seconds, the 20 minute default past which the Doctor's [lab behind](swarm-thresholds.md#lab-behind) verdict fires. A [wait the lab cannot predict](#a-wait-the-lab-cannot-predict) reads `+Inf` and fires it too, while the Doctor reads that wait as 0. Pull requests, promotion and backfill never fire it | 10 minutes | class | Slots busy against slots total, and whether the worker pool sits at its maximum |
| `CILabWorkersPending` | At least one `ci-lab-worker-*` pod in `ci-lab` is Pending | 15 minutes | the pool | The worker's `FailedScheduling` notes, and whether a node of the home lab CI pool has room for its requests. A pending worker never preempts another pod, see [Worker scheduling priority](#worker-scheduling-priority) |
| `CILabPullRequestBlockedByCap` | Pull request units are queued, every slot is busy, and any HorizontalPodAutoscaler in `ci-lab`, in the deployed chart the one KEDA builds from the [worker ScaledObject](#packing), wants at least its maximum replicas. An autoscaler at its maximum in another namespace does not count | 10 minutes | the pool; its value is the queued pull request units | The worker maximum, `elasticity.ceilingWorkers`; raising it is the operator's elasticity budget |
| `CILabSchedulerBlind` | Prometheus holds no `ci_lab_slots_wanted` series while the `ci-lab-scheduler` Deployment asks for at least one replica. A scheduler scaled to zero, or no Deployment, keeps it silent | 10 minutes | the scheduler | The scheduler's scrape target and port `9108`; the worker ScaledObject sizes the worker pool from this gauge and holds the current workers, never fewer than `elasticity.floorWorkers`, while it is missing |
| `CILabCacheMissRatioHigh` | The git or uv node cache missed more than half its lookups over 30 minutes, with at least 10 misses. A cache with misses and no hit series counts its hits as 0. The verdict cache never fires it | 15 minutes | cache | The node cache DaemonSet on the CI nodes and the age of its git mirror |
| `CILabScaleFlapping` | Over the last hour, sampled every 5 minutes, the worker Deployment's replicas rose against 5 minutes earlier in at least 4 samples and fell in at least 4. One ramp up and down again does not fire it | no hold | the pool; its value is the rising samples | Lengthen the scale down stabilisation window of the worker ScaledObject, `elasticity.scaleDownWindowSeconds`. The alert's own text names the cloud autoscaler, which manages none of the workers' nodes |
| `CILabUnitsOverdue` | The oldest leased unit of a kind is over 600 seconds old and at least one unit of that kind has run past the [limit of its kind](#limit-per-kind) | no hold | kind, with its measured seconds and its limit; its value is the oldest unit's age in seconds | The worker holding the lease; an expired lease requeues the unit once and loses it on the second expiry, see [Retry policy](#retry-policy) |
| `CILabUnitsLost` | `ci_lab_units_lost_total` rose in the last hour, or its series first appeared in that hour above 0 | no hold | the lab | The `reaped <job> lost` lines of the scheduler log, then the workers that held those jobs for evictions, memory kills and node loss; see [Retry policy](#retry-policy). It clears an hour after the last lost unit |
| `CILabVerdictMismatch` | A gate's shadow mismatch counter rose in the last hour, or its series first appeared in that hour above 0 | no hold | gate | The mismatch rows of the [shadow report](#report), before the lab grades that gate for merges. It clears an hour after the gate's last new mismatch |
| `CILabWorkerRestartLoop` | A worker container's restart count exceeds its minimum over the last 30 minutes by more than 3 | 5 minutes | worker container | Compare its image ID with the scheduler's `CI_LAB_IMAGE`, then read the previous container log for startup failures or memory kills |
| `CILabWorkerStaleImage` | A worker image ID is absent from every node cache warm container | 45 minutes | image ID; its value is the worker containers using that image | Check the scheduler's access to the Kubernetes API, its Role's permission to get pods and the answer to worker lease calls; a stale worker receives 426 only when the scheduler can read its pod |

The rule expressions, without labels and annotations:

```yaml
- alert: CILabQueueWaitHigh
  expr: max by (class) (ci_lab_queue_wait_seconds{class=~"hotfix|queue"}) > 1200
  for: 10m
- alert: CILabWorkersPending
  expr: sum(kube_pod_status_phase{namespace="ci-lab", pod=~"ci-lab-worker-.+", phase="Pending"}) > 0
  for: 15m
- alert: CILabPullRequestBlockedByCap
  expr: >-
    sum(ci_lab_units_queued{class="pull_request"}) > 0
    and on () sum(ci_lab_slots_busy) >= sum(ci_lab_slots_total)
    and on () max(kube_horizontalpodautoscaler_status_desired_replicas{namespace="ci-lab"})
    >= max(kube_horizontalpodautoscaler_spec_max_replicas{namespace="ci-lab"})
  for: 10m
- alert: CILabSchedulerBlind
  expr: >-
    absent(ci_lab_slots_wanted)
    and on () sum(kube_deployment_spec_replicas{namespace="ci-lab", deployment="ci-lab-scheduler"}) > 0
  for: 10m
- alert: CILabCacheMissRatioHigh
  expr: >-
    sum by (cache) (increase(ci_lab_cache_misses_total{cache=~"git|uv"}[30m]))
    / (
    sum by (cache) (increase(ci_lab_cache_misses_total{cache=~"git|uv"}[30m]))
    + (
    sum by (cache) (increase(ci_lab_cache_hits_total{cache=~"git|uv"}[30m]))
    or 0 * sum by (cache) (increase(ci_lab_cache_misses_total{cache=~"git|uv"}[30m]))
    )
    ) > 0.5
    and on (cache) sum by (cache) (increase(ci_lab_cache_misses_total{cache=~"git|uv"}[30m])) >= 10
  for: 15m
- alert: CILabScaleFlapping
  expr: >-
    count_over_time((max(kube_deployment_spec_replicas{namespace="ci-lab", deployment="ci-lab-worker"})
    - max(kube_deployment_spec_replicas{namespace="ci-lab", deployment="ci-lab-worker"} offset 5m) > 0)[1h:5m]) >= 4
    and on ()
    count_over_time((max(kube_deployment_spec_replicas{namespace="ci-lab", deployment="ci-lab-worker"})
    - max(kube_deployment_spec_replicas{namespace="ci-lab", deployment="ci-lab-worker"} offset 5m) < 0)[1h:5m]) >= 4
- alert: CILabUnitsOverdue
  expr: >-
    max by (kind, middle, slow, limit) (ci_lab_oldest_unit_age_seconds) > 600
    and max by (kind, middle, slow, limit) (ci_lab_units_overdue) > 0
- alert: CILabUnitsLost
  expr: >-
    sum(increase(ci_lab_units_lost_total[1h])) > 0
    or sum(ci_lab_units_lost_total unless last_over_time(ci_lab_units_lost_total[15m] offset 1h)) > 0
- alert: CILabVerdictMismatch
  expr: >-
    sum by (gate) (increase(ci_lab_verdict_mismatch_total[1h])) > 0
    or sum by (gate) (ci_lab_verdict_mismatch_total unless ci_lab_verdict_mismatch_total offset 1h) > 0
- alert: CILabWorkerRestartLoop
  expr: >-
    kube_pod_container_status_restarts_total{namespace="ci-lab", container="worker"}
    - min_over_time(kube_pod_container_status_restarts_total{namespace="ci-lab", container="worker"}[30m]) > 3
  for: 5m
- alert: CILabWorkerStaleImage
  expr: >-
    count by (image_id) (kube_pod_container_info{namespace="ci-lab", container="worker"})
    unless on (image_id)
    count by (image_id) (kube_pod_container_info{namespace="ci-lab", container="warm"})
  for: 45m
```

Each rule also carries a `summary` and a `description` annotation, and the promtool cases compare
both exactly. A firing `CILabPullRequestBlockedByCap` with four queued pull request units reads:

```text
summary: 4 pull request units wait while every lab slot is busy and the worker pool is at its cap
description: The lab cannot add workers for pull request heads because the KEDA worker pool sits
  at its maximum replicas, elasticity.ceilingWorkers, the lab's share of the CI pool. The share and
  the floor are the operator's elasticity budget.
```

### Lab series the rules read

The scheduler sets every lab series but one. The worker serves `/metrics` on 9108 through
`metrics.serve_registry` from a registry of its own whose only observer, run before each answer of
`/metrics`, sets `ci_lab_node_mirror_age_seconds` when the pod names its node in
`CI_LAB_NODE_NAME`: `metrics.observe_mirror` with that node name, at the scrape's wall clock, from
the `fetched-at` stamp under its `CI_LAB_GIT_MIRROR`, never below zero, with no sample while the
stamp is missing or holds no whole number. Its exposition holds the `HELP` and `TYPE` lines and at
most that sample, so a worker scrape target never doubles the scheduler's series, which already
count every unit from its report. Every worker on one node reports that node's mirror, so read the
series with `max by (node)`; a node that runs no worker has no series. `scripts.ci_lab.scheduler.listen`
serves the `Scheduler`'s own `metrics.Registry` on the metrics port, so one exposition carries the
gauges each scrape sets and the counters the scheduler's passes keep. Every `GET /metrics` sets
these through `metrics.observe_load` from the last load snapshot the port holds, which its serve
loop rebuilds on its own cadence (see [Capacity document](#capacity-document)):

- `ci_lab_units_queued`, `ci_lab_units_running` and
  `ci_lab_queue_wait_seconds`, once for each of the five classes
- `ci_lab_slots_total`, `ci_lab_slots_busy` and `ci_lab_slots_wanted`
- `ci_lab_workers_ready`, `ci_lab_units_overdue` and `ci_lab_oldest_unit_age_seconds`

These gauges hold a sample from the first scrape of a running scheduler.
`ci_lab_units_redelivered_total` and `ci_lab_units_lost_total` start at 0 when the scheduler is
built, so the first loss after a restart rises from a stored zero. Every other series has none
until the scheduler first sets or counts it: the registry writes only the `HELP` and `TYPE`
lines of a metric with no sample, so Prometheus stores no series for it until then.
[Metrics](#metrics) gives what each value counts.

| Series | Read by | Set by |
|---|---|---|
| `ci_lab_slots_wanted` | `CILabSchedulerBlind`, Lab slots asked for, Lab capacity now, the worker ScaledObject | `metrics.observe_load`, from `scripts.ci_lab.capacity.slots_wanted` of the served load snapshot on every scrape after the scheduler's first build finishes, so it lags the queue by that snapshot's age and `CILabSchedulerBlind` fires only while Prometheus scrapes no running scheduler; a stale series never fires it, and `ci_lab_load_age_seconds` shows a refresh that stopped |
| `ci_lab_units_overdue` | `CILabUnitsOverdue` | `metrics.observe_load`, on every scrape |
| `ci_lab_oldest_unit_age_seconds` | `CILabUnitsOverdue` | `metrics.observe_load`, on every scrape |
| `ci_lab_workers_ready` | Lab capacity now, as `Workers ready (heartbeat)` | `metrics.observe_load`, on every scrape |
| `ci_lab_core_seconds_total` | Lab totals | `metrics.observe_unit`, which `Scheduler._finished` calls once for each finished attempt whose worker uploaded a report |
| `ci_lab_heads_graded_total` | Commits graded by the lab per day, Lab totals | `Scheduler._advance`, once for each grade it closes |
| `ci_lab_cache_hits_total`, `ci_lab_cache_misses_total` | `CILabCacheMissRatioHigh`, Lab cache hits | `Scheduler._place` counts the `verdict` cache and `metrics.observe_unit` counts the `git` and `uv` lookups a unit report carries |
| `ci_lab_unit_duration_seconds` | Lab unit time per day | `metrics.observe_unit`, from the report's `seconds` |
| `ci_lab_units_redelivered_total`, `ci_lab_units_lost_total` | `CILabUnitsLost` reads the lost count; Lab totals and the [Worker loss drill](#worker-loss-drill) read both | `Scheduler._reap`, one for each expired lease it requeues or marks lost, from 0 at the scheduler's start |
| `ci_lab_verdict_mismatch_total` | `CILabVerdictMismatch` | `shadow.Shadow.record`, on the scheduler's registry once `AGENTIHOOKS_LAB_APP` names the lab App, each time a gate and head turn into a mismatch |
| `ci_lab_mirror_age_seconds` | No alert or panel | `metrics.observe_mirror`, on every scheduler scrape, from its local mirror's `fetched-at` stamp. A missing or invalid stamp removes the sample |
| `ci_lab_node_mirror_age_seconds` | No alert or panel | `metrics.observe_mirror` with the worker's `CI_LAB_NODE_NAME`, on every worker scrape, from the node mirror's `fetched-at` stamp. A missing or invalid stamp removes the sample; a worker without a node name sets none |
| `ci_lab_load_age_seconds` | No alert or panel | `metrics.observe_age`, on every scheduler scrape, from the start of the build of the load snapshot the port serves |
| `ci_lab_github_rate_remaining` | No alert or panel | `metrics.observe_rate`, called by `Checks._request` with each check runs response and `Dispatches._request` with each dispatch response. A valid `x-ratelimit-remaining` header sets the sample; a missing or invalid header leaves the previous sample unchanged |

The kube-state-metrics series need the lab chart's objects in the `ci-lab` namespace: the
`ci-lab-scheduler` and `ci-lab-worker` Deployments, the worker pods, and the KEDA ScaledObject
with the HorizontalPodAutoscaler KEDA builds from it. Prometheus reaches port `9108` only through
a ServiceMonitor for the scheduler. The deployment repository's chart ships all of them: the
scheduler Deployment since its pull request 1818, the worker Deployment since 1826, the
ScaledObject since 1834 and the scheduler's ServiceMonitor since 1841.

### Lab panels

The lab has no dashboard of its own. Pull request 3155 of the deployment repository, merged on
25 December 2026, removed the CI Lab dashboard with its node cap, its node count and its spend
estimate. The row `CI lab: the grader that checks commits from cached results` of the CI Performance
dashboard, uid `ci-delivery`, holds the lab's panels now. Open it at `<Grafana root URL>/d/ci-delivery`,
where the root URL is the `GRAFANA_ROOT_URL` of the observability stack.

No panel or dashboard variable holds a node cap. The bound on the workers is
`elasticity.ceilingWorkers`, 8, in the lab chart, see [Packing](#packing).

| Panel | Shows |
|---|---|
| Lab queue wait per day, by class | The predicted wait per class, drawn up to 12 hours, with the hours that had an estimate and the hours with queued units and no slot |
| Lab slots busy and offered, daily average | `ci_lab_slots_busy` and `ci_lab_slots_total` |
| Lab slots asked for, per slot offered | `ci_lab_slots_wanted` over `ci_lab_slots_total` |
| Lab work waiting per day, by class | `ci_lab_units_queued` per class |
| Commits graded by the lab per day | The rise of `ci_lab_heads_graded_total` per conclusion |
| Lab unit time per day, by kind | `ci_lab_unit_duration_seconds` per kind, in minutes |
| Lab cache hits, share of lookups | Hits over lookups per cache in the time range |
| Lab totals | Commits graded, core hours per verdict, and units lost or redelivered per verdict |
| Lab capacity now | The worker Deployment's desired and ready replicas, the scheduler's heartbeat count, and the slots busy, offered and asked for |
| Lab worker CPU use against its request, daily average | The CPU rate of the worker containers over their CPU requests |

Two more lab panels sit in the dashboard's reliability row, `Lab verdicts that disagreed with GitHub
Actions, share per day` and `Lab and Actions disagreements by gate, in the time range`. They read
the ClickHouse table `swarm.lab_shadow`, not Prometheus.

### Change a threshold or a panel

Every change is a pull request into the deployment repository's `dev`.

- **A threshold, hold or class list.** Edit the rule and the promtool cases that pin it in the
  same pull request. A case whose `exp_alerts` no longer match fails the promtool job, annotations
  included.
- **A panel.** The dashboard JSON is generated. Edit its Python spec under `scripts/dashboards` of
  the deployment repository, run `python3 scripts/dashboards/build.py` and commit both.

### Use it

Run the promtool cases as the CI job does, from a deployment repository checkout with Docker:

```bash
work="$(mktemp -d)"
cp tests/prometheus/ci-lab.test.yml "$work/"
python3 - "$work" <<'PY'
import pathlib, sys, yaml
out = pathlib.Path(sys.argv[1])
rule = yaml.safe_load(pathlib.Path("k8s/manifests/ops/ci-lab-prometheusrule.yaml").read_text())
(out / "ci-lab.rules.yml").write_text(yaml.safe_dump({"groups": rule["spec"]["groups"]}))
PY
docker run --rm -v "$work:/w" -w /w --entrypoint promtool prom/prometheus:v3.4.1 test rules ci-lab.test.yml
```

The test file names `ci-lab.rules.yml`, so the rule groups are written there first. promtool
prints `SUCCESS` for the file, or `FAILED:` with each case that missed and the alerts it got.

List the series every scrape of the scheduler's metrics port sets, with no service, from an
agentihooks checkout:

```bash
python -c 'from scripts.ci_lab import metrics; from scripts.ci_lab.capacity import Load; r = metrics.Registry(); metrics.observe_load(r, Load(pending={"pull_request": (120.0,)}, running={"queue": 1}, slots_total=4, slots_busy=1, frees_in=(60.0,))); print(sorted({line.split("{")[0].split(" ")[0] for line in r.render().splitlines() if not line.startswith("#")}))'
```

```text
['ci_lab_oldest_unit_age_seconds', 'ci_lab_queue_wait_seconds', 'ci_lab_slots_busy', 'ci_lab_slots_total', 'ci_lab_slots_wanted', 'ci_lab_units_overdue', 'ci_lab_units_queued', 'ci_lab_units_running', 'ci_lab_workers_ready']
```

### Verify

The rule object, then the group as Prometheus loaded it:

```bash
kubectl get prometheusrule -A --field-selector metadata.name=ci-lab
curl -fsS "$PROMETHEUS_URL/api/v1/rules?type=alert" \
  | jq -r '.data.groups[] | select(.name == "ci-lab") | .rules[] | "\(.name) \(.health) \(.state)"'
```

One line answers per alert, each `ok` with its state: `inactive`, `pending` or `firing`.
A missing group means the rule did not load.

The lab alerts Alertmanager holds now:

```bash
curl -fsS "$ALERTMANAGER_URL/api/v2/alerts?filter=component%3D%22ci-lab%22" \
  | jq -r '.[] | "\(.labels.alertname) \(.labels.class // .labels.cache // .labels.gate // "-") \(.status.state)"'
```

The dashboard, with a Grafana service account token:

```bash
curl -fsS -H "Authorization: Bearer $GRAFANA_TOKEN" "$GRAFANA_ROOT_URL/api/dashboards/uid/ci-delivery" \
  | jq '{title: .dashboard.title, folder: .meta.folderTitle, provisioned: .meta.provisioned}'
```

```json
{"title": "CI Performance", "folder": "CI", "provisioned": true}
```

For pull request 1825, the deployment repository's Actions run 44258703320 passed the promtool job
on both rule test files, and its `build-and-deploy.yml` run 44263157474 on the merge commit
deployed the observability stack.

### Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| `kubectl get prometheusrule` lists no `ci-lab` | `ops-config` has not synced the merge, or its sync failed | `kubectl -n argocd get application ops-config -o jsonpath='{.status.sync.status} {.status.sync.revision}{"\n"}'`; the revision must be a `dev` commit holding the rule file |
| The object exists but the rules API has no `ci-lab` group | The `release: kube-prometheus-stack` label is missing or changed, so the Prometheus rule selector skips the object | Restore the label; the deployment repository's observability test pins it |
| Every lab alert stays inactive and the lab panels read No data | Prometheus holds no lab series: the lab chart's objects and the scheduler's ServiceMonitor are not in the cluster | `count by (__name__) ({__name__=~"ci_lab_.+"})` in Prometheus lists the lab series it holds |
| `CILabSchedulerBlind` fires 10 minutes after a `ci-lab-scheduler` replica exists | Prometheus scrapes no running scheduler: its target is down, or no ServiceMonitor selects its metrics port. A running scheduler sets `ci_lab_slots_wanted` on every scrape | `up` for the scheduler target; with no target, check the scheduler's ServiceMonitor. `curl -fsS http://<scheduler>:9108/metrics \| grep '^ci_lab_slots_wanted'` prints one sample from a running scheduler |
| `CILabVerdictMismatch` keeps firing after the gate agrees again | It looks back one hour | Expected; it clears an hour after the last new mismatch of that gate |
| The promtool job fails after an annotation edit | promtool compares `summary` and `description` exactly | Update the case's `exp_annotations` in the same pull request |
| A firing lab alert sends no second ntfy message | A group that keeps firing repeats only every 6 hours | Read the alert in the Alertmanager API above; a change to the group sends after 5 minutes |

## Worker Deployment

The deployment repository's `ci-lab` chart runs the [worker service](#worker-executors) as the
`ci-lab-worker` Deployment in the `ci-lab` namespace, beside a NetworkPolicy of the same name.
Both landed in that repository's pull request 1826 on 19 November 2026, in
`k8s/charts/ci-lab/templates/worker-deployment.yaml` and `templates/worker-networkpolicy.yaml`,
with the `worker` block of the chart's `values.yaml` and the `workersPerNode`, `nodeMax` and
`nodeReserve` keys of its `elasticity` block. Pull request 1834 of the same day added the KEDA
ScaledObject in `templates/scaledobject.yaml`, the other `elasticity` keys and the condition that
drops `replicas` from the Deployment while elasticity is on. The `ci-lab` Argo CD Application
syncs `k8s/charts/ci-lab` from that repository's `dev` branch with automated prune and self heal,
so a chart change reaches the cluster when it merges into `dev`.

A worker pod requests 250m CPU and 512 MiB of memory and may use up to 5 CPU and 16 GiB. It runs
only on the home lab CI pool, holds no credential, writes only to its own `emptyDir` folders and
reaches only cluster DNS, the scheduler and the object store.

### Placement

| Pod spec field | Value | Effect |
|---|---|---|
| `schedulerName` | `runner-binpack` | The `runner-binpack-scheduler` Deployment in `kube-system` schedules the pod instead of the default scheduler. Its one profile scores `NodeResourcesFit` with the `LeastAllocated` strategy over CPU and memory, weight 1 each, at plugin weight 10, scores `InterPodAffinity` at plugin weight 20 and `NodeAffinity` at 60, which gives a worker nothing since it names no preferred node, and disables `NodeResourcesBalancedAllocation` and `PodTopologySpread` scoring, so workers spread to the emptier CI nodes |
| `priorityClassName` | `ci-runner-low` | Priority -100, below every CI runner and every pod that names no class, and a pending worker never preempts another pod; see [Worker scheduling priority](#worker-scheduling-priority) |
| `nodeSelector` | `worker.nodeSelector`: the `<domain>/node-pool` label of the home lab CI pool and `<domain>/workload: ci` | Only nodes of that pool; both labels must match |
| `tolerations` | `<domain>/remote=oci` and `<domain>/workload=ci`, each with `operator: Equal`, and `<domain>/lab-seat` with `operator: Exists`, all with `effect: NoSchedule` | The `workload` one lets the pod onto the tainted CI pool nodes. The `lab-seat` one lets it onto a node the deployment repository's `scripts/ci_lab_seat_hold.py` closed to new runner pods. The home lab nodes carry no `remote` taint |
| `affinity.podAntiAffinity` | `preferredDuringSchedulingIgnoredDuringExecution`, weight 100, `topologyKey: kubernetes.io/hostname`, the lab worker's own labels in `matchLabels`, `matchLabelKeys: [pod-template-hash]` | Prefers the node with the fewest lab workers of the same version, so the eight workers of the ceiling put at most two on a node while all six pool nodes are open. Runner pods and workers of an older version do not count. It is a preference, so it never holds a worker back |

`<domain>` stands for the deployment's label domain. The selector and the tolerations equal the
[node cache DaemonSet](ci-lab-node-cache.md#placement-and-security)'s, so every node that can take
a worker also runs a node cache pod. The selector is a Helm value and the tolerations are template
settings; read both from the running Deployment:

```bash
kubectl -n ci-lab get deploy ci-lab-worker \
  -o jsonpath='{.spec.template.spec.nodeSelector}{"\n"}{.spec.template.spec.tolerations}{"\n"}'
```

### Packing

The pod's one container requests a small share of the node and is limited to more:

| Resource | Request | Limit |
|---|---|---|
| `cpu` | `250m` | `"5"` |
| `memory` | `512Mi` | `16Gi` |
| `ephemeral-storage` | `20Gi` | `20Gi` |
| `<domain>/ci-memory-mi` | `512`, taken from the limit | `512` |

`<domain>/ci-memory-mi` is the memory, in MiB, that CI pods may request on a node. Runner pods
request it too. The pool node that also runs a hive offers less of it than its real memory, which
keeps the hive's share free; the other nodes offer more than they have, so only their real memory
binds there.

Requests below the limits give the pod the `Burstable` QoS class. The worker runs as many slots as
its CPU quota has whole cores, at most `CI_LAB_SLOTS`; both are 5, one slot per core, so a worker
runs at most five units at once.

The scheduler places workers by their requests, so the limits of the workers on one node can add
up to more than the node holds:

| Workers | CPU requested | Memory requested | CPU limit | Memory limit |
|---|---|---|---|---|
| One | 250m | 512 MiB | 5 | 16 GiB |
| Eight, the ceiling | 2 | 4 GiB | 40 | 128 GiB |

`elasticity.nodeReserve`, 1 CPU and `2Gi`, is no part of a manifest. The packing test reads it and
holds the requests of each node cache container inside it; the shipped ones are 100m CPU and
192 MiB.

The worker count:

| `elasticity.enabled` | Replicas |
|---|---|
| `true`, the shipped value | The Deployment carries no `replicas`. The `ci-lab-worker` KEDA ScaledObject sizes it from `max_over_time(sum(ci_lab_slots_wanted)[2m:15s])` at a target of `worker.slots` per worker, between `elasticity.floorWorkers` (1) and `elasticity.ceilingWorkers` (8), its `maxReplicaCount`. From the fourth failed read of that query in a row, when the failures exceed `elasticity.fallbackFailures` (3), it holds the current workers, never fewer than `floorWorkers` |
| `false` | `worker.replicas` (3) |

`elasticity.ceilingWorkers` (8) is the lab's share of the CI pool. The chart refuses to render when
it is below `floorWorkers` or above `workersPerNode × nodeMax` (3 × 4 = 12). `elasticity.nodeMax`
(4) equals the CI pool maximum of the OCI cluster autoscaler, the middle field of its
`--nodes=0:4:$(OCI_INSTANCE_POOL_ID)` flag in
`k8s/manifests/cluster-autoscaler-oci/deployment.yaml`. That autoscaler manages the cloud pool, not
the home lab nodes the workers run on, and its Deployment ships with zero replicas. Each scale up
step adds at most `workersPerNode` workers per `elasticity.scaleUpPeriodSeconds`. The other
`elasticity` values tune the ScaledObject's polling and scale down.

### Isolation

The pod holds no credential:

| Setting | Value | Keeps out |
|---|---|---|
| `automountServiceAccountToken` | `false` | A Kubernetes API token |
| `enableServiceLinks` | `false` | The `*_SERVICE_HOST` and `*_PORT` variables of the namespace's Services |
| `serviceAccountName`, `imagePullSecrets`, `initContainers` and `envFrom` | absent | A named account, a pull secret, init steps and bulk environment; the worker image pulls from GHCR without a secret |
| `env` | literal `name` and `value` pairs only | Any `valueFrom` reference |
| `volumes` | `emptyDir` and `hostPath` only | Secret, ConfigMap and projected volumes |

On top of that, the worker refuses at start any variable with the `GITHUB_APP_` prefix or `REDIS`
in its name: it raises `Refused` with `ci-lab worker refuses <names>` and exits 1. Its environment
is exactly the worker contract:

| Variable | Value |
|---|---|
| `CI_LAB_SCHEDULER_URL` | `http://ci-lab-scheduler:8800` |
| `CI_LAB_SLOTS` | `worker.slots`, `5` |
| `CI_LAB_GIT_MIRROR` | `/cache/git/agentihooks.git` |
| `UV_CACHE_DIR` | `/cache/uv` |
| `CI_LAB_WORK_ROOT` | `/work` |
| `CI_LAB_FLAKES` | `/work/flakes.jsonl` |
| `CI_LAB_MUTATION_CACHE` | `/work/mutation-cache` |
| `CI_LAB_KILLERS` | `/work/killers` |
| `CI_LAB_MUTATION_BUDGET` | `worker.mutation.budgetSeconds`, `1800` |
| `CI_LAB_MUTATION_CAP` | `worker.mutation.cap`, `1` |

`scripts.ci_lab.executors.settings` reads `CI_LAB_GIT_MIRROR` and the last six without a
default, and `scripts.ci_lab.worker.build` reads `CI_LAB_SCHEDULER_URL` the same way, so a pod
missing one fails at start with a `KeyError`. The chart also still sets `CI_LAB_MANIFEST`, which
the worker ignores. A mutant unit leases one slot, and the cap of 1
keeps its mutants inside it.
[Environment](#environment) gives the meaning of each variable.

| Level | Security setting |
|---|---|
| Pod | `runAsNonRoot: true`; `runAsUser` and `runAsGroup` from `worker.uid`, `1001`, the node cache's `nodeCache.uid` and the owner of the cache folders; `seccompProfile` of type `Localhost` with `ci-lab-worker.json` and `appArmorProfile` of type `Localhost` with `ci-lab-worker`, both named by `nodeProfiles.name` |
| Container | `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: ["ALL"]` |
| Pod, unset | `hostNetwork`, `hostPID` and `hostIPC` |

The two `Localhost` profiles exist for the [unit sandbox](#unit-sandbox). They are containerd's
default profiles plus what bubblewrap needs to give each unit its own namespaces: seccomp also allows
`mount`, `umount2`, `pivot_root` and `clone` with namespace flags, and AppArmor also allows mounts and
`pivot_root`. The `ci-lab-node-profiles` DaemonSet writes both on every node a worker can run on. The
node cache DaemonSet keeps `RuntimeDefault`.

The root filesystem is read only, so the worker writes only to its two `emptyDir` mounts:

| Mount | Volume | Access | Holds |
|---|---|---|---|
| `/work` | `work`, `emptyDir` | read and write | The worker's private git store, trees, venvs, unit runs and reports, and the manifest, flake ledger, mutation cache and kill memory paths above |
| `/tmp` | `temporary`, `emptyDir` | read and write | Temporary files |
| `/cache/git` | `git`, hostPath `<nodeCache.path>/git` of type `Directory` | read only | The node's bare mirror; the private store under `/work` borrows its objects through `objects/info/alternates` |
| `/cache/uv` | `uv`, hostPath `<nodeCache.path>/uv` of type `Directory` | read only | The node's uv cache |

Neither `emptyDir` sets a `sizeLimit`, so their use counts against the pod's 20 GiB
`ephemeral-storage` limit together with the container's logs, and the kubelet evicts the pod past
it. Both start empty in every new pod. The `Directory` type makes the kubelet refuse a host folder
that does not exist yet: on a node where the node cache `prepare` container has not created `git`
and `uv`, the worker waits in `ContainerCreating` while the kubelet retries the mount.

### Stop and rollout

| Setting | Value | Effect |
|---|---|---|
| `cluster-autoscaler.kubernetes.io/safe-to-evict` | `"false"`, the pod template's only annotation | A cluster autoscaler would never remove a node that runs a worker. None manages the home lab nodes the workers run on, and both autoscaler Deployments ship with zero replicas, so no scale down removes such a node. A scale down of the Deployment removes idle workers first, see [Worker pod deletion cost](#worker-pod-deletion-cost) |
| `terminationGracePeriodSeconds` | `worker.terminationGracePeriodSeconds`, `2100` | How long the kubelet waits after SIGTERM before it kills the container. The worker's drain window is fixed in code, `worker.GRACE_SECONDS`, 2100 seconds: a stopping worker stops leasing and drains its running units for up to that long, see [Worker executors](#worker-executors). A Helm value below 2100 kills a worker mid drain. A worker that restarts in place on a `426` lease answer drains within the same window and exits 0 on its own, with no SIGTERM and no grace left unused |
| `strategy` | `RollingUpdate` with `maxSurge: 0` and `maxUnavailable: 100%` | A rollout replaces every worker together, so old and new images never hold each other up. Each old worker drains within its grace |

### Network

The `ci-lab-worker` NetworkPolicy selects the worker pods by `app.kubernetes.io/name: ci-lab`,
`app.kubernetes.io/instance: <release>` and `app.kubernetes.io/component: worker`, and lists both
`Ingress` and `Egress` in `policyTypes`, so only these rules pass:

| Direction | Peer | Port | For |
|---|---|---|---|
| Egress | `k8s-app: kube-dns` pods in `kube-system` | UDP and TCP 53 | Name lookups, such as `ci-lab-scheduler` |
| Egress | The chart's scheduler pods in the release namespace | TCP 8800 | The lease API: lease polls, heartbeats, upload URLs and completions |
| Egress | Pods matching `minio.pods`, `app: minio`, in the namespace `minio.namespace` | TCP `minio.port`, 9000 | The PUTs of each unit's report and log, and the GETs and PUTs of [shared stats records](#shared-stats-records), at the presigned URLs the scheduler hands out; see [Worker uploads](#worker-uploads) |
| Ingress | `app.kubernetes.io/name: prometheus` pods in `monitoring` | TCP 9108 | The worker's `/metrics` |

The policy has no `ipBlock`. GitHub, package indexes, the lab remote, the bus, Redis, the
Kubernetes API server and every other private range get no route from a worker. Pull request 1826
probed this shape live with a temporary pod on a CI node: under a policy allowing only DNS and the
MinIO pods on 9000, MinIO's health endpoint answered 200 through its load balancer address,
because that address is translated to the MinIO pod before the policy matches, while MinIO's
console port and another LAN service were refused.

### How the lab takes a new version

Each new image restarts the scheduler, and every grade it holds goes on only after the start. So the
`Swarm dev images` workflow moves the `lab` tags of `agentihooks-swarm`, which the scheduler and the
lab remote follow, and of `agentihooks-ci-lab-worker` together, at most once in three hours. It takes
the newest commit with a green short set whose worker image holds the commit's own lab code; a commit
whose worker image is not built yet is passed over for an older one. The worker's tag stays when its image did not change. The
annotations of the scheduler's tag name the commit and the time of the last move.

A repair of the lab does not wait: put this line, alone on its line, in the message of its commit.

```
Lab-Repair: now
```

The workflow then moves both tags as soon as the commit's short set is green and its images are
built. Use it only for a lab that grades wrongly or not at all, since it restarts the scheduler.
A repair that changes only the worker image needs the line as well. On 1 January 2027 the image that
carries the GitHub client for the real client test landed without it, and the whole grade of the next
gate head ended red on that one test, 885 of 886 units passed, while the lab kept the older image
inside its three hour window; a later commit with the line moved the tags.

### Configuration

| Helm value | Shipped | Effect |
|---|---|---|
| `worker.pinnedImage` | `ghcr.io/the-cloud-clockwork/agentihooks-ci-lab-worker@sha256:<digest>` | The one worker image, pinned by digest and pulled with `imagePullPolicy: Always`. The worker Deployment, the scheduler's `CI_LAB_IMAGE` and the node cache and node profiles DaemonSets all read it. The image updater writes the digest of the `lab` tag here, and the chart drops the tag name, so the same digest written with or without it rolls no pod. The `Swarm dev images` workflow moves it together with the scheduler's `lab` tag, see [How the lab takes a new version](#how-the-lab-takes-a-new-version) |
| `worker.nodeSelector` | The home lab CI pool's `node-pool` and `workload` labels | Nodes a worker may run on; keep it equal to `nodeCache.nodeSelector` |
| `worker.replicas` | `3` | Replicas when `elasticity.enabled` is `false` |
| `worker.slots` | `5` | `CI_LAB_SLOTS` and the ScaledObject's target per worker |
| `worker.uid` | `1001` | Pod UID and GID; keep it equal to `nodeCache.uid` |
| `worker.terminationGracePeriodSeconds` | `2100` | The kubelet's stop grace; keep it at or above the worker's 2100 second drain |
| `worker.mutation.budgetSeconds` | `1800` | `CI_LAB_MUTATION_BUDGET` |
| `worker.mutation.cap` | `1` | `CI_LAB_MUTATION_CAP` |
| `worker.resources` | Requests of `250m` CPU, `512Mi` and `20Gi` ephemeral; limits of 5 CPU, `16Gi`, `20Gi` ephemeral and 512 of `<domain>/ci-memory-mi` | Container resources, copied as written |
| `elasticity.enabled` | `true` | Renders the ScaledObject and drops `replicas` from the Deployment |
| `elasticity.floorWorkers` | `1` | ScaledObject minimum, and the fewest workers its fallback holds |
| `elasticity.ceilingWorkers` | `8` | ScaledObject maximum, the lab's share of the CI pool, from `floorWorkers` to `workersPerNode × nodeMax` (12) |
| `elasticity.workersPerNode` | `3` | Workers added per scale up step, and a factor of the highest `ceilingWorkers` allowed |
| `elasticity.nodeMax` | `4` | CI pool node maximum: the other factor of the highest `ceilingWorkers` allowed |
| `elasticity.pollingInterval` | `15` | Seconds between the ScaledObject's trigger reads |
| `elasticity.fallbackFailures` | `3` | Failed trigger reads in a row that start no fallback; the next one, the fourth, makes the ScaledObject hold the current workers |
| `elasticity.scaleUpPeriodSeconds` | `60` | Period of the scale up step of `workersPerNode` workers, with no stabilisation window |
| `elasticity.scaleDownWindowSeconds` | `300` | Scale down stabilisation window |
| `elasticity.scaleDownPodsPerMinute` | `2` | Most workers removed per 60 seconds |
| `elasticity.prometheusAddress` | `http://kube-prometheus-stack-prometheus.monitoring.svc:9090` | Prometheus the trigger queries |
| `elasticity.nodeReserve.cpu`, `elasticity.nodeReserve.memory` | `"1"`, `2Gi` | Upper bound on the requests of each node cache container; only the packing test reads it |
| `nodeCache.path` | The deployment's host cache root | Root of the two hostPath mounts |
| `minio.namespace`, `minio.pods`, `minio.port` | The object store's namespace, `app: minio`, `9000` | The MinIO egress rule |

Change these through a pull request into the deployment repository's `dev`. Its tests hold these
relations, so a change that breaks one fails there:

- `worker.slots` equals the whole cores of `worker.resources.limits.cpu`.
- `ceilingWorkers` is twice `nodeMax`, and `worker.replicas` equals `workersPerNode`.
- The requests of each node cache container fit inside `nodeReserve`.
- `worker.nodeSelector` equals `nodeCache.nodeSelector`.
- `nodeMax` equals the autoscaler flag's maximum; change both in one pull request.
- `worker.uid` equals `nodeCache.uid`.
- `worker.terminationGracePeriodSeconds` is at least 1800 seconds of unit time plus 300 seconds
  for the five delivery calls.

For example, save this override as `ci-lab-workers.example.yaml` to render a fixed pool of three
workers:

```yaml
elasticity:
  enabled: false
worker:
  replicas: 3
  slots: 5
  uid: 1001
  terminationGracePeriodSeconds: 2100
  resources:
    requests:
      cpu: 250m
      memory: 512Mi
      ephemeral-storage: 20Gi
    limits:
      cpu: "5"
      memory: 16Gi
      ephemeral-storage: 20Gi
```

Render the worker objects from the deployment checkout:

```bash
helm template ci-lab k8s/charts/ci-lab --namespace ci-lab \
  -f ci-lab-workers.example.yaml \
  --show-only templates/worker-deployment.yaml \
  --show-only templates/worker-networkpolicy.yaml
```

The output holds the Deployment, with `replicas: 3` because the override turns elasticity off,
and the NetworkPolicy.

### Guard tests

The deployment repository's unit tests render the chart with Helm and read the manifests the
values must match:

| Test | Holds |
|---|---|
| `tests/unit/ci_lab/test_packing.py` | The requests and limits in [Packing](#packing), whole cores and `CI_LAB_SLOTS` equal to them; the floor is 1, the ceiling is twice `nodeMax`, and each node cache container's requests fit inside the reserve; `nodeMax` equals the autoscaler's CI pool maximum, and with elasticity off the replicas equal `workersPerNode`; the scheduler name is a `runner-binpack` profile, the priority class is defined, the node selector equals the node cache's and names the home lab CI pool, the tolerations equal the node cache's, and the anti affinity is exactly the one above |
| `tests/unit/ci_lab/test_worker_spread.py` | The eight workers of the ceiling put at most two on a node with the scheduler's own weights, the spread is only a preference, and runner pods do not push a worker away |
| `tests/unit/ci_lab/test_scaledobject.py` | Among its ScaledObject checks, `maxReplicaCount` equals `ceilingWorkers`, and a `ceilingWorkers` below `floorWorkers` or above `workersPerNode × nodeMax` refuses to render |
| `tests/unit/ci_lab/test_worker_isolation.py` | No token, service links, account, pull secret, init container or `envFrom`, only `emptyDir` and hostPath volumes; the environment equals the contract above; the image equals the scheduler's `CI_LAB_IMAGE`; the security contexts above with the node cache's UID and no host namespaces; the writable and read only mounts above; `safe-to-evict` as the only annotation, a grace of at least 1800 plus 300 seconds and the rollout strategy |
| `tests/unit/ci_lab/test_network.py` | The policy selects the worker pod labels in both directions; exactly three egress rules, DNS, the scheduler on 8800 and MinIO on 9000, with no `ipBlock`; one ingress rule, the monitoring Prometheus on 9108, matching the container's `metrics` port |

### Verify

List the workers and their nodes:

```bash
kubectl -n ci-lab get pods -l app.kubernetes.io/component=worker -o wide
```

The scheduler prefers the nodes with the fewest lab workers, so several workers usually sit on
different nodes. The floor, `elasticity.floorWorkers`, is one worker. Read the requests on
the first worker's node:

```bash
node=$(kubectl -n ci-lab get pods -l app.kubernetes.io/component=worker \
  -o jsonpath='{.items[0].spec.nodeName}')
kubectl describe node "$node" | sed -n '/^Allocated resources:/,/^Events:/p'
```

Each worker adds 250m CPU and 512 MiB to its node's requests.
[Worker delivery evidence](#worker-delivery-evidence) lists what has been recorded live.

Check each worker's scheduler, priority and QoS class:

```bash
kubectl -n ci-lab get pods -l app.kubernetes.io/component=worker \
  -o custom-columns='NAME:.metadata.name,SCHEDULER:.spec.schedulerName,CLASS:.spec.priorityClassName,PRIORITY:.spec.priority,QOS:.status.qosClass'
```

Every row reads `runner-binpack`, `ci-runner-low`, `-100` and `Burstable`. Read the policy as the
cluster holds it:

```bash
kubectl -n ci-lab describe networkpolicy ci-lab-worker
```

Each finished unit's report carries one git lookup per tree it leased, and the scheduler adds
them to its counters. A lookup is a hit when the worker needed no fetch: the head's tree was
already live in the pod, or the pod's store found the commit, its own or the node mirror's
through `objects/info/alternates`. A miss is a fetch the worker made. From a client that reaches
the scheduler, as in [Verify the running service](#verify-the-running-service):

```bash
curl -fsS http://lab:9108/metrics | grep -E '^ci_lab_cache_(hits|misses)_total\{cache="git"\}'
```

Hits that rise as units finish, with misses flat, show workers cutting trees from the node mirror
or from trees they already hold.

### Limitations

- The chart sets no `CI_LAB_NODE_NAME`, so the worker's `/metrics` on 9108 holds no
  `ci_lab_node_mirror_age_seconds` sample yet, and the chart defines no PodMonitor or ServiceMonitor
  for the worker pods. The policy admits the monitoring Prometheus to 9108 for when one exists. Once
  both are deployed, the series covers only the nodes that run a worker.
- The scheduler sets `ci_lab_mirror_age_seconds` from the `fetched-at` stamp under its own
  `CI_LAB_GIT_MIRROR`, which its fetch never writes, so the series has a sample only when that
  path is a mirror the node cache refreshes, and it shows no other node's mirror.
- The worker fetches a head it lacks from the node mirror only. The chart sets neither
  `AGENTIHOOKS_LAB_REMOTE` nor `CI_LAB_REPOSITORY`, and the policy reaches neither GitHub nor the
  lab remote, so a head the node mirror does not hold yet reaches the worker only with the mirror's
  next refresh. The executor waits for that refresh and asks again, as
  [A head no node mirror can hold](#a-head-no-node-mirror-can-hold) describes.
- A head whose lock and excludes digest differs from the image's baked venv builds
  its venv offline from the node's uv cache, which is warmed from dev's lock. A head that
  needs a package dev's lock lacks is refused by name after its first unit, and graded again once the
  node cache loaded its packages, which a fork's head never gets. A package with no wheel for the
  worker's Python is not loaded. See
  [A head whose packages the cache lacks](#a-head-whose-packages-the-cache-lacks).

### Worker delivery evidence

Pull request 1826 recorded its tests and its network probe; the live cache results its done
criteria name are not recorded:

| Criterion | Evidence |
|---|---|
| The packing, isolation and network seams | Red on run 44496821882 of the deployment repository, 2 failed and 2588 passed, on the tests alone; green on run 44502133418 at the final head, 2599 passed |
| Egress only to DNS, the scheduler and MinIO | The live probe on a CI node described under [Network](#network) |
| A worker git hit from the node mirror | Not recorded |
| The scheduler exporting `ci_lab_mirror_age_seconds` | `metrics.observe_mirror` sets it at each read of the metrics port; a live sample on a CI node is not recorded |

### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| Worker pods stay `Pending` with no scheduling events | The `runner-binpack` scheduler is not running, and the default scheduler ignores pods that name another | `kubectl -n kube-system get deploy runner-binpack-scheduler` and its pod logs |
| `Pending` with `didn't match Pod's node affinity/selector` or `untolerated taint` | No node of the home lab CI pool is up, none carries both labels, or each carries a taint the pod does not tolerate | `kubectl get nodes -L <domain>/node-pool,<domain>/workload` and the nodes' taints |
| `Pending` with `Insufficient cpu`, `Insufficient memory` or `Insufficient <domain>/ci-memory-mi` | The requests on every node of the pool leave no room. A worker never preempts, so it waits for a pod there to end, as in [Worker scheduling priority](#worker-scheduling-priority) | The `Allocated resources` of each pool node in `kubectl describe node` |
| `ContainerCreating` with `hostPath type check failed` for `git` or `uv` | The node cache has not prepared the node | `kubectl -n ci-lab get pods -l app.kubernetes.io/component=node-cache -o wide` and its `prepare` log; the kubelet mounts once the folders exist |
| The worker exits at start with `ci-lab worker refuses` | Its environment holds a `GITHUB_APP_` or `REDIS` variable | Remove the variable from the chart |
| The worker exits at start with a `KeyError` naming a `CI_LAB_` variable | A required work setting is missing from the pod environment | Compare the pod's `env` with the contract table above |
| The worker log repeats `ci-lab worker: lease call failed, retrying in <n>s` | The scheduler is not answering on 8800, or answers with a server error: it is rolling, restarting or down. A line that ends in `Malformed('the answer to /lease ...')` means that something answers in its place. The worker keeps running, retries after a backoff that doubles from 1 up to 10 seconds, and leases again on the first answer | `kubectl -n ci-lab get deploy ci-lab-scheduler` and `kubectl -n ci-lab logs deploy/ci-lab-scheduler --since 10m` |
| The worker log repeats `ci-lab worker: delivery call failed, retrying in <n>s` | The scheduler or the object store is not answering a finished unit's upload address, upload or completion call, or the line ends in `Malformed('the answer to <route> ...')` and something answers in the scheduler's place. The unit keeps its slot and its heartbeat and is delivered on the first answer, see [Worker uploads](#worker-uploads) | The same two commands, and the object store when the error names its host |
| The worker log reads `ci-lab worker: heartbeat of <job> skipped, its answer is malformed` | The answer to one heartbeat was no JSON object with a whole number in `expires_ms`. The worker skips that beat and sends the next one 10 seconds later, so the unit runs on. One such line needs no action; a line for every beat means something other than the scheduler answers | `kubectl -n ci-lab logs deploy/ci-lab-scheduler --since 10m`, and what answers at the pod's `CI_LAB_SCHEDULER_URL` |
| The worker exits with an `HTTPError` 4xx raised from `Client.lease` | The scheduler answered the lease call with a client error other than `426`, such as a 404 when `CI_LAB_SCHEDULER_URL` names a wrong path; a retry cannot change that answer, so the process ends with the traceback without draining its running units, which are left to finish or reap | Compare the pod's `CI_LAB_SCHEDULER_URL` with the contract table above |
| The worker log reads `ci-lab worker: the lab wants another image, restarting` and the container restarts with no crash | `Client.lease` got a `426`: the worker's pod names a floating tag and runs a digest other than `CI_LAB_IMAGE`. It stops leasing, drains within the grace and exits 0, and the kubelet starts the container again on the same pod. The chart pins the worker by digest, so its pods never get this answer | The pod's image reference: it must name `worker.pinnedImage` |
| A head's units are reaped undelivered and the worker log shows a failed `git fetch` | The node mirror lacks the head and the worker has no other source | The node cache's `fetched-at` stamp and warm log, see [Verify every node](ci-lab-node-cache.md#verify-every-node) |
| A venv build fails with `uv venv for <tree> ended with code` or `uv pip install for <tree> ended with code` | A build step failed for a reason other than a missing package, which reads `uv cache miss for <tree>` | The kept build log the error names, as in [Build failures](#build-failures) |
| The worker log reads `ci-lab worker: unit <job> crashed: FileNotFoundError(2, 'No such file or directory')` and the traceback's last line names `<tree>/.github/test-requirements.lock` | The head does not track the test requirements lock, so `executors.lockfile_digest` cannot key the unit's venv. The unit never reports, its lease expires, and the [retry policy](#retry-policy) requeues it once and marks it lost on the second expiry | `git ls-tree <head> .github/test-requirements.lock` prints nothing; see [Which venv a unit gets](#which-venv-a-unit-gets) |
| The same crash, with the traceback naming `<tree>/uv.lock` | The worker runs an image older than pull request 12536, which hashed the untracked `uv.lock`; every unit crashes this way | `kubectl -n ci-lab get deploy ci-lab-worker -o jsonpath='{.spec.template.spec.containers[0].image}'`, then read the commit in the annotations of the `lab` tag, which the workers follow: it must hold the fix |
| `ci_lab_cache_misses_total{cache="uv"}` rises once per pod for each lock digest the worker image did not bake | Those heads' `.github/test-requirements.lock` or `.github/test-excludes.txt` differs from the one the image baked, so each pod builds `/work/venvs/<digest>` once for it; a pod whose baked marker matches a head's lock records no uv miss for it | Compare the two digests as in [Verify the venv keying](#verify-the-venv-keying); an image built from a commit with the same lock runs those units on the baked venv |
| A venv build fails with `uv venv for <tree> ended with code None` or `uv pip install for <tree> ended with code None` | The step ran past the unit time limit, `Pod.timeout`, 1800 seconds, and the sandbox killed it | The kept build log the error names, as in [Build failures](#build-failures); no marker is written, so the next unit with that digest builds again |
| Uploads time out or are refused | The MinIO egress rule does not match the object store's pods | `minio.namespace`, `minio.pods` and `minio.port` against `kubectl get pods -n <namespace> --show-labels` |
| The worker log reads `ci-lab worker: unit <job> crashed: <HTTPError 403: 'Forbidden, storage code <code>'>` | The object store refused the result upload: `SignatureDoesNotMatch` means the scheduler signed the URL for other headers, see [Worker uploads](#worker-uploads); `AccessDenied` with `request has expired` means the unit outlived the URL's 900 seconds before its upload | The code and the expiry note come from the S3 error body; the URL, its key and the rest of the body never reach the log |
| A sandboxed unit fails at bubblewrap with `Operation not permitted` | The pod runs under a seccomp profile that refuses namespace calls, or the node kernel restricts user namespaces | The pod's `seccompProfile`, then the namespace probe in the [sandbox verify](#unit-sandbox) steps on the node |
| A worker pod is evicted for ephemeral storage | `/work`, `/tmp` and the logs passed 20 GiB | `kubectl -n ci-lab get events --field-selector reason=Evicted` |
| A worker container is `OOMKilled` | Its units passed the 16 GiB limit | `kubectl -n ci-lab describe pod <worker pod>` for the last state |
| A rollout takes long | The old workers drain their running units, up to 2100 seconds | `kubectl -n ci-lab rollout status deploy/ci-lab-worker` |

## Worker scheduling priority

The PriorityClass `ci-runner-low` ranks lab worker pods at -100, below every CI runner
(`ci-runner-protected`, 50) and below every pod that names no class, at 0. Its `preemptionPolicy`
is `Never`, so a pending worker never evicts a running pod: it waits until a node of the pool has
room for its requests. The scheduler tries pending runners before pending workers. A pod of higher
priority whose own policy allows preemption, such as one that names no class, can evict a running
worker to get its room; a CI runner cannot, since its class never preempts either.

| PriorityClass | Value | `preemptionPolicy` | Pods that name it |
|---|---|---|---|
| `swarm-ahead` | 500 | `Never` | Swarm and hive pods |
| `ci-runner-protected` | 50 | `Never` | Every Actions Runner Controller runner set |
| none | 0 | `PreemptLowerPriority`, the Kubernetes default | Every pod that names no class |
| `ci-runner-low` | -100 | `Never` | Lab workers |

`ci-lab-worker-ahead`, 250 with `Never`, stays defined in `ci-lab-priority-classes.yaml`, and no
pod template names it.

The class is defined as:

```yaml
apiVersion: scheduling.k8s.io/v1
kind: PriorityClass
metadata:
  name: ci-runner-low
value: -100
preemptionPolicy: Never
globalDefault: false
description: CI runners and the lab worker rank below every default priority pod for eviction and never preempt
```

### Where it lives and how it reaches the cluster

The class sits beside the runner classes in `k8s/manifests/cluster/runner-priority-classes.yaml` in
the deployment repository. The `cluster-rbac` Argo CD Application syncs `k8s/manifests/cluster`
recursively from that repository's `dev` branch with automated prune and self heal, so a change to
the class reaches the cluster when it merges into `dev`, with no promotion step.

The worker's class changed in these pull requests of that repository:

| Pull request | Date | Class the worker names | Value | `preemptionPolicy` |
|---|---|---|---|---|
| 1917 | 19 November 2026 | `ci-lab-worker-preempt` | 250 | `PreemptLowerPriority` |
| 1981 | 21 November 2026 | `ci-lab-worker-priority` | 150 | `Never` |
| 2204 | 2 December 2026 | `ci-lab-worker-ahead` | 250 | `Never` |
| 2570 | 16 December 2026 | `ci-runner-low` | -100 | `Never` |

These tests of the deployment repository guard it:

| Test | Holds |
|---|---|
| `tests/unit/arc_runners_oss/test_runner_quota.py` | `ci-runner-low` is -100, never preempts and is no global default; every runner set names `ci-runner-protected` and the worker template names `ci-runner-low` |
| `tests/unit/ci_lab/test_packing.py` | The rendered worker Deployment names `schedulerName: runner-binpack` and `priorityClassName: ci-runner-low`, and that name is a class the runner file defines |

### Use it from a worker pod

A pod gets the rank only by naming the class in its spec. The lab chart's
[worker Deployment](#worker-deployment) carries this in its pod template:

```yaml
spec:
  template:
    spec:
      schedulerName: runner-binpack
      priorityClassName: ci-runner-low
```

Admission resolves the name to `spec.priority` when the pod is created, so a running pod keeps the
priority it was created with. Admission refuses a pod that names a class the cluster does not hold.

### Verify

The class as the cluster holds it, then the full order, system classes included:

```bash
kubectl get priorityclass ci-runner-low
kubectl get priorityclass --sort-by=.value
```

The class, priority and node each worker pod resolved to:

```bash
kubectl -n ci-lab get pods -l app.kubernetes.io/component=worker \
  -o custom-columns='NAME:.metadata.name,NODE:.spec.nodeName,CLASS:.spec.priorityClassName,PRIORITY:.spec.priority'
```

Every row reads `ci-runner-low` and `-100`.

One worker's own timeline, from its first `FailedScheduling` to `Scheduled`. The scheduler sets
`eventTime` and leaves `lastTimestamp` empty, so read its events through `events.events.k8s.io`:

```bash
kubectl get events.events.k8s.io -n ci-lab --field-selector regarding.name=<worker pod> \
  -o custom-columns='TIME:.eventTime,REASON:.reason,NOTE:.note'
```

The API server drops events after its event TTL, one hour by default, so read them soon after a
rollout or scale up.

### Re-rank or change the policy

`value` and `preemptionPolicy` are both immutable on an existing PriorityClass, so an edit of
either in place fails the `cluster-rbac` sync. To move the lab workers, do it by name in one pull
request in the deployment repository:

1. Add a class under a new name that carries the new value or policy, or pick one that exists.
2. Point the worker template's `priorityClassName` at that name.
3. Update the class assertions in `tests/unit/arc_runners_oss/test_runner_quota.py` and
   `tests/unit/ci_lab/test_packing.py`.

After the merge into `dev`, `cluster-rbac` creates the class and the `ci-lab` Application rolls the
worker Deployment onto the new name. If `ci-lab` syncs before `cluster-rbac`, the new ReplicaSet
reports `FailedCreate` until the class exists, and retries by itself.

### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| `kubectl get priorityclass ci-runner-low` answers `NotFound` | `cluster-rbac` has not synced the commit that adds it, or its sync failed | `kubectl -n argocd get application cluster-rbac -o jsonpath='{.status.sync.status} {.status.sync.revision}{"\n"}'`; the revision must be a `dev` commit whose tree holds the class |
| The worker ReplicaSet reports `FailedCreate` with `no PriorityClass with name ci-runner-low was found` | The pod template names the class before the cluster holds it | Sync `cluster-rbac` first, as above; the ReplicaSet retries pod creation by itself |
| Worker pods stay Pending while runner pods start | Runners rank above workers and a worker never preempts, so it waits for room | `kubectl get pods -A --field-selector=status.phase=Pending -o custom-columns=NAMESPACE:.metadata.namespace,NAME:.metadata.name,CLASS:.spec.priorityClassName,PRIORITY:.spec.priority --sort-by=.spec.priority`, then the worker's `FailedScheduling` notes |
| A worker pod shows priority 0 | Its pod template names no class | The worker listing above prints an empty class |
| A running worker pod was evicted by the scheduler | A pod of higher priority that may preempt, such as one that names no class, took its room | `kubectl get events.events.k8s.io -n ci-lab --field-selector reason=Preempted` |
| `cluster-rbac` sync fails after the value or the policy was edited | Both are immutable | Re-rank or change the policy by name, as above |

## Worker pod deletion cost

A scale down of the worker Deployment removes the ReplicaSet's pods with the lowest
`controller.kubernetes.io/pod-deletion-cost` first. The scheduler keeps that annotation in step
with the leases, so idle workers go before busy ones:

| Transition | Patch on the worker's pod |
|---|---|
| A lease poll grants the worker at least one job | annotation set to `1000` |
| The completion or reap of the worker's last live lease | annotation removed |
| The end of one lease while the worker holds another | none |
| A grant that lands while the last lease's clear is in flight | annotation set to `1000` again |

A worker names itself by its pod hostname, so the worker name on a lease is its pod name; a pod on
the host network, or one whose name runs past 63 characters, has another hostname and its patch is
refused. `scripts.ci_lab.pods.KubePods` sends one JSON merge patch on
`/api/v1/namespaces/<namespace>/pods/<worker>`, with the namespace, token and CA of the scheduler's
mounted service account. Outside a cluster (`KUBERNETES_SERVICE_HOST` unset) the scheduler patches
nothing. A refused or unreachable API server never fails a grant, a completion or a pass, but each
patch waits up to five seconds for it; the annotation then lags until the worker's next transition.

The scheduler pod needs `patch` on `pods` in the lab namespace, a mounted service account token,
and network egress to the API server.

### Verify

```bash
kubectl get pods -n <namespace> -l app.kubernetes.io/component=worker \
  -o custom-columns='NAME:.metadata.name,COST:.metadata.annotations.controller\.kubernetes\.io/pod-deletion-cost'
```

A worker running a unit shows `1000`; an idle one shows `<none>`.

### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| Every worker shows `<none>` while units run | The scheduler's patches are refused or never reach the API server | `kubectl auth can-i patch pods -n <namespace> --as system:serviceaccount:<namespace>:ci-lab-scheduler`, then the scheduler's network policy egress to the API server |
| Grants and completions slow by about five seconds each | The API server does not answer the patches | The check above; the patch timeout bounds each patch at five seconds, and a completion that raced a grant sends two |
| A busy worker shows `<none>` after a grant raced a clear | The busy patch of the re-check was refused or timed out | The `kubectl auth can-i` check above; the cost stays cleared until the raced lease ends, and the worker's next poll that grants sets it again |
| An idle worker shows `1000` | A grant marked it busy again during a clear, and that lease ended before the re-check's patch landed | Its next lease poll that grants and the end of that lease reset it |

## Worker loss drill

The deployment repository's `ci-lab` chart carries a drill that kills one lab worker in the middle
of its units, so the lease expiry, the redelivery and the single verdict post can be read on the
deployed lab. It is off by default under `chaos.enabled`. Lowering the worker floor needs no drill
objects: a values pull request that lowers `elasticity.floorWorkers` shrinks the worker pool. An
ordinary pod delete or node drain redelivers nothing, as [Drain a node without a redelivery](#drain-a-node-without-a-redelivery)
describes.

### Drill objects

With `chaos.enabled: true` the chart renders six objects, each named `ci-lab-chaos` and labelled
`app.kubernetes.io/component: chaos`. With it false, the default, it renders none of them.

| Kind | What it holds |
|---|---|
| ServiceAccount | The account the Job runs as |
| Role and RoleBinding | `list` and `delete` on `pods` in the lab namespace, bound to that account alone; no other workload runs as it |
| ValidatingAdmissionPolicy | Matches a `DELETE` of a pod in the lab namespace sent by `system:serviceaccount:<namespace>:ci-lab-chaos`, and admits it only when the pod carries every worker selector label with its value: `app.kubernetes.io/name: ci-lab`, `app.kubernetes.io/instance: <release>` and `app.kubernetes.io/component: worker`. `failurePolicy` is `Fail` |
| ValidatingAdmissionPolicyBinding | Binds the policy with `validationActions: [Deny]`, so a refused delete answers `Forbidden` with `the chaos account deletes only lab worker pods` |
| Job | Sync wave `1`, so Argo CD applies it after the account, the Role and the policy; `backoffLimit: 0`, `activeDeadlineSeconds: 120` and no `ttlSecondsAfterFinished` |

The Role allows any pod; the admission policy keeps the drill from deleting the scheduler, the lab
remote or a node cache pod. The policy needs Kubernetes 1.30 or newer, which serves
ValidatingAdmissionPolicy under `admissionregistration.k8s.io/v1`. `<release>` is the Helm release
name, `ci-lab` for the deployed Argo CD Application.

The Job's pod runs `alpine/k8s:1.33.5` (`chaos.image`) as user and group 65532 on a read only root,
with every capability dropped, privilege escalation off, the `RuntimeDefault` seccomp profile and
an emptyDir at `/tmp`, which is also its `HOME`. It requests 50m CPU and 128Mi memory with a 128Mi
memory limit (`chaos.resources`). It runs this script under `/bin/sh -ec`:

```sh
pods=$(kubectl get pods --selector "$WORKERS" --field-selector status.phase=Running --output json)
pod=$(printf '%s' "$pods" | jq -r '[.items[] | select(.metadata.annotations["controller.kubernetes.io/pod-deletion-cost"])][0].metadata.name // empty')
test -n "$pod" || { echo "no lab worker holds a lease" >&2; exit 1; }
kubectl delete pod "$pod" --grace-period=1 --wait=false
```

`WORKERS` holds the worker selector labels joined by commas. The script deletes the first Running
worker in the list that carries the deletion cost annotation, which the scheduler sets while a
worker holds a lease (see [Worker pod deletion cost](#worker-pod-deletion-cost)). The one second
grace ends the pod before the worker's SIGTERM drain (see [Worker executors](#worker-executors))
can finish its units, so their leases expire instead of completing. The Job fails when no worker
carries the annotation, since an idle worker has no lease to expire, and when the pod list fails.

The drill runs once per enable. `backoffLimit: 0` starts no second pod after a failure. The Job has
no TTL because the `ci-lab` Application runs with self heal: a Job the TTL controller deleted would
be created again and would kill another worker.

### Run the drill

1. Pick a time when the lab grades a head with several units, such as a merge group or promotion
   grade, and check that a worker holds a lease:

   ```bash
   kubectl get pods -n ci-lab -l app.kubernetes.io/component=worker \
     -o custom-columns='NAME:.metadata.name,COST:.metadata.annotations.controller\.kubernetes\.io/pod-deletion-cost'
   ```

   A worker running a unit shows `1000`.
2. Open a pull request into the deployment repository's `dev` that sets, in
   `k8s/charts/ci-lab/values.yaml`:

   ```yaml
   chaos:
     enabled: true
   ```

3. Merge it while units still run. The `ci-lab` Application syncs `k8s/charts/ci-lab` from `dev`
   with automated prune and self heal, so the sync applies the account, the Role and the policy,
   then the Job, which lists the workers at once.
4. Read what the Job did and follow the units as
   [Verify a redelivery](#verify-a-redelivery) shows.
5. Open a second pull request that sets `chaos.enabled: false`. Prune deletes the Job, the
   account, the Role, the RoleBinding and the policy. Running the drill again takes another
   pull request that sets it back to `true`.

Leave the finished Job in place until that second pull request syncs. Deleting it by hand makes
self heal create it again, and the new Job kills another worker.

### What happens to a killed worker's units

Each unit the killed worker held goes through these steps:

1. Its lease expires. The worker heartbeats each lease every 10 seconds
   (`worker.HEARTBEAT_SECONDS`), and each heartbeat moves the lease's expiry 120 seconds ahead
   (`scheduler.LEASE_TTL_MS`), so the lease expires between 110 and 120 seconds after the kill.
2. The first scheduler pass after the expiry, at most 2 seconds later, reaps it in
   `Scheduler._reap`; a scheduler whose first pass was less than 120 seconds ago waits until that
   time is over. `queue.Queue.reap` moves the job back to pending with one more attempt while
   its attempts are below `lab.retry.lost`, one by default (see
   [Configure the counts](#configure-the-counts)). The pass counts the job in
   `ci_lab_units_redelivered_total` and the service prints `reaped <job> pending`. A job that
   already spent its lost retry, after an earlier crash or loss, becomes `lost` instead: the pass
   counts `ci_lab_units_lost_total`, prints `reaped <job> lost`, and leaves the unit without a
   verdict, which turns the grade neutral unless another of its units failed.
3. The dead worker's lease token is refused. A heartbeat or completion that carries it answers
   `403` with `lease token refused`, so a late call from the old pod changes nothing.
4. Another worker leases the requeued job, such as the pod the Deployment started in place of the
   killed one, runs it and completes it. Its report becomes the unit's verdict in the store.
5. The gate's check run, `lab/<gate>`, and the grade's `lab/required` each move `queued`,
   `in_progress` and `completed` once. The redelivery opens no second check run, and
   `Scheduler._post` never moves a completed check run again (step 8 of the
   [Scheduler loop](#scheduler-loop)).

`ci_lab_units_redelivered_total` therefore rises by the number of units the killed worker held, up
to its `worker.slots` (5), and `ci_lab_units_lost_total` stays where it was.

`tests/ci_lab/test_redelivery.py`, under the feature `lab-worker-loss-redelivery`, runs these steps
against the scheduler over the store double and the local object store with a 100 millisecond lease and two
workers, and reads both counters through `GET /metrics`. The deployment repository's
`tests/unit/ci_lab/test_chaos.py` pins the rendered drill: nothing by default, the Role rules and
binding, the policy's match and label checks, and the Job's single run, script, selector and
security context.

### Verify a redelivery

The Job:

```bash
kubectl -n ci-lab get job ci-lab-chaos
kubectl -n ci-lab logs job/ci-lab-chaos
```

A Job that killed a worker completes and logs the deletion of one worker pod. A failed Job's log
names its cause, as the [troubleshooting table](#worker-loss-troubleshooting) lists.

The scheduler's reaps, two minutes after the kill:

```bash
kubectl -n ci-lab logs deploy/ci-lab-scheduler --since 10m | grep --line-buffered -E '^reaped '
```

The counters, read once before the merge and again after the reap, from the scheduler or from
Prometheus once the ServiceMonitor's scrape, every 3 minutes with a 170 second timeout, follows it:

```bash
curl -fsS http://<scheduler>:9108/metrics | grep -E '^ci_lab_units_(redelivered|lost)_total '
```

```promql
ci_lab_units_redelivered_total
ci_lab_units_lost_total
```

`ci_lab_units_redelivered_total` rises by at least one, from 0 when the scheduler has reaped nothing
since it started. `ci_lab_units_lost_total` keeps its value. Both counters live in the scheduler
process and restart from zero with it, so a scheduler restart between the two reads voids the
comparison.

The check runs of the graded head, one call:

```bash
gh api "repos/<owner>/<repo>/commits/<sha>/check-runs" --paginate \
  --jq '.check_runs[] | select(.name | startswith("lab/")) | "\(.name) \(.status) \(.conclusion)"'
```

Each `lab/<gate>` name and `lab/required` appears once, `completed`, with the grade's conclusion.

### Drain a node without a redelivery

Every other way a worker pod ends drains its units: a rollout, a KEDA scale down, a
`kubectl delete pod` without `--grace-period`, or a node drain. Each sends SIGTERM and waits for the
pod's termination grace, 2100 seconds (`worker.terminationGracePeriodSeconds`). The worker stops
leasing, keeps heartbeating its running units, delivers each one and exits, so no lease expires and
`ci_lab_units_redelivered_total` stays flat. A unit still running when the grace ends is abandoned;
its lease expires and it is redelivered as the drill's units are. The worker runs under `tini`, not as
PID 1, which drops a SIGTERM it has no handler for: a pod deleted before the worker has installed its
handler ends at once, and one deleted while it empties its work root or builds its settings stops
before its first lease, instead of leasing for the whole grace.

```bash
kubectl drain <node> --ignore-daemonsets --delete-emptydir-data
```

`--ignore-daemonsets` leaves the node cache pod, and `--delete-emptydir-data` lets the drain evict
workers, whose `work` and `temporary` volumes are emptyDir. The chart defines no
PodDisruptionBudget, so the drain evicts every worker on the node at once and returns when the last
one has delivered its units. The Deployment starts replacements on another node of the pool.
`kubectl uncordon <node>` makes the node schedulable again.

### Lower the worker floor

The KEDA ScaledObject `ci-lab-worker` sizes the worker Deployment as [Packing](#packing) describes,
and [Configuration](#configuration) lists every `elasticity` value. `elasticity.floorWorkers`, 1 by
default, is both its `minReplicaCount` and its `fallback` replicas. The fourth failed trigger read
in a row, the first to exceed `elasticity.fallbackFailures` (3), starts the fallback,
`currentReplicasIfHigher`, which holds the current workers, never fewer than the floor. A good read
sets the count back to zero. The trigger sets `ignoreNullValues` to `"false"`, so a missing
`ci_lab_slots_wanted` series counts as a failed read.

A values pull request into the deployment repository's `dev` changes the floor:

```yaml
elasticity:
  floorWorkers: 0
```

The worker count follows the floor in two steps:

1. Argo CD syncs the ScaledObject. While the wanted slots ask for fewer workers than the old
   floor, the HorizontalPodAutoscaler KEDA builds from it, `keda-hpa-ci-lab-worker`, waits out the
   300 second window, then removes two workers a minute down to the new floor. A floor of `0` lets
   KEDA remove the last worker once nothing has been wanted for its cooldown period, the KEDA
   default of 300 seconds, since the ScaledObject sets no `cooldownPeriod`.
2. The ReplicaSet picks the workers to remove. It takes any worker not yet scheduled, pending or
   not ready first, then the workers with the lowest deletion cost, so idle workers go before
   busy ones. Each removed worker drains as above.

The node count does not change: the workers run on the home lab CI pool, which no autoscaler grows
or shrinks.

Read the floor and the autoscaler KEDA builds:

```bash
kubectl -n ci-lab get scaledobject ci-lab-worker -o jsonpath='{.spec.minReplicaCount}{"\n"}'
kubectl -n ci-lab get hpa keda-hpa-ci-lab-worker
```

A floor of `0` also makes the fallback `0`. From the fourth failed read on, a Prometheus outage still
holds the workers that run, but a pool already at no workers stays there and the lab grades nothing
until the series returns.

### Worker loss limitations

- The drill deletes the first leased worker the API server lists, never a chosen one, and every
  unit that worker holds expires with it.
- The Job lists the workers when Argo CD syncs the enabling merge. A merge that lands while no
  worker holds a lease fails it, and a second run needs the disable and enable pull requests.
- The drill deletes a pod. It never cordons or drains a node; the drain path redelivers nothing.
- Both counters reset when the scheduler restarts, so a restart between the kill and the read
  loses the count. The scheduler log keeps the `reaped` lines.
- On a tie in deletion cost the ReplicaSet removes workers from the nodes running the most of them
  first, so a scale down can leave one idle worker on each of several nodes.

### Worker loss delivery evidence

The deployment repository's pull request 1907 delivered the drill and `test_chaos.py`. Pull request
[#12445](https://github.com/the-cloud-clockwork/agentihooks/pull/12445) added
`test_redelivery.py`. A live run on the deployed lab, with a counter rise after the drill, has no
recorded evidence on this page.

### Worker loss troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| The Job fails and logs `no lab worker holds a lease` | No Running worker carried the deletion cost annotation when the Job ran | The custom columns query in [Run the drill](#run-the-drill); disable the drill, then enable it again while units run |
| The Job fails with `Forbidden` and `the chaos account deletes only lab worker pods` | The pod the Job chose lacks a worker selector label, or one differs | `kubectl -n ci-lab get pod <pod> --show-labels` against the three worker labels |
| The Job fails with `cannot list resource "pods"` or `cannot delete resource "pods"` | The Role or RoleBinding is missing, or the Job ran before its sync wave applied them | `kubectl -n ci-lab get role,rolebinding ci-lab-chaos`; the Application's sync status |
| Argo CD cannot apply the ValidatingAdmissionPolicy | The cluster serves no `admissionregistration.k8s.io/v1` ValidatingAdmissionPolicy | `kubectl api-resources --api-group=admissionregistration.k8s.io` lists `validatingadmissionpolicies` on Kubernetes 1.30 or newer |
| `ci_lab_units_redelivered_total` stays flat after the kill | The lease has not expired yet, the scrape has not run since, or the worker held no lease | Wait until five minutes after the kill or after the scheduler's last start, whichever is later; then the `reaped` lines in the scheduler log |
| `ci_lab_units_lost_total` rises and the grade is neutral | The killed unit had already spent its lost retry on an earlier crash or loss | `lab.retry.lost` in `delivery.yaml`; grade it again with `agentihooks ci lab rerequest` on the neutral check run url, as [Rerequest a lab check](#rerequest-a-lab-check) describes |
| A second worker dies after the drill | The finished Job was deleted by hand, and self heal created it again | Disable the drill by pull request; never delete the Job |

## Lab head intake

The lab learns which heads to grade from `agentihooks github-webhook`, the GitHub webhook receiver
in `scripts.hub.github_webhooks`. `scripts.ci_lab.webhooks` turns each head it hears of into an
envelope typed `ci.lab.head.<event>`, and the receiver publishes it on the bus stream
`AGENTIHOOKS-CI-LAB-HEADS`, which holds `ci.lab.head.>`. The receiver records lab heads only when
both of these hold:

1. **The stream exists.** A bus opened with provisioning on creates it after the events stream; the
   hub's root bus does so when it starts. The receiver opens its bus with provisioning off whatever
   `AGENTIHOOKS_BUS_BIND` says, so it never creates the stream and publishes to it by name.
   [Subjects and streams per swarm](swarm-bus-scope.md#subjects-and-streams-per-swarm) describes
   the stream itself.
2. **The receiver holds `AGENTIHOOKS_CI_LAB_NOTICE_SECRET`.** Without it the receiver still
   verifies GitHub deliveries and records their pull request observations, but records no lab head
   from any route and answers `404` on `/lab/head`.

### Heads it records

| Source | Recorded when | Subject | `head` and `base` | `actor` |
|---|---|---|---|---|
| `push` delivery on `/github` | The `dev` branch moved; a push to any other branch outside the plant prefix, a deleted branch, a push whose `before` is all zeros, or a tag records nothing | `ci.lab.head.push` | `after` and `before` | The delivery's sender |
| `push` delivery on `/github` to a plant branch | A branch under `refs/heads/diffcheck/lab-plant-` (`scripts.ci_lab.webhooks.PLANT_PREFIX`) moved; a deleted branch records nothing | `ci.lab.head.plant` | `after`, and an empty base whatever `before` says | The delivery's sender |
| `pull_request` delivery on `/github` | The action is `opened`, `synchronize`, `reopened` or `closed` | `ci.lab.head.pull_request` | The pull request's head and base SHA | The pull request's author |
| `merge_group` delivery on `/github` | The action is `checks_requested` | `ci.lab.head.merge_group` | The group's `head_sha` and `base_sha` | The delivery's sender |
| `check_run` delivery on `/github` | The action is `rerequested` and the check's name starts with `lab` | `ci.lab.head.check_run` | The run's `head_sha`, and the base of its first pull request, empty when it has none | The delivery's sender |
| Signed notice on `/lab/head` | Every valid notice without an `action` | `ci.lab.head.notice` | As the notice names them | As the notice names it |
| Signed rerequest notice on `/lab/head` | A valid notice whose `action` is `rerequested` and whose `pull_number` is a positive whole number | `ci.lab.head.check_run`, the head a GitHub rerequest of the check records, with the pull request number | As the notice names them | As the notice names it |

The scheduler records completed checks on one thread beside its pass (`BusInbox.beside`), since about 200 of them took
ten seconds of a pass. Only a passed gate check, described next, is read inside the pass, so its commit is taken in at
once. A check is acknowledged once it is recorded; one that fails is named as `lab check <id> is not recorded` and
delivered again after 30 seconds, five times at most. While 300 checks (`beside.WAITING`) wait for that thread, intake
fetches no further batch.

`ServiceUnavailableError` ends only intake; `BusInbox.heads` raises the kept error before another pull after `inbox.UNAVAILABLE_S` (120 seconds) without a successful fetch.

The receiver also records every completed check run as `ci.lab.head.check_completed`, for the
[shadow comparison](#shadow-comparison). The scheduler reads the passed `lab-authority` job of GitHub
Actions among them as a gate head: a gate run on `dev` asks for a grade of the commit its title names
(`Tests of <commit> since <base>`), or of its own head when the title names none, and the
check's sender is the actor the trust list judges. The check's `details_url` names the run, whose title
`scripts.ci_lab.gate_runs` reads from GitHub. When GitHub does not answer, the scheduler prints
`lab check <id> waits` and reads the event again at its next delivery. When it refuses the read or its token mint for a
rate limit, a 429 or a 403 that says the allowance is used up, names a time to retry or says rate limit, the scheduler
prints `lab check <id> waits until <time>: <request> answered <status>`, hands the event back to the bus until that time
and reads no run before it; a limit that names no time counts for one minute. The second,
third and fourth delivery of a check wait at least 3, 15 and 63 minutes, so its five deliveries outlast an hour. When it refuses the read for any other
reason, the event is terminated and the gate gets no lab grade. An event recorded without a link to
its run is graded on the check's own head. The receiver keeps that link for every GitHub Actions check of
a run on `dev`, so the shadow recorder reads each of them on the commit its gate run graded. The scheduler
reads each run once, and asks once per pass for a run GitHub does not answer for; a gate that names another commit finds no check there and fails.
The same title names the base, and the lab grades against it whatever `main` promoted since. The waiting head keeps
it as `named_base`, and a second gate of a waiting head that names another base, or none, replaces the first. A title
that names no full commit as base, or an event without a link to its run, takes the dev revision `main`
names as promoted.

A gate head is graded in the pull request tier, so its checks post as `lab/<gate>` for the gates the
promoted revision lists, against the same base the gate run compares with. It builds no mutation
unit. A head `dev` does not reach, a head that does not follow its base or is that base, or, when the run
names no base, a `main` that names no graded revision gets no grade, and the scheduler
prints `cannot resolve the promoted base of gate head`. When git or the App token cannot answer the read of that base, the gate waits with an empty base and each
start reads it again, under the limit of [unanswered fetches](#test-units), whose tenth in a row
refuses the gate with that same line as its reason.
The gate's verdict job and `shadow report --gate <gate> --event workflow_dispatch` count a lab check
only when its summary names the gate run's base, and read it on the commit the run's title names, so the shadow grade of the same push never stands in
for it.

A pull request head also carries `lane` in its envelope data: the pull request's head branch, or
`owner:branch` for a pull request from a fork (`scripts.ci_lab.webhooks.pull_lane`). The scheduler
keys the head's lane on it, so a newer head of the pull request supersedes the older one. A push
head carries `dev` as its lane, the only branch a push is recorded for, so a newer push to `dev`
replaces the one waiting and starts once the grade of the one before it has ended: the lab finishes
the test and static units of the dev head it grades, [ends its pending mutation units](#scheduler-loop),
and at four hours every pending unit, then takes the newest. A repository holds at most one waiting head of a push
to `dev`. A push to `dev` and a pull request head also carry `sent_ms`, the time GitHub states for
them: `pushed_at` of the repository or `updated_at` of the pull request. The scheduler keeps the
newest one per repository, lane and pull request number at
`agentihooks-ci:order:<repository>|<lane>|<number>` for seven days and prints `left out <head> on
<lane>` for an older event, a close included, so a late repeat of an older push replaces neither the
waiting head nor the live grade. Equal times are both taken. A rerequested check is ordered by the
time its envelope was recorded, and the same envelope again asks for no second grade. No other
head carries the lane key, and the scheduler reads an envelope without it as before. A `closed` head
asks for no grade: it names the lane whose work the scheduler ends, described in
[Scheduler loop](#scheduler-loop).

The receiver records each head the table names whoever its actor is, and every other GitHub
event records no head. A completed `check_suite` delivery of GitHub Actions records no head either;
it ends the swarm waits on its run, as
[When a wait on Actions runs ends](../pillars/swarm.md#when-a-wait-on-actions-runs-ends) describes. `scripts.ci_lab.intake.admit` keeps only heads whose actor is on the
runner trust list (`.github/workflows/trusted-actors.json`) as grade requests, and the scheduler
applies it to every head it reads. A pull request head's actor is its author rather than the sender,
so a trusted user reopening an untrusted author's pull request yields no grade request.

A delivery the receiver cannot read answers `400`. A missing field that the pull request
observation of a `pull_request` or `check_suite` delivery reads answers before anything is
recorded. With lab intake on, a missing field that only a head row reads answers after the pull
request observations were recorded.

Each head is one envelope:

| Field | Value |
|---|---|
| `id` | SHA-256 of the head's fields, so one head event always has one id |
| `type` | Its subject, `ci.lab.head.<event>` |
| `swarm` | `ci-lab` |
| `entity` | `head` |
| `key` | `<repo>@<head>`; GitHub deliveries give `repo` as the repository's `html_url` |
| `version` | `0` |
| `time` | Milliseconds since the epoch when the receiver built it |
| `author` | The actor |
| `data` | `event`, `repo`, `head`, `base`, `actor` and `action` (`pushed` for a push or a notice, `rerequested` for a rerequest notice, else the delivery's action) |

The bus sends each envelope with its id as `Nats-Msg-Id`, and the stream drops a repeated id inside
its duplicate window, the bus dedupe window of two minutes. A GitHub redelivery of the same push,
or a notice sent twice, inside that window is stored once.

### Receiver environment

`agentihooks github-webhook [--host 127.0.0.1] [--port 8790]` reads:

| Name | Required | Meaning |
|---|---|---|
| `AGENTIHOOKS_GITHUB_WEBHOOK_SECRET` | yes | Verifies `X-Hub-Signature-256` on `/github`. Unset, the receiver prints `agentihooks github-webhook: AGENTIHOOKS_GITHUB_WEBHOOK_SECRET must be set to verify GitHub webhooks` and exits 2 |
| `AGENTIHOOKS_CI_LAB_NOTICE_SECRET` | no | Turns lab intake on and verifies `X-Hub-Signature-256` on `/lab/head`. Unset or empty, lab intake is off as above |
| `AGENTIHOOKS_BUS`, `AGENTIHOOKS_BUS_URL`, `AGENTIHOOKS_BUS_CREDENTIALS` | in a cluster | The bus backend, its address and the receiver's NATS credential |

The receiver reads both secrets once at start, so a changed value reaches it only through a pod
restart.

### Send a head notice

A head notice tells the lab about a head without waiting for GitHub. It is `POST /lab/head` with a
JSON body, signed the way GitHub signs a delivery but with the lab notice secret: the
`X-Hub-Signature-256` header carries `sha256=` and the hex HMAC-SHA256 of the raw body.

| Body field | Meaning |
|---|---|
| `repo` | The repository URL. Use its `https://github.com/<owner>/<repo>` form so the key matches the one GitHub deliveries give the same head |
| `head` | The head commit SHA |
| `base` | The base commit SHA |
| `actor` | The GitHub login that pushed |

All four must be non empty strings. A notice that also names `action` must name `rerequested` with a
positive whole `pull_number`, as [Rerequest a lab check](#rerequest-a-lab-check) describes; other
fields are ignored. From a pod inside the cluster that has
`python3` and `curl`:

```bash
body='{"repo":"https://github.com/<owner>/<repo>","head":"<head sha>","base":"<base sha>","actor":"<login>"}'
digest="$(printf '%s' "$body" | python3 -c 'import hashlib, hmac, os, sys; print(hmac.new(os.environb[b"AGENTIHOOKS_CI_LAB_NOTICE_SECRET"], sys.stdin.buffer.read(), hashlib.sha256).hexdigest())')"
curl -sS -o /dev/null -w '%{http_code}\n' -X POST \
  -H "X-Hub-Signature-256: sha256=$digest" -H 'Content-Type: application/json' \
  --data-binary "$body" \
  http://agentihooks-swarm-github-webhook.agentihooks-swarm.svc:8790/lab/head
```

Sign the exact bytes you send; JSON serialized again after signing no longer matches. The signer
reads the secret from its environment, so the value never appears in a process argument list.

| Answer | Meaning |
|---|---|
| `200` | The head was published, or the stream already held it inside the duplicate window |
| `400` | The body is not JSON, one of the four fields is missing, empty or not a string, or the notice names an `action` other than `rerequested` or a rerequest without a positive whole `pull_number` |
| `401` | The signature header is missing or does not match the lab notice secret |
| `404` | Lab intake is off, or the path is neither `/github` nor `/lab/head` |
| `411` | `Content-Length` is missing or not a number |
| `413` | The body is over 25 MiB |
| `503` | The publish failed; the receiver logs `hub: GitHub webhook could not record the event` with the traceback |

Each request also logs `github-webhook: delivery <X-GitHub-Delivery> event <X-GitHub-Event> answered <code>`
on standard error; a notice carries neither header, so both print `None`.

Requests carrying `X-GitHub-Delivery` also retain one short answer record in the existing
`hub-github` bus state store. The record contains only delivery, event, repository, head,
answer and time (Unix seconds). Payloads and signatures are never stored. Repository and head
are empty when the body has no recognized repository name or commit hash. Records are
spread by delivery name over many small keys, at most eight records each: 512 keys for `check_run`
deliveries and 2,048 for every other event, so a flood of check runs pushes no other answer out. A
ninth record in a key replaces its oldest one, and another answer for the same name replaces its
record. At the load of 29 December 2026, about 6,700 deliveries an hour of which 400 are no check
run, an answer lasts more than a day, and that of a check run about half an hour.
Lookup excludes records seven days old, and each write prunes expired records. The backing
bucket retains its existing history policy; this is a bound on the searchable collection,
not a physical erasure promise for old bus revisions. Notices without a delivery header keep
the standard error log only. A failed audit write changes no answer: the receiver logs
`github-webhook: could not retain delivery answer` and that delivery has no record.

Read an answer after a receiver replacement with its existing bus configuration and credentials:

```bash
agentihooks github-webhook --delivery <X-GitHub-Delivery>
```

This command starts no HTTP listener and needs no webhook signing secret. It prints the
six fields as JSON and exits zero when found; an absent or expired delivery prints `null`
and exits one. Storage failures fail the command. No old pod log is needed once the delivery
was received by a version that retains answers.

The deployment's public ingress routes only `/github`. A notice reaches the receiver's Service on
port 8790 from inside the cluster, where the receiver's network policy admits the pod network.

`agentihooks swarm <slug> publish` sends one notice after each push to origin. Its body names the
origin in the `https://github.com/<owner>/<repo>` form, the pushed head, the head's merge base with
`origin/dev` and the actor below, signed as above. The publish result records the receiver's status
as `lab_notice`, or `0` when the send failed. Without all three settings nothing is sent and
`lab_notice` is absent. A send the receiver refuses, or that cannot reach it, prints
`lab head notice for <head> was not accepted: <error>; the push stands` on standard error, records
`lab_notice` `0` and leaves the push in place.

| Name | Meaning |
|---|---|
| `AGENTIHOOKS_CI_LAB_NOTICE_URL` | The receiver's `/lab/head` address, such as `http://agentihooks-swarm-github-webhook.agentihooks-swarm.svc:8790/lab/head` |
| `AGENTIHOOKS_CI_LAB_NOTICE_SECRET` | The lab notice secret the receiver verifies with |
| `AGENTIHOOKS_CI_LAB_NOTICE_ACTOR` | The GitHub login the notice names. It must be on the trust list, or the scheduler records the head without grading it |

### Rerequest a lab check

A `lab/<gate>` check the lab posted `neutral` lost a unit and holds no verdict for it. Grade its
head again with its check run url:

```bash
agentihooks ci lab rerequest https://github.com/<owner>/<repo>/runs/<check run id>
```

The command reads the check run with the caller's GitHub token, which needs only Checks read. It
refuses a check that is not `lab/<gate>`, did not conclude `neutral`, names no open pull request,
or whose pull request moved to another head, and exits `1` with the reason on standard error; a
check run not named by that url form exits `2`. Otherwise it posts a notice signed as above, with
the repository as the `html_url` GitHub returns for the check run spells it, the head, the pull
request's base, the actor, `action` `rerequested` and the pull request's number, using the three
settings `publish` uses. It prints
`lab rerequest of <head> for pull request <number> answered <status>` and exits `0`, or exits `1`
when the receiver refuses or cannot be reached.

The receiver records the notice as the `check_run` head a GitHub rerequest of the check records,
so the scheduler grades it as a rerequested check run: under `<run>-<now_ms>`, rerunning the units
that ended without a verdict and reusing the finished jobs that hold one, as the
[Scheduler loop](#scheduler-loop) describes. An identical rerequest inside the two minute duplicate
window is stored once.

A rerequest through GitHub, by the Re-run button or the REST rerequest endpoint, never reaches
the lab. GitHub lets only the App that owns a check run rerequest it, with Checks write, and sends
the `rerequested` check run only to that App's webhook. The lab's App subscribes to no webhook
event, and the organization webhook that feeds `/github` receives only `created` and `completed`
check runs. An agent's installation token holds Checks read and gets
`403 Resource not accessible by integration`. A gh login, an OAuth or classic personal token, cannot
use the endpoint at all.

| Symptom | Cause | Action |
|---|---|---|
| `ci lab rerequest: set AGENTIHOOKS_CI_LAB_NOTICE_URL, AGENTIHOOKS_CI_LAB_NOTICE_SECRET and AGENTIHOOKS_CI_LAB_NOTICE_ACTOR to reach the lab` | The session lacks a notice setting | Run it in a hive session, which holds all three |
| `ci lab rerequest: the lab receiver did not accept the notice: <error>` | The receiver is out of reach from outside the cluster, refused the signature (`401`) or could not publish (`503`) | Run it inside the cluster; read the receiver's `answered <code>` line for the request |
| `ci lab rerequest: pull request <number> moved on to <sha>, which grades on its own` | The pull request has a newer head | Read the newer head's lab checks |
| Exit `0` and no new check run appears | The actor is not on the trust list, or the notice repeated one inside the duplicate window | Compare `AGENTIHOOKS_CI_LAB_NOTICE_ACTOR` with `.github/workflows/trusted-actors.json`; search the scheduler log for `untrusted <actor> head <sha>` |

### Push a head to the lab remote

The lab remote is a git endpoint beside the scheduler; [Lab remote service](#lab-remote-service)
covers where it runs, how it authenticates, its token and the client settings. Its post receive hook,
`python -m scripts.ci_lab.remote.post_receive`, turns each pushed `refs/grade/*` head into a
`ci.lab.head.notice` envelope on the same stream, and prints the head's grade url to the pusher:

```text
$ git push -o branch=<branch> lab HEAD:refs/grade/<task>
remote: lab grade: http://<lab host>:9108/grades/<sha>
```

A swarm agent makes this push with `agentihooks swarm <slug> publish --via lab`, which then waits on
the url before it pushes origin; see [Publishing through the lab](../pillars/swarm.md#publishing-through-the-lab).
[Workspaces that carry the lab remote](#workspaces-that-carry-the-lab-remote) covers where the `lab`
remote comes from.

The url is the scheduler's [`/grades/<sha>`](#grades-of-a-commit) route on the metrics port of the host of
`CI_LAB_URL`, built by `scripts.ci_lab.contract.grade_url` as every grade link the lab prints. The swarm
reads it on port `9108` of its host, whatever port it names. The envelope carries the
pushed `ref` and the `branch` push option, which becomes the head's scheduler lane when the
envelope names no `lane`. Its id covers
both, so the same head pushed again with another branch or to another grade ref is a new head
event. The base is the `-o base=<sha>` push option, else the head's first parent. The hook runs
after git writes the refs, so it cannot turn a push away. The remote's pre receive hook refuses refs
outside `refs/grade/*`. A deleted grade ref, or a root commit pushed without `-o base`, prints
`lab remote: <ref> is not graded` and publishes nothing.

GitHub does not hold a head pushed only to the lab remote, so the scheduler, the relay and the
worker fetch it from there. The scheduler and relay mirrors fetch a sha from the GitHub repository
first and, when that fetch fails, from the lab remote `AGENTIHOOKS_LAB_REMOTE` names, but only
when that URL names the same repository. The node cache fills the worker's node mirror from GitHub,
so a worker whose node mirror lacks the sha fetches it from the lab remote into its pod store
before it cuts the tree, but only when `CI_LAB_REPOSITORY` names the repository the lab URL names.
Git gets `AGENTIHOOKS_LAB_REMOTE_TOKEN` as the basic password of the user `lab` for that URL alone,
through its environment config, and no store or log keeps it. Worker units run with the sandbox
whitelist alone, so no unit sees the token. A grade of a head pushed
to a `refs/grade/*` ref keeps the ref and records each check's status and conclusion. It posts no
GitHub check run; the relay has them posted once it has pushed the head. The relay's push token asks
for contents write and workflows write, so a relayed branch that changes workflow files is
accepted.

The relay sends each check run as a `lab-check` repository dispatch with an App token holding
contents write, because the lab's App holds no checks write. The dispatch carries the head sha, the
check run name, its status, conclusion, details link and output. The output takes at most half of
GitHub's check run text limit, counted as the characters it takes in the JSON body with its escapes,
and its failed unit log tails at most half of that, because GitHub refuses a dispatch body of 64 KB
or more and a full limit listing of a large grade, or log tails full of escaped characters, passes
it. The `Lab check` workflow
(`.github/workflows/lab-check.yml`) runs on that dispatch with `contents: read`, mints an installation
token of the tcc-main-ci App, the lab App whose slug `AGENTIHOOKS_LAB_APP` names for the lab verdict,
for its own repository with checks write only, and runs `python -m scripts.ci_lab.checks` with that
token as `LAB_APP_TOKEN`. That entry reads the dispatch from the event file, refuses a head that is
not a full sha, a name outside `lab/` and `lab-shadow/` and a bad status or conclusion, and posts as
the lab App, so the lab verdict counts the relayed run; the workflow token never reaches it.
`Checks` takes `LAB_APP_TOKEN` whenever it is set, else `GITHUB_TOKEN` whenever `GITHUB_ACTIONS` is
`true`, and keeps the App token everywhere else. The post is an upsert: it lists
the head's check runs of that name and advances the one whose external id is `lab:<sha>`, else
creates it, stamping a completed run with its completed time. Every dispatch and every rerun for one
head and name therefore leaves one check run, and the workflow's concurrency group per head sha
queues runs of that head behind each other without cancelling any. Its post job also waits on the
shared hosted lane group, as the branch lane gate requires of every new workflow job. GitHub runs a repository
dispatch workflow only from the default branch, so a change to the workflow or the entry takes
effect once promotion carries it to `main`.

```bash
gh api "repos/<owner>/<repo>/commits/<sha>/check-runs?check_name=lab/<gate>" --jq '.total_count'
```

| Name | Meaning |
|---|---|
| `CI_LAB_REPOSITORY` | The repository URL the head belongs to, in the `https://github.com/<owner>/<repo>` form GitHub deliveries use |
| `CI_LAB_REMOTE_ACTOR` | The actor every pushed head is recorded under. It must be on the trust list, or the scheduler records the head without grading it |
| `CI_LAB_URL` | The lab scheduler address a hive and the workstation can reach, whose host the grade url names on port `9108` |
| `AGENTIHOOKS_BUS`, `AGENTIHOOKS_BUS_URL`, `AGENTIHOOKS_BUS_CREDENTIALS` | The bus the hook publishes on, opened with provisioning off |

### Workspaces that carry the lab remote

An agent pushes to the lab through a git remote named `lab`. The workstation, hives and swarm v2
workspaces add that remote by themselves when two variables are set where the workspace is made:

| Name | Meaning |
|---|---|
| `AGENTIHOOKS_LAB_REMOTE` | The lab remote URL, such as `http://<lab host>/agentihooks.git`. Unset or empty, no workspace gets the remote |
| `AGENTIHOOKS_LAB_REMOTE_TOKEN` | The token git sends as the basic password of the user `lab`. Only the name is written to git config; git reads the value from its own environment each time the lab asks |

`scripts.ci_lab.remote.checkout.carry` does the work, and `wt.sh` repeats the same steps in shell.
For a repository the URL matches, it writes two git config entries:

1. `remote.lab.url`: `git remote add lab <url>`, or `git remote set-url lab <url>` when a `lab`
   remote already exists, so a moved lab URL replaces the old one on the next pass.
2. `credential.<url>.helper`: a shell function for that URL alone. On git's `get` request it prints
   the user `lab` and the value of `AGENTIHOOKS_LAB_REMOTE_TOKEN` as the password; it answers no
   other request and stores nothing. A shell without the variable sends an empty password, which
   the lab refuses.

**Which repositories match.** The lab serves one repository per URL, so the remote goes only to the
repository the URL names. Each URL is reduced to its repository name: the last part after a `/` or
`:`, without a trailing `/` or `.git`, in lowercase. The remote is added only when the lab URL
yields a name and that name equals the name of the checkout's `origin`. When the lab URL also names
an owner, the part before the repository name in the path of a URL with a scheme or of an scp
address such as `git@host:owner/repo.git`, that owner must equal the origin's owner, in lowercase.
A lab URL with the repository at the root of its path, a local path and a `file://` URL name no
owner and match on the name alone. The host is not compared. These rules apply to both the Python
checkout helper and `wt.sh`.

| `AGENTIHOOKS_LAB_REMOTE` | `origin` | Gets `lab` in Python and `wt.sh` |
|---|---|---|
| `http://<lab host>/agentihooks.git` | `git@github.com:The-Cloud-Clockwork/agentihooks.git` | Yes, both name `agentihooks` and the lab URL names no owner |
| `http://<lab host>/the-cloud-clockwork/agentihooks.git` | `git@github.com:The-Cloud-Clockwork/agentihooks.git` | Yes, both name the owner `the-cloud-clockwork` and `agentihooks` |
| `http://<lab host>/other-owner/agentihooks.git` | `git@github.com:the-cloud-clockwork/agentihooks.git` | No, the lab URL names another owner |
| `http://<lab host>/agentihooks.git` | `https://github.com/the-cloud-clockwork/agentihooks-bundle` | No, the origin names `agentihooks-bundle` |
| unset or empty | any | No |

**Where it runs.**

| Workspace | When | Repository that gets the remote | When git fails |
|---|---|---|---|
| `wt.sh new` and `wt.sh tmp` (the `worktree` skill) | After the worktree is created, before it is leased | The primary checkout, so every worktree of that repository shares the remote and its helper | Prints `wt: the lab remote was not set in <repo>` on standard error; the worktree is still created and its path printed |
| `agentihooks swarm <slug> publish --via lab` | Before the lab push | The task worktree's repository | Refuses the publish; see [Publishing through the lab](../pillars/swarm.md#publishing-through-the-lab) |
| Swarm v2 workspace prepare (`scripts.swarm_v2.workspaces.prepare`) | When a prepare builds a new workspace, the first for a task or for a newer generation, after the bare mirror is cloned or verified and fetched. A prepare that replays the workspace already recorded for the same generation skips it | The bare mirror, so the workspace worktree cut from it shows the remote | A git that cannot start or does not finish fails the prepare with `git <command> did not finish`. A `git remote` or `git config` that exits with an error is not reported, and the mirror can lack the remote or its helper |
| The hive daemon, `agentihooks hive run` | Once at start, after it loads the operator's env files and before its first quota refresh | Every checkout under `HIVE_REPO_ROOT` (default `~/dev`): its direct children and one level into a child that is not a checkout itself | A git that cannot start or runs past 60 seconds in one checkout prints `hive: the lab remote was not set in <path>: <error>`; the daemon goes on with the next checkout. A `git remote` or `git config` that exits with an error is not reported, and the checkout can lack the remote or its helper |

The daemon carries its checkouts only at start. A checkout cloned while it runs gets the remote at
the next daemon start, the next `wt.sh new` or `wt.sh tmp` from it, or the next
`publish --via lab` in it. The daemon reads the two variables from its own environment once the
operator env files are loaded; a hive whose daemon lacks `AGENTIHOOKS_LAB_REMOTE` carries nothing.

#### Verify the lab remote

```bash
git -C <checkout> remote -v
git -C <checkout> config --get-regexp '^credential\..*\.helper$'
test -n "${AGENTIHOOKS_LAB_REMOTE_TOKEN:-}" && echo set || echo unset
```

A fresh worktree of a matching repository lists the lab beside origin:

```text
lab	http://<lab host>/agentihooks.git (fetch)
lab	http://<lab host>/agentihooks.git (push)
origin	git@github.com:The-Cloud-Clockwork/agentihooks.git (fetch)
origin	git@github.com:The-Cloud-Clockwork/agentihooks.git (push)
```

The second command prints one `credential.<lab url>.helper` line whose function names
`$AGENTIHOOKS_LAB_REMOTE_TOKEN` and holds no token. The third tells whether the shell that will push
holds the token, without printing it.

#### Troubleshooting the lab remote

| Symptom | Cause | Check |
|---|---|---|
| `git remote -v` lists no `lab` | The process that made the workspace had no `AGENTIHOOKS_LAB_REMOTE`, or the URL names another repository | <code>test -n "${AGENTIHOOKS_LAB_REMOTE:-}" && echo set &#124;&#124; echo unset</code> in that process's environment, then compare the last part of the lab URL, and the owner before it when the URL names one, with `git remote get-url origin` |
| A hive checkout lacks `lab` while a fresh worktree has it | The checkout was cloned after the daemon started, or the daemon started without the variable | Restart the daemon, or run `wt.sh new` against that checkout |
| `lab` points at an old URL | The workspace was carried before the URL changed | The next `wt.sh new`, `publish --via lab` or daemon start sets the new URL; the old URL's helper entry stays and is unused |
| A push to `lab` fails authentication | The pushing shell has no `AGENTIHOOKS_LAB_REMOTE_TOKEN`, so the helper sends an empty password, or it holds another value than the lab expects | The third verify command; set the variable in the environment the agent runs in |
| A push to `lab` fails with `Failed to connect` | The lab host is not reachable from this machine | `git ls-remote lab` from the same host lists the lab's grade refs once the host reaches the lab; until then, publish without `--via lab` |
| `wt: the lab remote was not set in <repo>` | `git remote` or `git config` failed in the primary checkout, for example on a locked config file | Run `git -C <repo> remote -v`; the next `wt.sh new` tries again |

### Guards on a lab push

A `git push` to `lab` is a push for every guard, and the guards read its `branch=` push options as
the branches it writes, because the relay writes them on GitHub once the grade is green.

| Guard | A push to `lab` |
|---|---|
| Prepush guard | Needs the committed `HEAD` to pass `python -m scripts.ci_prepush`, as a push to origin does, in a repository that has that module. The guard skips the value of `-o` and `--push-option` when it reads the remote |
| [One push gate](../pillars/swarm.md#pushing-while-checks-run) | Held under the same conditions as a push to origin when one of its `branch=` options names the task's recorded branch, or any `branch=` option when the task records none. A lab push with no `branch=` option relays nothing and is never held |
| [Panic](../pillars/swarm.md#publishing-under-panic-mode) | Spared only when every branch its `branch=` options name is a registered fix, or, with no such option, when the checked out branch it grades is one; git config must not route the push elsewhere, as for any spared push |
| `push-stop` gate | Counts only `origin`: a commit is unpushed until an `origin` remote branch holds it, so a head pushed only to the lab still holds the session's stop |

```bash
git push -o branch=engineer-a lab HEAD:refs/grade/t1   # writes engineer-a once green: judged like a push of engineer-a
git push lab HEAD:refs/grade/t1                         # relays nothing: one push gate passes it
```

### Provisioning in the deployment

The deployment repository wires the secret in `k8s/manifests/agentihooks-swarm/github-webhook.yaml`,
added by pull request 1775 of the deployment repository, merged on 16 November 2026. The stream
needs no manifest: it came with agentihooks pull request #11427 and the hub creates it as above.

1. A `Password` generator, `agentihooks-ci-lab-notice`, makes a 48 character value with 8 digits
   and no symbols.
2. A `PushSecret`, `agentihooks-ci-lab-notice`, writes that value to the OpenBao key
   `k8s/agentihooks-ci-lab-notice`, property `secret`, through the `openbao` ClusterSecretStore.
   `updatePolicy: IfNotExists` writes only while the key is absent, so the value is generated once
   and its hourly resync leaves it alone. `deletionPolicy: None` keeps the key when the PushSecret
   is deleted.
3. The receiver's `ExternalSecret`, `agentihooks-swarm-github-webhook`, reads the key every five
   minutes into the Secret of the same name as `AGENTIHOOKS_CI_LAB_NOTICE_SECRET`, beside the
   webhook secret, the bus address and the bus credential.

```yaml
apiVersion: external-secrets.io/v1alpha1
kind: PushSecret
metadata:
  name: agentihooks-ci-lab-notice
spec:
  refreshInterval: 1h
  updatePolicy: IfNotExists
  deletionPolicy: None
  secretStoreRefs:
  - name: openbao
    kind: ClusterSecretStore
  selector:
    generatorRef:
      apiVersion: generators.external-secrets.io/v1alpha1
      kind: Password
      name: agentihooks-ci-lab-notice
  data:
  - match:
      secretKey: password
      remoteRef:
        remoteKey: k8s/agentihooks-ci-lab-notice
        property: secret
```

The receiver's ExternalSecret carries the value under its template data and reads it from the same
key; only the lab notice lines are shown:

```yaml
apiVersion: external-secrets.io/v1beta1
kind: ExternalSecret
metadata:
  name: agentihooks-swarm-github-webhook
spec:
  target:
    template:
      data:
        AGENTIHOOKS_CI_LAB_NOTICE_SECRET: "{{ .lab_notice_secret }}"
  data:
  - secretKey: lab_notice_secret
    remoteRef:
      key: k8s/agentihooks-ci-lab-notice
      property: secret
```

The swarm chart's `githubWebhook.secretName` names that Secret. The receiver Deployment loads the
whole Secret with `envFrom` and carries a `secret.reloader.stakater.com/reload` annotation naming
it, so a change to the Secret restarts the receiver with the new value:

```yaml
githubWebhook:
  enabled: true
  secretName: agentihooks-swarm-github-webhook
```

The receiver's NATS user, `swarm-github-webhook` in the deployment repository's
`k8s/values-overlays/agentihooks-swarm-nats/users.yaml`, may publish `ci.lab.head.*`. That
wildcard matches one token after `ci.lab.head`, which covers every subject in
[Heads it records](#heads-it-records).

The deployment repository's `tests/unit/swarm_nats/test_lab_notice.py` holds the ExternalSecret key
and its OpenBao reference, the PushSecret's `IfNotExists` and `None` policies, its store and
generator, and a generated length of at least 48.

To replace the value, write the new one to the same OpenBao key and property. The PushSecret leaves
an existing key alone, the ExternalSecret copies the new value within five minutes, and the reload
annotation restarts the receiver. Every notice sender needs the same value.

### Verify

{% raw %}
```bash
kubectl -n agentihooks-swarm get pushsecret agentihooks-ci-lab-notice
kubectl -n agentihooks-swarm get externalsecret agentihooks-swarm-github-webhook
kubectl -n agentihooks-swarm get secret agentihooks-swarm-github-webhook --template='{{range $k,$v:=.data}}{{$k}} {{end}}'
```
{% endraw %}

The PushSecret reports `Synced`, the ExternalSecret reports ready, and the key listing names
`AGENTIHOOKS_CI_LAB_NOTICE_SECRET`. It prints key names only, never values.

```bash
kubectl -n agentihooks-swarm logs deploy/agentihooks-swarm-github-webhook --since=1h | grep answered
```

A push to a repository whose webhook reaches the receiver logs `event push answered 200`. With a
NATS credential that may read the stream, such as the hub's, list the stream and read its latest
pushed head:

```bash
nats --server "$AGENTIHOOKS_BUS_URL" --creds <credential file> stream info AGENTIHOOKS-CI-LAB-HEADS
nats --server "$AGENTIHOOKS_BUS_URL" --creds <credential file> stream get AGENTIHOOKS-CI-LAB-HEADS --last-for ci.lab.head.push
```

The receiver's own credential publishes only and cannot run these. The acceptance recorded on the
deployment pull request on 16 November 2026, after its promotion run 43811275374, is this check:
the PushSecret `Synced`, a 48 byte key in the receiver Secret, two push deliveries answered `200`,
and `ci.lab.head.push` at stream sequence 9 for an agentihooks head pushed by
`github-merge-queue[bot]`.

### Reconciliation

GitHub does not deliver a refused webhook event again, so a head whose delivery the receiver could
not record (a `503`, above) is otherwise never graded. On its first pass and then every two minutes
(`scripts.ci_lab.reconciliation.CADENCE_MS`), the scheduler lists the open pull requests of each
repository it serves and takes in a pull request head event for each one that is a candidate: its
pull request was updated within the last hour (`RECENT_MS`), the lab holds no waiting entry, no live
grade and no evidence marker for the head, and the head's commit was committed within the last day
(`FRESH_MS`). At most four heads (`PER_PASS`) are taken in by one reconciliation, the most recently
updated first; the rest wait for a later pass. A reconciled head goes through the same intake as a
webhook head, and the scheduler prints `reconciled <head> of <repo>#<number>: no head event reached
the lab` before the usual `received <head> on <lane>` line. A listing or a commit read that fails is
named in one line, `cannot list the open pull requests of <repo>: <error>` or `cannot read the commit
<head> of <repo>: <error>`, takes in nothing for that repository or that head, and is tried again at
the next reconciliation.

The service runs the search on one thread beside the pass, one search at a time, so a slow GitHub answer holds no
pass. The first pass after it ended takes in what it found and asks once more whether the lab knows each
head, since its event may have arrived meanwhile. A newer head of the same lane stays. The two minutes
count from the start of a search, and none starts while one runs.

The same reconciliation lists the plant branches of each served repository (`webhooks.PLANT_PREFIX`),
since a plant has no pull request. A plant head is a candidate when it was pushed within the last day
and the lab does not know it, by the same rule as above. Its push time and actor come from GitHub's
activity of the branch, because a plant commit is dated 2000 and a branch names no actor, so the push
of an actor the lab does not trust is still refused. At most four plant heads are taken in by one
reconciliation, the newest push first, beside the four pull request heads. A push is read once while
its head stays listed, at most twenty (`PLANT_READS`) in one reconciliation; the first read that fails
ends the reads of that reconciliation, prints `cannot read the push of <head> to <ref> of <repo>:
<error>`, and is tried after the others at the next. The line of a reconciled plant names no pull
request number, and its lane is the head, as for a delivered plant push. A failed listing prints
`cannot list the plant branches of <repo>: <error>`.

The same reconciliation lists the gate runs in progress on `dev` of each served repository, one request
each, since the completed `lab-authority` check is the only event that marks the start of a gate run: one GitHub
never sent, the receiver lost, or the scheduler ended because GitHub refused the read of its run would
leave the gate without a grade. A run that started at least three minutes ago (`ASKED_MS`) and whose
head the lab holds neither waiting nor graded in the lane `gate/<head>` is taken in with the commit and
base its title names and the actor that started it. The grade of the same commit as a push to `dev`
does not count, because every gate head has one. The scheduler prints `reconciled <head> of <repo>: no
head event reached the lab`, or `cannot list the gate runs of <repo>: <error>` for a listing that fails.

The lab reconciles a head once. Each head a reconciliation takes in is remembered at
`agentihooks-ci:reconciled:<repository>|<head>`, for a gate head `<repository>|gate/<head>`, a key that expires after a day (`FRESH_MS`), the
longest its commit can stay a candidate, and a remembered head is no candidate. The key is written
once the pass has put every reconciled head through the intake, so a pass that stops inside the
intake remembers none and its heads are taken in again. A plant head whose dev merge base cannot be
resolved is not remembered either and is tried again. A head two pull requests carry is taken in
once, for the more recently updated of them. A head the scheduler then
refuses, retires or drops for an untrusted author keeps no waiting entry, grade or evidence marker,
so without that key every reconciliation would take it in and refuse it again, with a new failed
`required` check run each time, and a head whose start ends the scheduler would end it again
after every restart. The key lives in the lab's records, so a restarted scheduler keeps it.

### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| `/lab/head` answers `404` | The receiver started without `AGENTIHOOKS_CI_LAB_NOTICE_SECRET` | The Secret's key listing as above. A key in the Secret that the pod lacks means the pod predates it: `kubectl -n agentihooks-swarm rollout restart deploy/agentihooks-swarm-github-webhook` |
| Pushes answer `200` but the stream gains no head | Lab intake is off for the same reason, or the delivery names no head: a tag, a deleted branch, a closed pull request or a check whose name does not start with `lab` | [Heads it records](#heads-it-records) |
| The receiver Secret lacks the key | The PushSecret is not `Synced`, or the ExternalSecret has not refreshed | `kubectl -n agentihooks-swarm describe pushsecret agentihooks-ci-lab-notice` and the ExternalSecret's events |
| A notice answers `401` | It was signed with another value, sent without the header, or its body changed after signing | Sign the bytes sent, with the value the Secret holds |
| A notice answers `400` | A field is missing, empty or not a string, or the body is not JSON | [Send a head notice](#send-a-head-notice) |
| A GitHub delivery answers `400` while its signature is valid | The body is not JSON, or the delivery lacks a field the receiver reads; [Heads it records](#heads-it-records) says what was recorded before the answer | `kubectl -n agentihooks-swarm logs deploy/agentihooks-swarm-github-webhook` for the delivery id, then the delivery's payload in the GitHub webhook settings |
| A request answers `503` and the log shows `could not record the event` | The publish failed: the stream does not exist yet, or the NATS credential lacks `ci.lab.head.*`; GitHub does not deliver the refused event again | `stream info` as above; the hub creates the stream on its next start. On `/github` the pull request observations were recorded before the failure; a pull request head recovers at the scheduler's next reconciliation, [Reconciliation](#reconciliation) |
| A `pull_request` delivery, merge queue actions included, or a completed `check_suite` delivery answers `503` with `nats: no response from stream` in its traceback | The receiver's NATS credential allows the logical `swarm.*.pull.*`, `swarm.*.merge.*` and `swarm.*.checks.completed` subjects but not their `legacy.swarm.*` form, so its unscoped events log keeps the logical subject, which no stream holds ([Existing swarms through the subject change](swarm-bus-scope.md#existing-swarms-through-the-subject-change)). The pull request observation fails first, so the lab head of the same delivery is lost too. This was the cause on 19 November 2026 (#12458) | `/connz?auth=true` on each bus node's monitoring endpoint lists the receiver connection's publish allow list, which must name the `legacy.swarm.*` form of its eight pull, merge and checks subjects; `/subsz?test=swarm.<swarm>.pull.pushed` matches nothing. Grant them to `swarm-github-webhook` in the deployment repository's `users.yaml`, as its pull request 1911 did, then redeliver from GitHub |

## Lab remote service

The lab remote is the git endpoint that [Push a head to the lab remote](#push-a-head-to-the-lab-remote)
pushes to. It serves one bare repository, `agentihooks.git`, over git's smart HTTP protocol to
callers that hold the lab remote token. The deployment repository's `ci-lab` chart runs it beside
the scheduler in the `ci-lab` namespace, and the `ci-lab` ArgoCD Application syncs that chart from
the deployment repository's `dev` branch. Pull request 1829 of the deployment repository added it
on 19 November 2026.
That repository's `tests/unit/ci_lab/test_remote.py` renders every object below by name and runs
`serve.py` against a real bare repository to check its authentication, push and error answers.

### Where it runs

| Object | What it does |
|---|---|
| StatefulSet `ci-lab-remote` | One replica on the scheduler's image, `ghcr.io/the-cloud-clockwork/agentihooks-swarm`, so the image updater that moves the scheduler moves the remote too. It runs as user 10001 with a read only root filesystem and no service account token, and takes the scheduler's node affinity, which keeps it off the pools in the chart value `scheduler.excludedPools`. It requests 100m of CPU and 256Mi of memory and may use up to 1Gi of memory. Its `reloader.stakater.com/auto` annotation makes Reloader restart the pod when the Secret `ci-lab-remote` changes |
| Init container `init` | Runs `git init --bare /srv/git/agentihooks.git` on every start. On a repository that already exists git reinitializes it and keeps every ref and object |
| Container `remote` | Runs `python /etc/ci-lab-remote/serve.py`, listening on port 8790, named `http`. A TCP readiness probe on that port runs every 10 seconds |
| Claim `repo` | `local-path`, `ReadWriteOnce`, 20Gi, mounted at `/srv/git`. It holds the repository and the request bodies spooled during a push |
| Volume `scratch` | An `emptyDir` of at most 2Gi mounted at `/tmp` |
| ConfigMap `ci-lab-remote` | `serve.py`, `gitconfig`, `pre-receive` and `post-receive`, mounted read only at `/etc/ci-lab-remote`. The pod template carries a checksum of these files, so a change to one rolls the pod |
| Service `ci-lab-remote` | Headless, port 8790. Pods reach the remote at `http://ci-lab-remote.ci-lab.svc:8790/agentihooks.git` |
| Service `ci-lab-remote-lan` | `LoadBalancer` on the MetalLB address in the chart value `remote.lan.address`, port 80. LAN hosts reach the remote at `http://<lab remote address>/agentihooks.git`, and tailnet hosts reach the same URL through the tailnet's route to the LAN |
| NetworkPolicy `ci-lab-remote` | Admits TCP 8790 only from the ranges in the chart values `lan.sources` (the LAN and the pod network) and `remote.tailnet` (the tailnet). Egress goes only to cluster DNS, the `kube-dns` pods in `kube-system` on port 53 over UDP and TCP, and to the bus, the NATS pods in the namespace in the chart value `bus.namespace` on `bus.port` (4222). The bus route is held for the grade hook; see [Grade hook environment](#grade-hook-environment) |

The remote speaks plain HTTP on both addresses. On the LAN the token crosses the network in clear
text; the tailnet encrypts its own traffic.

### How it answers git

`serve.py` runs `git http-backend` once per request, because the image has git but no web server.
It answers one request per connection and ends a request whose client sends nothing for 300
seconds.

- **Authentication.** A request must carry the token as `Authorization: Bearer <token>`, or as
  basic credentials with the user `lab` and the token as the password. The server compares the
  header in constant time. Every other request gets `401` with an empty body and two challenges,
  `WWW-Authenticate: Bearer realm="ci-lab"` and `WWW-Authenticate: Basic realm="ci-lab"`. Git then
  asks its credential helpers, and with none that answers it stops with `could not read Username`.
- **The token stays in the server.** The server takes `CI_LAB_REMOTE_TOKEN` out of its own
  environment at start, so `git http-backend` and the hooks never receive it. An empty token stops
  the server at start with `the lab remote needs a non empty token`.
- **Reads.** A token holder lists and fetches every ref, over git protocol version 0 or 2.
- **Pushes.** The `gitconfig` the container names in `GIT_CONFIG_GLOBAL` turns on
  `http.receivepack`, advertises push options and points `core.hooksPath` at `/etc/ci-lab-remote`.
  The `pre-receive` hook refuses the whole push when any ref it updates lies outside
  `refs/grade/*`. It prints `lab remote: only refs/grade/* takes pushes, refused <ref>` for each
  such ref; no ref of that push lands and `post-receive` does not run. Git's defaults hold for the
  rest: a grade ref may be force updated or deleted, so an agent can push a rebased head to the same
  ref.
- **Push options.** Because push options are advertised, `git push -o branch=<name>` reaches the
  hooks as `GIT_PUSH_OPTION_COUNT` and `GIT_PUSH_OPTION_0`, and hook output reaches the pusher as
  `remote:` lines.
- **Pack bodies.** Git sends a pack larger than its `http.postBuffer` in chunked encoding. The
  server spools every request body to an unnamed file on the `repo` claim before it starts the
  backend, so the backend reads the whole body with its length. A push needs room on the claim for
  its spooled body as well as for the objects git keeps.
- **Errors.** A URL that names a repository other than `agentihooks.git` gets the backend's `404`.
  A backend that ends without writing its headers gets `500`.
- **Logs.** The server logs each request line and its answer code on standard error, so the pod log
  shows every `401`, `404` and `500`. Request lines carry no credentials.

The first push into the empty repository carries the whole history of the pushed head. Later pushes
leave out the objects reachable from the advertised refs the pushing clone already holds. A clone
that holds none of the lab's grade heads sends its whole history again; `git config push.negotiate
true` makes git find the commits it shares with the lab before it builds the pack.

### Grade hook environment

The `post-receive` hook runs `python -m scripts.ci_lab.remote.post_receive` from the image with the
container's environment; [Push a head to the lab remote](#push-a-head-to-the-lab-remote) describes
what it publishes and prints. It reads `CI_LAB_URL`, `CI_LAB_REPOSITORY`, `CI_LAB_REMOTE_ACTOR` and
the `AGENTIHOOKS_BUS` settings. The chart supplies them:

| Environment | Chart source |
|---|---|
| `CI_LAB_URL` | `scheduler.labUrl`, the scheduler's address on metrics port 9108, which serves `/grades/<sha>` |
| `CI_LAB_REPOSITORY` | `scheduler.repository` without its `.git` suffix |
| `CI_LAB_REMOTE_ACTOR` | `remote.actor` |
| `AGENTIHOOKS_BUS` | `nats` |
| `AGENTIHOOKS_BUS_URL` | `bus.url` |
| `AGENTIHOOKS_BUS_SCOPED` | `1` |
| `AGENTIHOOKS_BUS_CREDENTIALS` | The same named key in Secret `ci-lab-remote`, populated from `openbao.remoteNats`, property `credentials` |

The remote has its own bus login, `swarm-ci-lab-remote` in account `LAB`, allowed to publish
`ci.lab.head.notice` and subscribe to `_INBOX.>`. It uses the NetworkPolicy's bus route; the
scheduler keeps its separate `ci-lab-nats` login. A grade push publishes the head and prints its
grade URL after git writes the ref. A hook failure leaves that ref written and prints an error.
Reads never run a hook, so `git ls-remote` and fetches answer as described above.

### Token and client settings

The chart generates the token and keeps it in OpenBao, as the deployment does for the
[lab notice secret](#provisioning-in-the-deployment):

1. A `Password` generator, `ci-lab-remote-token`, makes a 48 character value with 8 digits and no
   symbols.
2. A `PushSecret`, `ci-lab-remote-token`, writes that value to the OpenBao key `k8s/ci-lab-remote`
   (`secret/k8s/ci-lab-remote`), property `token`, through the `openbao` ClusterSecretStore.
   `updatePolicy: IfNotExists` writes only while the key is absent, so the value is generated once
   and its hourly resync and every redeploy leave it alone. `deletionPolicy: None` keeps the key when
   the PushSecret is deleted.
3. The `ExternalSecret` `ci-lab-remote` reads the property every five minutes into the Secret
   `ci-lab-remote` as `CI_LAB_REMOTE_TOKEN`, and the remote container takes that key as an
   environment variable when it starts. When the Secret changes, Reloader restarts the pod, so the
   server serves the new value without a hand restart.

Every client uses two settings and passes the token by reference:

| Name | Value |
|---|---|
| `AGENTIHOOKS_LAB_REMOTE` | The lab remote URL: `http://<lab remote address>/agentihooks.git` on a host on the LAN or the tailnet, or `http://ci-lab-remote.ci-lab.svc:8790/agentihooks.git` in a pod |
| `AGENTIHOOKS_LAB_REMOTE_TOKEN` | The value of the `token` property of `k8s/ci-lab-remote` |

The chart writes neither setting outside the `ci-lab` namespace. A host takes both from an
agentihooks env file under `~/.agentihooks/`, which agentihooks loads into the sessions it
launches. The deployment repository's hive template maps neither setting; a hive gets the pair only
once both are mapped into its hive settings from the same OpenBao property, after the PushSecret has
written it. The lab mirrors in the
[Environment](#environment) table read the same pair.

### Use it

`wt.sh`, swarm v2 workspaces and the hive daemon add the `lab` remote and its credential helper
themselves when both settings are set; [Workspaces that carry the lab remote](#workspaces-that-carry-the-lab-remote)
says where and when. By hand, in an agentihooks checkout:

```bash
git remote add lab "$AGENTIHOOKS_LAB_REMOTE"
git config credential."$AGENTIHOOKS_LAB_REMOTE".helper \
  '!f() { if test "$1" = get; then printf "username=lab\npassword=%s\n" "$AGENTIHOOKS_LAB_REMOTE_TOKEN"; fi; }; f'
git config push.negotiate true
git ls-remote lab
git push -o branch="$(git branch --show-current)" lab HEAD:refs/grade/<task>
```

The helper answers git's `get` request for the lab URL alone, with the user `lab` and the token
read from the environment when git asks. Git config holds the variable's name, never its value, and
the helper stores nothing. A shell without `AGENTIHOOKS_LAB_REMOTE_TOKEN` sends an empty password,
which the lab answers `401`.

### Verify

{% raw %}
```bash
kubectl -n ci-lab get statefulset ci-lab-remote
kubectl -n ci-lab get pushsecret ci-lab-remote-token
kubectl -n ci-lab get externalsecret ci-lab-remote
kubectl -n ci-lab get secret ci-lab-remote --template='{{range $k,$v:=.data}}{{$k}} {{end}}'
kubectl -n ci-lab get service ci-lab-remote ci-lab-remote-lan
```
{% endraw %}

The StatefulSet shows `1/1` ready, the PushSecret `Synced`, the ExternalSecret ready, the key
listing `CI_LAB_REMOTE_TOKEN` and the LAN Service its external address. The key listing prints key
names only, never values.

Without kubectl or the token, a request that carries no token shows whether the server is reachable
and answering:

```bash
curl -s -D - -o /dev/null "$AGENTIHOOKS_LAB_REMOTE/info/refs?service=git-upload-pack"
```

The answer is `401` with both challenges. On 19 November 2026, with the `ci-lab` Application on the
deployment repository's merge commit `c26d2c0c`, a hive pod asking
`http://ci-lab-remote.ci-lab.svc:8790/agentihooks.git` this way got:

```text
HTTP/1.1 401 Unauthorized
Server: BaseHTTP/0.6 Python/3.12.12
WWW-Authenticate: Bearer realm="ci-lab"
WWW-Authenticate: Basic realm="ci-lab"
Content-Length: 0
Connection: close
```

and `git ls-remote` of the same URL with no credential helper exited 128 with `could not read
Username`. A timeout or a refused connection in place of the `401` points at the `Failed to connect`
row of the troubleshooting table below. That hive carried neither client setting, and the hive
template maps neither, so on that day the authenticated listing below had not yet run from a hive or
from the workstation.

From a hive and from the workstation, with the helper above set:

```bash
test -n "${AGENTIHOOKS_LAB_REMOTE_TOKEN:-}" && echo set || echo unset
git ls-remote "$AGENTIHOOKS_LAB_REMOTE"; echo "exit $?"
```

An empty repository lists nothing and exits 0. Once heads are pushed, each line is a commit and its
`refs/grade/<task>` ref. A missing or wrong token fails with `could not read Username` or
`Authentication failed`, and the pod log shows the `401`:

```bash
kubectl -n ci-lab logs ci-lab-remote-0 -c remote --since=10m
```

### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| `git ls-remote` fails with `could not read Username` | The request carried no token, so the lab answered `401` and no credential helper answered git | The `test -n` line above, then the helper with `git config --get-regexp '^credential\..*\.helper$'` |
| `Authentication failed` while the token is set | The value differs from the one the pod read at start: another copy, or a value replaced in OpenBao that the ExternalSecret has not copied yet, which takes up to five minutes before Reloader restarts the pod | Map the value again from `k8s/ci-lab-remote`; after a replacement, compare the ExternalSecret's last refresh with the pod's start time in `kubectl -n ci-lab get externalsecret ci-lab-remote` and `kubectl -n ci-lab get pod ci-lab-remote-0` |
| `Failed to connect` or a timeout | The host is outside the NetworkPolicy's ranges, the LAN Service has no external address, or the pod is not ready | `kubectl -n ci-lab get service ci-lab-remote-lan` and the StatefulSet's ready count |
| A push is rejected with `lab remote: only refs/grade/* takes pushes, refused <ref>` | One of its refs lies outside `refs/grade/*`, which rejects the whole push | Push `HEAD:refs/grade/<task>` alone |
| A grade push lands but prints a hook error in place of `lab grade:` | The remote container lacks the hook's settings | [Grade hook environment](#grade-hook-environment) |
| A request answers `404` | The URL names a repository other than `agentihooks.git` | `AGENTIHOOKS_LAB_REMOTE` ends in `/agentihooks.git` |
| The pod restarts with `the lab remote needs a non empty token` | The Secret holds an empty `CI_LAB_REMOTE_TOKEN` | The `token` property in OpenBao and the ExternalSecret's events |
| The pod stays in `CreateContainerConfigError` | The Secret `ci-lab-remote` does not exist yet because the ExternalSecret has not synced | `kubectl -n ci-lab describe pushsecret ci-lab-remote-token` and `kubectl -n ci-lab describe externalsecret ci-lab-remote` |

To replace the token, write the new value to the same OpenBao key and property. The PushSecret
leaves an existing key alone, the ExternalSecret copies the value within five minutes, and Reloader
restarts the pod once the Secret changes. Then give every host and hive the new value; until a client
has it, the lab answers its requests `401`.

## Digest specification

A verdict is stored under the key of the inputs it judged. `scripts.ci_lab.digests` builds every
key; the builders are pure and read no file, clock or network.

- `digest(record)` is the sha256 hex digest of the record's canonical JSON: keys sorted, compact
  separators `,` and `:`, non ASCII escaped. This is the record form of `scripts/ci_input_key.py`.
- `blob_id(data)` is the git blob id of a file's bytes. Every file input is named by its blob id,
  so a key reads the same whether the lab took it from `git ls-tree` or hashed the file itself.
- A key reads `<kind>-v<schema>-<digest>`. The digest covers the kind, the schema version and the
  inputs, so a schema bump in `SCHEMAS` is a cold cache for that kind, never a reinterpretation.
- Mappings and sets are order free: the same entries in any order give one key. Sequences keep
  their order where order changes the run, such as a pytest invocation.
- The day, the run id, the branch name and the author are never inputs.

| Kind | Builder | Schema | Unit |
|---|---|---|---|
| static | `static_key` | 1 | one static gate over the files it grades |
| test | `test_key` | 1 | one test batch |
| stats | `stats_key` | 5, the stats cache schema | one test file's mutation stats |
| mutant | `mutant_key` | 3 | the mutants of one changed function |
| grade | `grade_key` | 1 | one grade of a head |

### Inputs per kind

The `mutant` rows are the inputs of the `mutant_key` builder, which no scheduler path calls. The
mutant keys the lab stores come from `expand_mutation.mutant_units`, which takes no toolchain: its
runner digest covers the mutmut pin, the `scripts/ci_mutation/` tree and the sha256 of each of
`.github/test-requirements.lock`, `.github/test-excludes.txt` and
`.github/test-constraints.txt`. Both put the kind's version in `SCHEMAS` in the prefix.

| Kind | Input | What it is |
|---|---|---|
| `toolchain` | `interpreter` | Python version the unit runs on |
| `toolchain` | `tools` | Tool name to version, such as ruff, basedpyright, semgrep |
| `toolchain` | `lockfile` | Blob id of `.github/test-requirements.lock` |
| `toolchain` | `pyproject` | Blob id of `pyproject.toml`, which holds the tool and pytest configuration |
| `toolchain` | `image` | Digest of the worker image |
| `toolchain` | `environment` | The environment key: each variable the unit reads, with its value |
| `toolchain` | `excludes` | Blob id of `.github/test-excludes.txt`, left out of the record when the head has none |
| `toolchain` | `constraints` | Blob id of `.github/test-constraints.txt`, left out of the record when the head has none |
| `static` | `gate` | Gate name, such as `ruff` or `type_gate` |
| `static` | `head` | Path to blob id of every head file the gate grades |
| `static` | `base` | Path to blob id of every file the gate compares against, at the merge base of the head and its base |
| `static` | `grader` | Tree id of the protected grader revision, never its commit id, so two commits with one tree share their verdicts |
| `static` | `toolchain` | The toolchain above |
| `static` | `commit_ids` | The commit id context values the gate reads, among `static_gates.COMMIT_ID_FIELDS`; empty for a gate that reads none |
| `test` | `tests` | Test id to its fingerprint from `scripts/dep_manifest.py` |
| `test` | `opened` | Path to blob id of each file a test opened outside the manifest |
| `test` | `invocation` | `PYTEST_INVOCATION`, the pytest arguments that choose and grade tests, plugins included, in order |
| `test` | `toolchain` | The toolchain above |
| `stats` | `path` | The test file |
| `stats` | `inputs` | Source to digest of every source the test file reaches |
| `stats` | `scope` | Source to changed lines, for the sources the test file reaches |
| `stats` | `measured` | Whether the inputs come from measured coverage |
| `stats` | `discovery` | Digest of the discovery inputs |
| `stats` | `reads` | Complete observed resource paths, or null for incomplete audit evidence |
| `stats` | `sources` | Path to sha256 of each configuration file, `.github/test-requirements.lock`, `.github/test-excludes.txt` and `.github/test-constraints.txt` among them, and each `scripts/ci_mutation/` file |
| `stats` | `options` | The pytest options, in order |
| `stats` | `lockfile` | sha256 of the head's `.github/test-requirements.lock`, or null without one |
| `mutant` | `module` | Path of the module that holds the function |
| `mutant` | `function` | Name of the changed function |
| `mutant` | `definition` | Digest of the function's whole definition text, from `scripts.dep_manifest.unit_hashes` |
| `mutant` | `module_code` | Digest of the module level code, the `<module>` entry of `unit_hashes` |
| `mutant` | `names` | The mutant names of the function |
| `mutant` | `mutmut` | The pinned mutmut version |
| `mutant` | `runner` | Digest of the `scripts/ci_mutation/` tree |
| `mutant` | `covering` | Test id to fingerprint of every test that covers the function |
| `mutant` | `toolchain` | The toolchain above |
| `grade` | `repository` | Owner and name of the repository |
| `grade` | `head` | Head commit sha |
| `grade` | `base` | Base commit sha |
| `grade` | `tier` | Delivery tier: pull request, queue or promotion |
| `grade` | `grader` | The protected grader revision |
| `grade` | `graded_commit` | The test merge GitHub built for a resolved pull request, omitted from the key when none resolved |

### Rules the keys rely on

- `stats_key` hashes exactly the stats cache identity of schema 5 with its own record form
  (default JSON separators), so its digest equals `StoredStats.identity` for the same inputs and
  the lab reuses the stats the cache already holds. Its file inputs are sha256 digests of the file
  bytes, the one exception to blob ids, because the stats cache identity hashes them that way.
  Its lockfile and pyproject inputs are the `.github/test-requirements.lock` and `pyproject.toml`
  entries of `sources`.
  Its runtime is the `lockfile` input, never the interpreter or installed packages of the process
  computing it, so the scheduler keys a stats unit exactly as the worker's stats cache stores it
  for the same head. Every CI install and the baked lab worker venv install from that file, with
  `.github/test-excludes.txt` as their excludes list, which `sources` keys.
- A change to `.github/test-requirements.lock` rekeys every unit kind. Static and test keys take
  the blob id of the file as the `lockfile` of their toolchain, stats and mutant keys take the
  sha256 of its bytes from `stats_cache.runtime_digest`, null without the file, and a grade is
  keyed by its head, which names the file.
- A change to `.github/test-excludes.txt` or `.github/test-constraints.txt` also rekeys every unit
  kind. Static and test keys take their blob ids in the toolchain, and test fingerprints take them
  as global files of the manifest. Stats keys take their sha256 in `sources`, and mutant keys in
  the runner digest.
- A change to `pyproject.toml` rekeys static, test and stats units and grades. The mutant keys the
  expander builds take only the mutmut version it pins, so any other change to it leaves them as
  they are, apart from what it changes in the fingerprints of the tests they name.
- The lab runs pytest itself, so no workflow file under `.github/` changes a test verdict. The
  pytest invocation, which a workflow used to define, is the test input instead. This replaces the
  manifest's `.github/` prefix invalidation, as the lab's test expansion design specifies; the
  plan's earlier rule that any change under `.github/` invalidates every test fingerprint does not
  apply to lab keys.
- The test expander applies the manifest's fallbacks before it builds `tests` and `opened`: a test
  that loads code by a computed name, starts a process the tracer cannot follow or opens a file outside
  the manifest is fingerprinted on the whole measured source tree, and
  each file opened outside the manifest enters `opened` by blob id. Any other test is also keyed on
  the code of the measured trees that runs while modules load.
- Line numbers, the changed line scope and mutation clearances stay out of a mutant key; they apply
  at grade time.
- The expander marks a unit that reads the clock or the network nondeterministic, and the store
  never caches its verdict, so no builder keys one.

## Scheduler loop

A pass of ten seconds or more (`pass_times.SLOW_S`) ends with one line that names its seconds and those of its steps,
the longest first: `pass took 98.2 s: release 71.0 s in 1, start 64.3 s in 5, ...`. The number after `in` counts the
calls. A step's seconds include the steps it calls, so the steps add up to more than the pass, and work on a thread
beside the pass is not counted. Steps under 0.1 seconds are left out. The line ends with the seconds that stand in no
step, `; 1.2 s in no step`, from 0.1 seconds on: the pass less its outermost steps. `sweep` names the look at the
old grades that ends each pass until it is through, `cancel checks` the open checks of a retired grade ended,
`drop units` the waiting units of a head dropped, `replay`, `overtake` and `retire merged` the work on merged groups and overtaken dev grades, `loads` the
package loads asked, `expiry` the closed grades given an expiry, `live` the list of the live grades and `print` the
printing of the actions. Inside `test_units`, and inside
`fingerprints` of the mutation units, `source hashes`, `loaded code`, `test imports` and `test digests` name the parts of
keying the tests; `test batches` names the cut into units. `listing` names each `git ls-remote` over many refs and
`open heads` each reading of the open pull requests and plant branches. A slow
pass that a store error ends prints this line too, before the line of the error.

Inside `admit`, which lets waiting units into the queue, `demand`, `order`, `records` and `leased slots` name the reads
that tell the free slots, `offers` the old offers of workers removed and the rest read, `own image` the scheduler's image
asked of its pod, `held grades` the grades read, `enqueue` the units written and `keep` the grades stored. `queue write` is the time the store takes for the writes of units, wherever a pass makes them, so `enqueue` less
its writes is the wait for the turn and the preparation. The parts of the waiting order and of
the head's waiting set that the units belong to are read together ahead of their writes, 398 units a write, when units are let in and when they are taken out. `demote` moves the units of a merged group back. `places`
holds `pending names`, `leased names` and `checked records`.

`settled` asks for each live grade whether it has anything to advance (`Queue.stand`). The pass reads the pending order
once, under `places`, after it admitted units, and each grade with open units reads the leased jobs. A
waiting unit stands where the grade left it while it is pending, a started one while it is pending or leased. One in
neither finished, was lost or is gone, so its grade is read and advanced. A unit leased and finished between the two
reads moves its grade in the next pass. A record lost while its unit
still waits or runs changes neither read, so `places` also reads the state of the next `queue.CHECKED` (200) of those
units each pass (`Queue.places`) and moves the grade of one that has none.

Each grade the pass stores prints one line on stderr (`scripts.ci_lab.keep_times`): `keep of 'RUN' took 1.20 s, 0.31 s
on the processor: document 0.10 s, read 0.80 s (5 calls, 0.75 s waited), fields 0.05 s, write 0.25 s (6 calls, 0.20 s
waited); 3700 units, held 3742 fields of 2100000 bytes, changed 12 of 4096 bytes, removed 0, tries 1`. The `read` takes
the stored grade, from the copy the pass already holds while nobody changed it, `fields` compares it with the new one
and `write` stores the difference. A call is one question to the record store, which may take many requests. A `changed`
count as large as the grade means it was written anew. `tries` counts the tries of the write, 1 when no other writer met
it, and `ended on` names the error that ended the keep.

Each lease call of a worker prints one line on stderr once it is answered (`scripts.ci_lab.lease_times`): `lease call of
'w1' took 5.2 s, 0.41 s on the processor: order 3.1 s in 2, ...; walks 2, past 128 units, left out memory 120, ended on
the deadline; asked with 3 slots, 3584 MiB and 5000 ms to wait, granted 0`. The steps read as in the line of a slow
pass, and `turn` is the wait of its claims for the one turn the writes of the queue share; the offers take turns among
themselves, and those that wait at the same time are stored as one write. `past` counts the waiting units of all walks of the call. A unit is left out as `unfit` for its slots, its
capabilities or a record that is gone, for its `memory`, as a second `solo` unit or as `refused` by the claim; `room`
counts the walks that stopped at a large unit the worker keeps room for. A call that granted units names them at its end
by class, kind, the job of a static one and charge: `granted 2: 2 promotion test at 1024 MiB`. The call ends on full
slots, the deadline, room for a large unit, the end of the list, another image, a stale worker or the name of the error
it raised.

Once a minute the scheduler also names on stderr which writes held that turn (`scripts.ci_lab.turn_times`): `turn of the
queue held 52.1 of 60.3 s: enqueue 31.0 s in 4, extend 9.1 s in 60, ...; it waited 50.2 s for all 190 requests, 31.0 s
for 64 of commit, 9.8 s for 70 of last sequence; all steps stored 2300 messages in 90 steps, 50 of them batches: 900 check, 300 queue job,
...; a hand over between threads took 4 ms, a store read 210 ms`. The stored messages are those of every step of the
scheduler since the last line, outside the turn too, by the first name of their key, the first two for the queue (`scripts.ci_lab.stored_kinds`);
`check` is a message for a record a step read and did not change, and a refused step counts none. A step of one message
goes out by itself; one of several goes as a batch, for which a message server that holds the only copy of the stream
builds and syncs a store on disk before it takes the next write. A write that holds the turn does little more than wait for the last two, so they tell a busy process from a slow
store. `all requests` holds the parts named after it: a stored step waits for the
answer to its `commit`, and only when it is sent again for the `first answer` to its batch too; what they leave are
reads, most of which also wait for the `last sequence` of the leader. The
line of a slow pass names its own wait for the turn `queue turn`, apart from `queue write`.

Claims, renewals, finishes and the other single writes that wait for that turn at the same time are stored as one step
(`scripts.ci_lab.joined_writes`), at most 32 of them, and the line above names such a step `5 together`. Each write sees
the changes of those before it and gets its own answer. A write that breaks fails alone and the others are stored by
themselves. A step whose answer is lost fails all its writes, because it may be stored.

`scripts.ci_lab.scheduler.Scheduler.tick(now_ms)` runs one grading pass:

1. Intake reads new heads from the `ci.lab.head.>` lab heads stream, acknowledges them only once the
   pass has stored or closed each one, so a scheduler replaced in between leaves them to the next,
   and admits only actors on the
   runner trust list of the repository's dev branch. A head on the fix branch of any swarm in
   panic grades in the hotfix class. An admitted plant head, a push to a branch under
   `refs/heads/diffcheck/lab-plant-`, then takes as its base the merge base of the head with the
   dev head the remote lists (`MirrorExpander.merge_base`), before it is held or keyed, and grades
   in the pull request class with that commit as base and grader, so both twins of a plant cut
   from one dev commit share it. When git cannot resolve one, the pass prints
   `cannot resolve the dev merge base of plant head <head>: <error>` and never holds the head.
   A head whose action is `closed` is not admitted or held: intake ends the work of its lane, as
   described below.
2. Each head waits in its lane (repository, branch and class) for the quiet window, 30 seconds by
   default; a newer head of the lane restarts it and a hotfix waits for none. A newer push to `dev` keeps the
   start of the window of the push it replaces, since a push at every pass would else keep `dev` ungraded. A push to `dev`
   also waits while the lab grades an earlier one, whose pending mutation units its wait ends, and all
   its pending units once it is four hours old. While a pull request
   head that is no plant waits out its window and its class is not paused, each pass asks ahead for
   its test merge through `Ports.ahead`, which reads nothing, before it looks at any head and
   however few heads it then looks at, so the read at the end of the window
   finds the answer waiting: a head whose ask had answered by then starts on the first pass after
   its window, and one whose ask still runs is held until it answers, as before. For every head that waits
   out its window the pass also lists the refs that carry it ahead (`reach.Reach`), on two threads beside the pass,
   since one listing takes 2 to 3.5 seconds. Those threads fetch nothing into the mirror the pass uses. A yes answers for five minutes (`reach.FRESH_S`), a listing that still runs
   holds the head for the next pass, and a no, a failure or an older answer is checked again in the pass, as is a hotfix
   head, so a head is only turned away on a check of its own pass. The checks made in the pass share one
   listing of a repository (`ref_listing.shared`), the head of `dev` included; those asked ahead on the two threads
   list for themselves. The pass takes in its pushes first, so its listing is never older than the push of a head it
   judges, and a head pushed later, to `dev` too, is judged by the next pass. A refused listing, or one that names no
   ref, is not kept and turns no head away. A pass looks at up to
   twenty four heads whose window ended (`LOOKED_AT_PER_PASS`) and starts, retires or drops at most
   eight of them (`STARTS_PER_PASS`): the most urgent class first (hotfix, pull request, queue,
   promotion, backfill) and, within a class, a release gate head or the promotion pull request into
   `main` first and then the head that has waited longest. A head still quiet or held by a pause takes no place among those looked at; a head
   put back for its manifest fetch, pending or unanswered, takes one of the twenty four but none of
   the eight, so the pass moves on to the next waiting head instead of stalling on it. A head whose
   mutation units are already being prepared beside the pass takes neither. The other heads wait for a later pass, so every
   pass reaches steps 5 to 8 however many heads wait. A head's waiting entry stays in the hash while
   the head is checked and expanded, with the count of starts begun and not finished kept in it: a
   scheduler stopped or killed while it checks or expands the head finds it still waiting on the next
   pass, in the same process or a new one, and starts it again. The entry leaves in the transaction
   that stores the grade and makes it live, and a start the store fails keeps it. A head cut short this way five times
   in a row (`CUT_SHORT_STARTS`) is refused on the sixth pass instead of started again, with a failed
   `lab-shadow/required` check run naming the count, so a head whose expansion keeps killing the
   process cannot hold the scheduler in a crash loop. A pass that started, retired or refused a waiting
   head gives the memory it freed back to the system once, after the last of them, since the C library keeps
   hundreds of MiB of what an expansion freed until it is asked.
3. Expansion reads the grader's test workflow and input key registry and the head and base trees
   from the git mirror with `git ls-tree` and `git show`, never a checkout, and keys one static
   unit per gate step, described in [Static units](#static-units). A merge group, promotion or
   backfill head also gets the `unit` job's test units, described in [Test units](#test-units),
   and a hotfix, ordinary or plant pull request, promotion or backfill head its mutation units, described in
   [Mutation units](#mutation-units).
4. The verdict store answers what it can. A newer head of the lane drops the older head's pending
   units, carries its leased and finished jobs and cancels its check runs. A push grade of a tree a
   merge group grade passed carries that grade's units for every gate both grades hold: the unit
   suite and `test-count`, since the queue rules require lint, type-gate and semgrep to be skipped. The
   remaining units enter ordered admission.
5. Held units are enqueued, the most urgent grade first. Workers lease fitting units from every
   class according to available slots, free memory and capabilities. One worker at a time keeps room for
   the oldest waiting unit that its whole memory budget could hold but its free memory cannot, such as a
   type check beside running lint units: it takes no unit queued behind that one until the unit is leased
   or dropped, while the other workers go on taking small units. The scheduler holds this in memory
   (`leases.Room`), and it lapses `leases.ROOM_MS` (15 seconds, three lease waits) after the worker's last
   poll that kept it. A claim of a unit another worker is claiming at that moment is refused at once
   (`Queue.claim`), and the walk goes on to the next one. A worker whose free memory is below the least
   charge gets its empty answer without a walk. The lease calls share one process with the pass, so the
   scheduler sets Python's thread switch interval to `SWITCH_INTERVAL_S`, half a millisecond, before it
   serves. A newer head of the lane drops the older head's held units. The
   solo units of a grade, the type gate unit a worker runs one of at a time, are admitted and
   enqueued ahead of its other units, each group in plan order, so the first lease a worker takes of
   the grade holds one; the grade itself keeps its units in plan order. Each
   unit is enqueued under the class of its grade. Workers lease hotfix units first, then those of the
   queue class and of the promotion class, which a dev push grades in, then pull request units, a
   pushed work branch's included, and backfill last. While queue or promotion units wait, every
   fourth of these places (`lease_order.SHARE`) goes to a pull request unit, and once none waits they
   take every place. `lease_order.Turns` puts the scores of one read into this order and counts the
   granted places in the scheduler's memory, so a lease asks the store nothing more, and a pull
   request unit that no free memory holds leaves its place to the next unit and keeps its turn. A
   class leases first in first out, except that the queue class jobs of a merge group head the dev branch
   already reaches lease after every other queue class job, first in first out among themselves:
   `Queue.demote` marks them with `queue.LAG`, half a class band, and moves the pending ones that
   far back, which keeps them ahead of promotion work while the sequence number stays below
   `queue.LAG`. In the pull request class two kinds of units go ahead of it, by a lead kept as a
   negative mark (`Queue.enqueue`). The type check of a branch is placed `queue.LEAD` (8192) places ahead of
   its sequence number, so it leases before the Semgrep and other units earlier branches still wait
   for, and passes no unit enqueued longer ago than that. Every unit of a release gate head and
   of the promotion pull request into `main`, which grades in this class too, is placed
   `queue.GATE`, three eighths of a class band, ahead, so it leases right after the hotfix units and
   takes no share of the branches, also when a branch or a dev push already waits for the same unit. Units with the same lead keep their
   order. The mutation units of a hotfix or pull request grade enter the backfill class, so they
   lease behind every check of a branch, a merge group and a dev push, and a dev push grade that
   asks for one takes it into its own class. The first pass of a scheduler moves those that still
   wait in the hotfix or pull request class there (`Queue.defer`), a leased one for its next try.
   One that a live merge group or dev push grade needs too goes into the class of that grade.
   A unit that a grade of a class leasing sooner enqueues
   again while it is still pending moves to that class and keeps its place there by its sequence
   number, dropping any demote mark unless it is a mutation job entering the pull request class;
   that job takes the mutation lag atomically. A leased job is left alone,
   and so is a finished one that ended with a verdict, while a finished job that ended without a
   verdict, lost, crashed or unable to run, is replaced by a fresh pending job with its attempts
   reset, so a grade that needs the unit, a rerequest included, runs it again. A job enqueued with
   no class, as every job enqueued before the classes ordered the queue was, leases after every job
   that has one. A lease poll reads the first
   `queue.PAGE` (64) jobs of the pending order, so a poll that fills its free slots from them reads
   one page, and then `queue.BATCH` (500) at a time. All polls and the pass share the jobs they read, and
   one reads at a time, so a job is read once for each place it takes in the order. A poll's wait counts from the call,
   its offer included, and its walks end one offer's time early, so a poll that finds nothing ends
   inside its wait, and none begins that would outlast it; behind a slow offer they still get half of it. A poll that granted nothing offers once.
6. Once a started scheduler's first 120 seconds are over, expired leases requeue while `lab.retry.lost` of the repository's dev `delivery.yaml` allows (once by
   default); the next loss is `lost`. A requeued job leases next in its class: it takes a fresh
   sequence number less `queue.FRONT`, a quarter class band, so it goes ahead of every job of its class
   that was not reaped, except a release gate's or a promotion's, and reaped jobs keep their reap order. Its class is the
   one that leases first (`queue_steps.place`) of the live grades that need it when the pass requeues it,
   a mutation unit of a hotfix or pull request grade counting as backfill, so one that a dev push needs
   too comes back in the class of dev, and one a release gate waits for keeps its lead; a job no live
   grade needs keeps its class. A retried job takes a fresh sequence
   number and goes to the back of its class, which is chosen the same way. Both keep the demote mark while their
   class stays, so a merged head's job goes back
   behind every live merge group's. A job
   that settles, `done` when its worker completes it or `lost` when reaping gives up, keeps its job
   hash and its head's done set for `Settings.retention_ms`
   (`queue.RETENTION_MS`, six hours) and then expires; a requeue or a retry clears the expiry. If a grade has not collected a settled job
   within the retention, its slot is marked `dropped`. That happens only when passes fail for longer
   than the retention while the lease API keeps accepting completions.
7. Finished jobs are collected. A job whose outcome `retry.decide` allows another run under
   `lab.retry` goes back to pending with one more attempt, so a `crash` reruns once by default.
   Otherwise a graded outcome with an uploaded report becomes a verdict in the
   store; `lost`, `crash` and `cannot_run` stay out of it: a gate whose units all passed except
   those concludes neutral, and one with a failed unit concludes failure whatever else it lost.
   A lease completes only with an outcome `scripts/ci_lab/outcomes.py` lists in `COMPLETED`: `passed`,
   `failed`, `gate_failed`, `survived`, `crash` or `cannot_run`. Any other outcome is refused
   with `403`, records nothing and stores no verdict; the lease stays held until it expires.
8. Check runs move `queued` on receipt, `in_progress` on the first unit a worker starts and
   `completed` on the last, one per gate with units and `required` for the whole grade. A pull
   request or hotfix grade also posts one check run `completed` with conclusion `skipped` on its
   first pass for every gate the base's `lab.authoritative` lists that it runs no unit of. A completed
   check run never moves again. The grade state keeps each check run's id, and the scheduler seeds
   its poster with that id and the last status it posted before the next move, so a restarted
   scheduler advances the same check run instead of opening a second one. A check run the grade
   state keeps no id of is unknown to the poster, whatever the poster remembers: the scheduler has
   it forget that head, check name and run name before the post. A grade started again under the
   run name of a grade the scheduler forgot, as after a pull request is closed and reopened on the
   same head and base, therefore opens new check runs, as a restarted scheduler does, and the
   check runs of the forgotten grade keep their last status. A grade of a head pushed
   to a `refs/grade/*` ref records the same moves and posts none, leaving its check runs to the
   relay. A gate that the grader revision's `delivery.yaml` lists as authoritative for the grade's
   class posts as `lab/<gate>`, the check run the lab-verdict job waits for: `lab.authoritative`
   for pull request and hotfix grades and `lab.queue.authoritative` for merge group grades, read
   from the base, so a head never widens either list. Every other gate and `required` post as
   `lab-shadow/<gate>`, the runs the shadow comparison reads, and promotion and backfill grades
   list no gate. One head differs: the promotion pull request into `main`, which the promotion App
   opens from `promotion/<graded dev revision>`. When its tree is that revision's tree and its own
   `delivery.yaml` sets the optional `lab.gate_required: true`, its `required` posts as
   `Gate — Required`, the check `main` requires from the App the lab posts with. The flag is read
   from that head, so one push to `dev` turns the gate on or off for the next promotion. A head by
   another author, from another branch, or with a commit on top of the graded tree keeps
   `lab-shadow/required`, and a `lab-check` repository dispatch naming the gate is refused. Only the
   groups in the base's `lab.authoritative` decide that gate (`scripts.ci_lab.release_gate`): the
   promotion builds units for no other group, and GitHub's own run, which the promotion waits for
   too, grades the rest. It keeps `lab-shadow/required` when the list is empty, when a listed group
   has nothing to grade, when the lab cannot run a step of one, or when the graded commit removed
   a step of one. It also keeps that name while a job `gate-required` needs, in the `test.yml` of
   the base or of the promoted commit, is neither in that list nor in the optional
   `lab.left_to_gate_run` of the promoted `delivery.yaml`, a map of job id to the reason GitHub's
   own run may hold it, and when either workflow has no such needs. The scheduler then prints
   `the lab does not decide the release <head>: neither graded nor left to GitHub: <jobs>`. The lab
   block refuses an empty reason and a job no workflow has. A scheduler that does not know the key
   refuses the whole block, so the map lands only once the scheduler that reads it runs. A
   promotion pull request builds no mutation units, since the gate run on `dev` grades mutation for
   that tree. Its static units take the verdicts of that gate run while `main` holds the tree the gate run
   compared with and the worker image is the same; only a step that reads a commit id runs again. The text of
   every `required`, relayed ones included, names each job of the grader
   revision's `test.yml` that the grade holds no unit of: `Not graded by the lab, though Gate —
   Required needs them (<count>): <jobs>.` and `Not graded by the lab, other jobs (<count>): <jobs>.`,
   and its title ends in `needed jobs not graded: <count>`. Its conclusion stays that of the graded
   units, so a green `required` says nothing about the jobs it names. The grade state keeps the list and the name, so a restarted scheduler names each
   check run as it did before. A refused post ends nothing: the pass records
   `held <check> <status> on <head> for a later pass: <error>` and goes on grading, and the first
   pass after a one minute hold (`POST_HOLD_MS`) posts the check run again. A refusal of the App
   token (`GitAuthRefused`) or of the network (`OSError`) holds the grade posts of that repository;
   a refusal GitHub answers (`PostRefused`) holds only that grade's posts, kept in the grade state
   as `hold`, so the other grades keep posting and a restarted scheduler keeps the hold. An answer
   of 422 (`PostInvalid`) to a check run not yet completed is final for that body: the pass records
   `refused <check> <status> on <head> until its body changes: <reason>` once, with the reason from
   GitHub's answer, posts the grade's other checks in the same pass, and sends the refused check run
   again only once its body changes. The grade keeps its one minute hold between passes that post.
   The poster keeps the refused body in memory, so a restarted scheduler sends it once more. An answer
   of 422 to a completed check run is final for that check run: the pass records
   `refused <check> completed on <head> for good: <reason>`, keeps the check's conclusion and the
   refusal text in the grade state as `refused_checks`, sets no hold, posts the grade's other checks
   and never sends that check run again, a restarted scheduler included. A grade whose units are all
   final closes once every one of its check runs is posted or refused for good, and its verdict is the
   conclusion of `required`, posted or refused. Any other refusal of a completed check run keeps the
   grade live until GitHub takes the post. The failed
   check of a head that cannot expand is outside these holds: it is tried once, since its dropped
   head keeps no grade to retry from. `GitHubAppAuth.get_token` names the permissions a refused
   token asked for and GitHub's answer, such as
   `GitHub App cannot supply scoped checks write credentials: GitHub answered 422` for the check
   runs token, or `GitHub answered 201 with a token outside that scope` when the minted token lacks
   a requested permission or repository; for a refused check runs token, read the App
   installation's `permissions.checks` in the org installations listing.

Expansion frames a head by its class (`scripts.ci_lab.scheduler.frame`): a pull request or hotfix grade
keeps the lab gates the pull request rules require and names every other required job as a gate without
units, with no test scope; it requires `mutation-plan`, `mutation-stats` and `mutation` after them under
the mutation flag, as the pull request rules do on a normal plan, so its mutation units grade under
those jobs; a merge group grade does the same for the queue suite; a
promotion or backfill grade keeps every lab gate. A gate without units passes, so a grade turns red only
through what the lab grades.

A plant pull request grade is the one pull request grade that runs test units, so it is framed as a run
of the full suite: its select scope reads `full` and it carries the jobs that scope requires, `split`,
`unit` and `shard-check`, beside the pull request jobs. The rules then require its `unit` job, so the
grade folds green when every gate passes, with no test unit or with passing ones, and red when a test
unit fails. `split` and `shard-check` hold no unit and post no check run.

A pull request or hotfix grade reads `lab.authoritative` from the `delivery.yaml` of its base, the
grader revision, so the head cannot widen it. Each listed gate the frame gives no unit, such as `unit`,
`unit-selected`, `shard-check` or `mutation`, which those classes never expand, lands in the grade
state's `idle` list and gets its `skipped` check run on the first pass. The `lab-verdict` job then
reads `skipped` for it instead of failing the gate when its 20 minute wait ends. `Gate — Required`
accepts `skipped` only for a gate it does not require on that head, so a lab that skips a gate the
head requires keeps the pull request red.
[Skipped checks for authoritative gates](#skipped-checks-for-authoritative-gates) has the decision
table, an example, limits and troubleshooting.

A `lab/<gate>` check the lab posted `neutral` lost a unit and holds no verdict for it. The
`lab-verdict` job fails that gate like any other and prints `::error::The lab lost a unit of
<check> and posted no verdict: run agentihooks ci lab rerequest on the <check> check run url to
grade it again.`

A gate passes when every unit passed. The `required` conclusion is
`scripts.ci_lab.scheduler.fold`, the rules of the `Gate — Required` step of the test workflow over
the gates as the needs of a run of the grade's class: pull request and hotfix grades fold as
`pull_request`, queue grades as `merge_group`, promotion as `push` and backfill as
`workflow_dispatch`. `tests/fixtures/ci_lab/gate_required.json` records the step's verdict on cases
built from the needs of real runs; one test holds `fold` to every case and another holds the cases
to today's step.

The scheduler service (`scripts.ci_lab.scheduler.serve`) ticks the lab relay after each pass and
prints the relay's actions after the pass's own. `main` builds the relay once at start on its own
lab heads consumer, the `ci-lab-relay` durable filtered to `ci.lab.head.notice`, which bus
provisioning creates beside the scheduler's `ci-lab-scheduler` durable. A green grade of a pushed
`refs/grade/<task>` head with a `branch` option then reaches that branch, its check runs and its
draft pull request. The relay keeps a mark for each check run it dispatches on the grade's state
under the check run's name as GitHub accepts the dispatch and seeds its poster with those marks
before it posts, so a relay retried after the service restarts, such as one whose pull request call
failed after its posts, sends no second dispatch. The ids the scheduler keeps under gate names for its
own posts, such as shadow check runs of the same grade, never seed the relay. A relay whose git or
HTTP call fails is named `retry <head> for <branch>: <error>` and stays pending for the next tick.
A relay whose push, dispatch or pull requests token the App refuses is named
`held <head> for <branch> for a later pass: <refusal>`, stays pending and holds every pending head
of its repository for `POST_HOLD_MS`; the heads of other repositories still relay in the same
tick, and the first tick after the hold relays the held heads again. The hold lives in the relay's
memory, as the scheduler's repository post hold does, so a restarted service tries the held heads
on its first tick.

A grade's state is the hash at `agentihooks-ci:grade:<run>`, where `<run>` is the grade
key of the repository, head, base, class and grader revision. Each top level key of the state
document is a field holding that key's JSON value, the `units` field holds the unit refs in order
and each unit slot is the field `unit:<ref>`, so readers rebuild the units in that order whatever
order the hash returns its fields in. A save reads the fields inside its transaction and writes
only the fields whose value changed, removing those the state no longer holds: a pass that finishes
one unit writes that unit's field alone, and a save that changes nothing writes no field. A save that
changes more than 900 fields, as the pass that admits a large grade and the save that closes it do, deletes the
hash and writes every field in the same transaction, because a transaction on NATS may change 1,000 records. A grade
stored as one JSON string, by a release before fields or by an audit's result, reads the same, and
its next save replaces the string with the fields.

The save that closes a grade empties `members` in each `test` unit slot that has a manifest digest, because the names of
its tests were most of a closed grade's size. It adds the field `unit:names left out`, which holds how many units have no
names and where they are: `lab/test/<digest>/manifest.json` in the object store, `<digest>` being the 64 hex digits that
end the unit's key. The key and the manifest digest both cover the names, so the [audit](#reuse-audit) compares those
two for such a unit and refuses one that lacks either. Other kinds keep their members.

Live grades sit in
`agentihooks-ci:grades`, and those of one commit also in the set `agentihooks-ci:head:<head>`, so `Scheduler.grades_of`
reads only that commit's grades. A grade joins both sets, its origin and its lane in one transaction and leaves both in
one, and `listen` indexes the live grades stored before the head sets existed before it binds a route. Held heads sit
in `agentihooks-ci:waiting`, a lane's latest run at
`agentihooks-ci:lane:<repository>|<lane>|<class>`, a passing merge group grade at
`agentihooks-ci:tree:<repository>|<tree>` and each head a [reconciliation](#reconciliation) took in
at `agentihooks-ci:reconciled:<repository>|<head>` for a day. Every save of a live grade, and every compaction of one,
increments its revision in the `agentihooks-ci:revisions` hash and writes the demand record of that
revision, a JSON object of its revision, tier, hits and job ids, to the `agentihooks-ci:records`
hash, both under `<run>` and in one transaction with its field writes. A grade leaving the live set
leaves both hashes with it, and a save of a closed grade removes both with its field writes. A
rerequested check run grades the head again under `<run>-<now_ms>`, bypassing negative verdicts in
the store.

Every pass starts by retiring the merge group grades whose merge group was ejected. The hash
`agentihooks-ci:origins` holds the origin of each live grade: its class, repository, head and grade
ref, written when the grade starts. `Scheduler._retire_groups` lists the `refs/heads/gh-readonly-queue/*`
refs of each repository that has a live merge group grade, once per pass, and closes each such
grade whose head no ref carries and the dev branch of its repository does not reach, an ejected
group, even when another branch or pull request names it. The merge queue deletes a group's ref as
soon as the group's own Actions run ends, so a head that merged with its group, which dev then
reaches, keeps grading to its verdict. `Expander.dev_reaches` answers from the dev head fetched into
the mirror alone. Each uncarried head is asked until it answers yes, and a yes is remembered for the
life of the scheduler, since dev never rewinds; a no retires the grade in the same pass. A merged
head whose group's ref is gone keeps grading until a registered newer development grade replaces it.
The first yes from `Expander.dev_reaches` demotes every queue class job of a merged head, as does
each later admission of its held units, so its pending units lease after every live group's units,
in enqueue order among themselves. A closed grade's document is deleted, the run leaves `agentihooks-ci:grades` and its
head's set with its revision and demand record, then its origin is deleted. The pending jobs of its head are
dropped, unless another live grade of any repository grades that head, since a job names its head alone. Its leased jobs keep their leases:
each runs to completion, or, once its lease expires, is requeued and lost as the lost retries
allow. Before the document is deleted `retired_checks.cancel` completes each check run the grade opened and left open
as `cancelled`, with the reason as its text. A completed check run keeps its verdict, and a check another live grade
of the head feeds is not touched. The first check ends alone, and the others end together, `OLD_GRADE_CLOSES` at a
time. After a refusal of the first, only an answer of invalid lets the others be tried. A refused post is tried
once, printed as `cannot end <check> of <run> on <head>`,
and the grade is retired all the same. No evidence is recorded and no graded head is counted. A grade pushed to
a grade ref and a grade of any other class are never retired. When git cannot list the refs of a
repository within `GROUPS_TIMEOUT_S`, 30 seconds, or cannot say whether dev reaches one of its
heads, the pass retires nothing of that repository,
names it in a `cannot list the merge groups of <repo>` action and still retires the ejected grades of
every other repository. A live grade with no
origin, one that started before this step existed, gets one from its document on the next pass,
and the origin of a run that is no longer live is removed.

After successful intake and before held work is admitted, `merged_retirement.retire` retires a
merged queue grade only when a successfully expanded and durably registered promotion grade in
the same repository names a strictly newer descendant. Persisted replacement identities survive
completion and restart. The development lane and its persisted grade provide migration evidence
for grades registered before this policy existed. Equal, older or unrelated heads, failed
expansion, explicit grade refs and unknown ancestry authorize no retirement. Git ancestry checks
distinguish a negative answer from an error and are bounded by `GROUPS_TIMEOUT_S`.
Registered identities have a repository index and a persisted cursor. Each pass considers at
most eight grade and replacement pairs per repository, starting with recent registrations and
resuming after restart. Registration order only schedules the lookup; confirmed strict ancestry
authorizes retirement. Older completed identities remain available without scanning all history.

The retirement journal keeps the run, repository, head, lane and exact candidate job identifiers
before cleanup. Current ownership comes from every remaining live grade across classes and
repositories, including held and carried jobs. Cleanup subtracts those exact owners, atomically
removes only pending jobs, and leaves active lease tokens and worker state intact. Retired
unowned leases cannot reenter pending through retry or reap. A new durable owner may retain the
same job. Cleanup removes the retired grade, origin, revision and demand and clears its lane only
if the lane still names that run. Journal replay runs before admission after interruption or
restart, so obsolete held work cannot return. Its open check runs end as `cancelled`. Retirement posts no verdict, passing tree or
graded count, and preserves useful cached results.

Right after intake `merged_retirement.overtake` ends the mutation units a newer push to `dev` waits behind. On a busy
lab the mutation units of one `dev` grade could hold the lane for hours. When a promotion head waits on the `dev` lane
and the lane names a live grade of another head with no grade ref, the pending `stats` and `mutant` jobs of that grade
are dropped and their units end `dropped`, so their checks conclude neutral. Its static and test units run to their
end, so the push gets a verdict and only the newest push that waits is graded after it: on 27 December 2026 a grade
had 690 to 1100 units and the lab ended 6 to 10 of them a minute, 70 to 170 minutes a grade. A grade four hours old
(`merged_retirement.LANE_HELD_MS`) no longer holds the lane: its pending units end `dropped` too, and the kept flake
rows of a dropped test unit go with them. Pull requests keep every fourth place meanwhile. A head a gate run names
keeps its mutation units until that age, so its whole grade holds a result for each of them (`named_heads.named`).
What stays is a unit a worker runs and a unit another live grade holds, and the grade closes once those have ended.
The pass prints `ended <n> pending mutation units of <run>: <head> waits on dev`, or `ended <n> pending units of
<run>, live for 240 minutes: <head> waits on dev`. A release gate reads its own grade in the pull request class, which
this never touches. Later heads lose the cached results the dropped units would have stored.

A gate run names a head of `dev` for a whole grade. Its own gate grade is in the pull request class and runs no test
unit, and by the time the gate run starts a newer push has often replaced the push of that head. `named_heads.hold`
remembers each push to `dev` for a day and holds the push of the named head, with its own base, under a waiting field,
`<repo>|dev|3|named`, and the free `dev` lane grades it before the newest push, which keeps its place and is graded
after it. A later gate run replaces the head an earlier one named, and a head that has its whole grade gets no second
one. The pass prints `received <head> on dev, named by a gate run`.

A head whose full gate ended green keeps a place of its own, `<repo>|dev|3|green|<time>|<head>`, which no later gate run
takes. The passed `Promotion ready` check of the gate run is that green end, read in the pass on the commit the title of
the run names; it needs every gate a promotion needs, which `Gate — Required` does not. A red or cancelled gate passes no
such check, so its head gives its place away to a later gate run. Green heads are graded first, in the order their gates
ended, then the head a gate run names, then the newest push, one head of `dev` at a time. From 30 December 2026 to 1
January 2027 a gate run named a head every 29 minutes and 14 of 98 gate runs ended green (issue #18049). The first grade
with every mutation result, that of b45849f161 on 1 January 2027, took 28 minutes, so the lab has no time left over to
grade each named head whole, while the green ones fit. The commit needs no ref of its
own, since `dev` still reaches it. The pass prints `received <head> on dev, its gate ended green`.

A head a gate waits for, under the `named` field or a `green` one, does not wait for the mutation units of the grade
before it. It starts its whole grade as soon as every unit the required check of the grade holding the `dev` place
folds has ended (`named_heads.waits`), since a promotion under `lab.whole_grade_required` waits only thirty minutes
for the whole grade of its head: on 1 January 2027 that required check ended after 19 to 25 minutes and the mutation
units held the place 15 and 37 minutes longer. When the grade before it is one of a head a gate run named, it is not
replaced and loses no unit (`named_heads.keeps`): the lane names the new grade, and the jobs of the earlier head take
the lag of `Queue.demote` in the dev push class, so they lease after every other job of that class and each still ends
with a result. Its pending units end only once it is four hours old, when the pass prints `ended <n> pending units of
<run>, live for 240 minutes: it gave the dev place away`. While that required check runs the head waits, so the lab
still runs the unit suite of one head of `dev` at a time, and a push no gate run names waits as before until the
grade before it is no longer live.

A whole grade counts for `Gate — Required` of the promotion with the result its own required check ended with
(`github_gate.whole`). A newer push to `dev` that supersedes the grade after that end changes nothing: green lets the
gate follow its other needs, and red ends it as failure at the next read, with the grade named in the check text. A
superseded grade whose required check was cancelled, still runs or ended neutral does not count. Of several whole
grades a green one counts first, then one that still runs, then a red one.

A gate run often names a head only after a newer push ended its mutation units: on 1 January 2027 three heads lost
theirs one to two minutes before their gate run started. Such a grade is not whole, whether it ended or still runs, so
the head is held again and `named_heads.again` replaces that grade with a new one, `<run>-<milliseconds>`. The new grade
reads every stored verdict and takes over the unfinished jobs, so only the units without a verdict run, and the checks
the replaced grade left open end as cancelled.

The lab also ends the work of pull request heads nobody wants graded any more, in three ways.

- A head's lane is the `lane` its envelope names, else its `branch`, else the head itself. A pull
  request head names its head branch, so the newer head of a pull request supersedes the older
  one. A head whose grade already exists still takes its lane: the lane's older head is
  superseded and the lane names the existing run, so a head first graded outside its pull request
  lane holds that lane afterwards.
- A head announced twice holds one live grade. When a pull request or hotfix request resolves a
  merge, `Scheduler._replace_others` finds every other live grade of its head in either class,
  carrying no grade ref, on a different commit, whatever its lane, and replaces it the way a
  lane's older head is replaced, carrying its unfinished jobs into the new grade; a notice naming
  no pull request yields instead of holding, with `Scheduler._hold` printing `left <head> to
  <what>` and writing nothing, when a waiting pull request entry of its head or a live grade of
  it already on a resolved merge covers it, and a request naming a pull request number drops the
  waiting notice its head left in the other class.
- A `closed` pull request head starts no grade. `Scheduler._close` ends what the closed pull
  request holds in its lane of the pull request class, told by its base: GitHub sets a pull
  request's base commit at its last head and repeats it when the pull request closes. It drops
  the waiting head of that base and forgets the lane's live grade when the close names that
  grade's base, with every other grade of the same head, base and lane and with the pending jobs
  of that head unless another live grade grades the head. The open check runs of each grade it
  forgets end as `cancelled`. A waiting head or a grade pushed to a grade ref stays, and so does
  the same lane of the hotfix class. The pass prints `closed <lane> of <repo>:` and what it
  ended, or `nothing held`. A waiting head or a live grade of another base is the work of another
  pull request of the same head branch and stays. While the lane holds live grades of one head
  against two bases, a close ends the grades of its own base only: the waiting head and the
  pending jobs stay, the lane names a grade that stays, and the pass prints `retired <run>,
  <run> still grades <head>`. When the lane names a grade that already finished, or one pushed
  to a grade ref, the close starts from the live grades of the closed head that name the lane,
  and the lane keeps naming the grade it names.
- A new head of a repository the scheduler does not serve gets no grade. Before anything else, intake
  compares the head's repository with the served set by owner and name, with no `.git` suffix and
  case folded, and prints `ignored <head>: <repository> is not a served repository`: it holds no
  waiting entry, checks no actor, resolves no plant base, expands nothing and posts no check. Work
  already stored for such a repository is not swept: each held head gets one more start, and when
  it cannot be expanded there the release step drops it and posts its failed required check on
  its commit. The service serves the
  repositories `CI_LAB_SERVED_REPOSITORIES` lists, or else the one `CI_LAB_REPOSITORY` names. The
  trust list and the shadow recorder stay those of the repository `CI_LAB_REPOSITORY` names.
- A push that named no branch gets no promotion grade. Intake holds no head of the promotion class
  that has no grade ref and whose lane is its own head, and prints `ignored <head>: a push that
  named no branch asks for no grade`. A restarted scheduler retires what is stored that way:
  `scripts.ci_lab.old_grades.Sweep` drops every such waiting head at the end of the first pass,
  forgets every such live grade and drops the pending units of that head unless another live grade
  grades it. It reads the lane from the summary the pass already took of each live grade, so it
  reads no document of a grade it keeps. The open check runs of each grade it
  forgets end as `cancelled`. One
  line counts them, `retired the promotion grades of pushes that named no branch: <n> waiting heads
  dropped, <n> live grades retired, <n> pending units dropped`, and a pass that finds none prints
  no line.
- A restarted scheduler retires the stale grades it finds live, after it read its new heads. The
  same `Sweep` runs at the end of each pass over the grades that were live before the first one:
  eight a pass, or a tenth of them when that is more, the grades of one head together, so it looks
  at each once and is through within ten passes. A grade started later is not looked at. For each repository
  with a pull request grade in the part that has no grade ref, `scripts.ci_lab.stale_heads.OpenHeads`
  first reads the head of every branch, from one `git ls-remote` of the branches: git answers them
  all at one time, and the `refs/pull/*/head` refs, which a closed pull request keeps, are not
  listed. When the branches hold every head the part looks at, it asks GitHub for nothing else.
  Only for a head no branch holds, such as that of a pull request from a fork, does it read the open
  pull request heads and the heads of the plant branches through the lab App: two
  paged listings, 100 open pull requests a page, each followed through its `next` links and
  never asked one head at a time. It reads both listings again until two readings in a row name
  the same heads, at least twice and at most five times, because a pull request closed between
  two pages moves a later one out of a single reading. After them it lists the branches once more,
  so a head that became a branch meanwhile keeps its grade. The part then forgets
  every such grade whose head neither names, the way a gone merge group grade
  is forgotten, its open check runs ended as `cancelled`. Each one prints `retired <run>: <head> is
  no branch head or open pull request head of <repo>, dropped <n> pending units`, and each listed
  repository one line counting the heads listed, which are the branch heads alone when GitHub was not asked, the pull request grades looked at, the grades
  retired and the pending units dropped. Each part lists its repositories again, so a head wanted again
  before its part keeps its grade. When GitHub refuses a page, a listing is longer than 50 pages,
  a `next` link leaves the GitHub API, five readings never agree, the App token is refused, a
  row cannot be read or git cannot list the branches in 30 seconds, the listing raises an `OSError`: the part
  retires nothing of that repository and prints `cannot list the wanted heads of <repo>`, and its
  grades are not looked at again. A head pushed with a signed notice and no pull request keeps its grade
  through a restart while a branch still names it.

Known limits: a rerequested check run and a signed notice name no lane, so such a head still has
its own lane, its sha, until its pull request delivers it, but a grade on a resolved merge
replaces the head's other pull request grades in every lane, and a notice yields to a waiting or
live pull request grade of its head; two open pull requests from two branches whose
heads are one commit graded against one base share a single grade, so closing one of them, or
pushing a newer head to it, ends the pending units of that commit for both until the other is
pushed or reopened; of two pull requests from one head branch whose heads arrive in one quiet
window only the first is graded, so closing that one ends the grade the other reads; a pull
request whose base was edited after its last head closes with a base no grade carries, and a
pull request closed while a newer head waits names the base of that waiting head, so the live
grade of its older head, started against an earlier base, stays until it finishes or the
scheduler restarts; expansion keys static gates, test units
and mutation units only, so the other jobs the lab does not run yet pass by their frame; a
rerequested grade reuses the finished jobs of its own head that ended with a verdict, and reruns
one that ended without one.

### Merge group grades and the queue class

A merged merge group grade keeps grading to its verdict once its group's ref is gone and dev
reaches its head. Its queue class jobs are demoted then, so its pending units lease after those of
every live group, in enqueue order among themselves.
All classes use the same admission path and the worker's slot limits.

### Static units

Expansion keys one `static` unit per gate step of the static jobs of the grader revision's Tests
workflow: `lint`, `type-gate`, `semgrep` and `test-count`, the jobs
`scripts.ci_lab.static_gates.STATIC_JOBS` names. The grader revision is the head of a promotion or
backfill grade, the test merge first parent of a resolved pull request or hotfix grade, and the delivered base
of every other grade.
`scripts.ci_lab.scheduler.MirrorExpander.expand`
reads three inputs at that revision from the git mirror and passes them to
`scripts.ci_lab.static_gates.discover`:

A pull request or hotfix head resolved against the test merge GitHub built for its pull request reads its static
gate's head files and its tree from that merge commit instead of the bare head, and its units diff against the
merge's first parent instead of the git merge base of head and base. That same protected parent supplies the
grader workflow, registry, reusable workflows, exclusion catalog and delivery authority. `MirrorExpander.bundle` answers a
worker's request for the graded commit's git bundle from whichever served repository's store under its root holds
it. The bundle excludes the merge's first parent only, the base its units already diff against, so it carries the
commits of the head side and is prerequisite on that parent and on the fork point of the head, never on the pushed
head: a worker applies it before its node mirror, refreshed about once a minute, holds that head. When no store
holds the commit, as after a new scheduler pod began with an empty store, the scheduler fetches it by its sha from
the remote of each repository it serves, one request at a time and each fetch bound by `merges.GIT_TIMEOUT`, and
answers from the store that got it; the route answers 404 only when no served remote gives the commit. Git writes
that bundle to standard output and the scheduler returns those bytes: its container has a read only root and no
temp folder, so it makes no file for the bundle.

A gate run and the promotion pull request into `main` leave out a step of the grader revision when the graded
commit removed it (`scripts.ci_lab.removed_steps`), as GitHub does, which grades with the commit's own steps. All
of these must hold: no step in any workflow file of the commit has the step's id or title, the step runs a Python
script the base's tree holds, every such script is gone from the commit's tree, and no workflow file of the commit
names one of them. The check text of the job and of `required` names each step left out, and on every grade the
steps the lab leaves to GitHub's own run: those of `static_gate_exclusions.json`, those it cannot run and, on a promotion that posts
`Gate — Required`, every step of a group that is not authoritative. A script gone while its
step stays, even emptied, is graded and fails on the missing file. A removed step that runs no such script stays
graded, and every other pull request or hotfix grade runs each step of its base. A gate head whose workflow files
do not have the shape GitHub reads cannot be expanded and gets a failed check.

The same two grades also run each step the graded commit adds, or writes with another command, env, condition,
earlier step or matrix value (`scripts.ci_lab.head_steps`), beside every step of the base, so a commit adds to its
grading and never loosens it. Such a unit is named `<job>/<step>@head`, its worker reads the step from the graded
commit's tree, its key covers that whole tree, and the check text names it. A step of the commit that reads a secret
or a context name the lab has not, whose condition or whose earlier step's condition reads the event name or the
dispatched head, or that the catalog of the base or of the commit excludes, is not run: a gate run is dispatched and
the lab reads it as a pull request, so such a condition could skip here a step GitHub runs. It is named as left to
GitHub's own run. In a group the lab decides GitHub skips that run, so there the unit
stays, the worker refuses it and the group ends without a verdict, which `lab-verdict` reads as a failure.

Before it expands such a grade, the scheduler resolves the merge through `scripts.ci_lab.merges`: one GitHub
read of the pull request and a git read of the merge's parents, run off the scheduler pass and bound in time,
each held under `merges.Background`. A finished resolution, whether it found a merge, found none or failed, waits
for the head it was started for while the scheduler asks its other waiting heads, and one no head reads is
forgotten `KEPT_S` (3600) seconds after a thread began it. A found merge its head has read is reused until
`FRESH_S` (30) seconds after a thread began its resolution, so a rerequest asking again inside that window grades
that same merge instead of reading GitHub again; an absent answer or a failed resolution is read once by its head
and forgotten, so the next pass that asks always reads GitHub again.
`merges.Background.ask` is the ask ahead of a head still in its quiet window: it starts a resolution for a head
that has none and reads nothing, leaves alone one that waits for a thread, still runs or found a merge, and starts
again one that finished with no merge or failed, so a merge GitHub had not built at the first ask is asked for
again on each pass until it is found. The answer asked ahead waits for the read at the end of the window like
any other unread one, also past `FRESH_S`. A quiet head GitHub has no merge for, or refuses the read of, costs at
most one read of GitHub a pass, so at most fifteen in one window of 30 seconds at one pass every 2 seconds, the
`--interval` default, and at most `WORKERS` resolutions run at once however many heads are quiet. Only a read
prunes the table: an answer asked ahead that no head reads, as for a head superseded inside its window, stays
until the next read of any head finds it `KEPT_S` old.
The scheduler names the repository by the address its webhook carried; `merges.Resolver` reads GitHub by the
owner and name in that address, with a token scoped to pull requests read on that one repository, and asks its
mirror by the address itself.
A resolution still waiting for one of the `merges.WORKERS` (4) threads has read nothing, so its head stays held
and spends no try, and the bound of a resolution runs from when a thread began it. A head whose merge GitHub has not
built yet, whose read was refused or unanswered, whose fetch of the merge or its parents failed, or whose
resolution ran past `merges.BOUND_S` (45) seconds, waits out its quiet window again with the try counted in its
waiting entry, under the `UNMERGED_TRIES` (4) one; at that one the lab gives up on asking for a merge of the
head instead, keeps its waiting entry's window from that try unrestarted, and starts the next pass on it at
once with no further read of GitHub, grading the bare head against its event base instead, as it did before
this merge resolution existed, and the grade's required check names that the lab got no test merge within that
many tries, true of every one of those causes. A live grade whose `required` frame goes stale (a release
requirement changed after it started) regrades through the same bound. It has no waiting entry and so no
window: each pass that advances the grade spends one try, unlike a fresh head's hold, and the regrade keeps its
count of tries on the grade document across passes and restarts, so a pull request or hotfix regrade whose merge
has not resolved again yet holds rather than failing the check, and grades the bare head with the same fallback
on the pass after its `UNMERGED_TRIES`th try.

| Input | Read with | Passed to `discover` as |
|---|---|---|
| `.github/workflows/test.yml` | `git show <grader>:.github/workflows/test.yml` | The workflow text |
| `.github/input-keys.json` | `git show <grader>:.github/input-keys.json` | The input key registry |
| Every `.yml` and `.yaml` file directly in `.github/workflows` | `MirrorExpander._workflows`: `git ls-tree -r` of the grader revision, then one `git cat-file --batch` for the matching blobs | The reusable workflows: each file parsed with `yaml.safe_load`, an empty file as `{}`, keyed by file name |

The reusable workflows hold the same files, keys and values as `scripts.ci_wiring.load` returns
for a checked out tree. A file in a folder below `.github/workflows` is not read. GitHub does not
run a reusable workflow from such a folder either.

`discover` walks the static jobs in that order and labels their steps:

- A job with its own `steps` labels them with the job name, such as `lint`.
- A job with `uses: ./.github/workflows/<file>` looks `<file>` up in the reusable workflows. It
  labels the steps of each job of that workflow `<job>/<reusable job>`. The Tests workflow's
  `semgrep` job calls `semgrep.yml`, whose jobs are `scan`, `feature-tests` and `charts`.
- A job of that workflow that calls a further workflow with its own `uses:` has no steps to label.
  `discover` skips it and grades the other jobs of the workflow, and
  [Jobs the lab leaves to Actions](#jobs-the-lab-leaves-to-actions) names it.

A step is a gate step when it has a `run` that calls a tool `static_gates.TOOLS` names or runs
`python` on any module or script other than `basedpyright`, `ruff` and `venv`
(`static_gates.UNGATED_MODULES`). Its gate name is the label, a `/`, then the step's `id`, or
else its name (or the first line of its run) in lower case words joined by `-`, such as
`semgrep/scan/fail-on-findings-new-against-the-base`. Each unit names one gate step, and
its key is `static_key` over the gate name, the head files under the gate's registry paths, the
files under its base paths at the merge base of the head and its base, the grader revision, the
toolchain and the commit id values among `static_gates.COMMIT_ID_FIELDS` (`github.sha`,
`github.event.pull_request.head.sha`, `github.event.pull_request.base.sha`) the gate reads
(see [Inputs per kind](#inputs-per-kind)): `static_gates.gate_commit_ids` restricts
`static_gates.commit_ids`'s resolved values to the names the gate's own `reads` carries, empty for
a gate that reads none, so such a gate's key hashes exactly as it did before this field existed.
`executors._context` reads the same three values from `static_gates.commit_ids`, so the key and
the step the lab runs can never drift from each other. A grade diffs against that merge base, which
is the delivered base whenever that base is an ancestor of the head and the head itself when the
base descends from it: GitHub delivers a pull
request's base with its head, and a base ahead of the fork point would read what dev gained since
as removed by the head. A pull request or hotfix grade that resolved the test merge GitHub built
for its pull request diffs against that merge's first parent instead, and reads its head files,
tree and unit keys from the merge commit rather than the bare head; the context a static unit's
steps read gives `github.sha` as that merge and `inputs.base`/`github.event.pull_request.base.sha`
as the merge's first parent, since that is the base the job and lease carry for such a grade,
while `github.event.pull_request.head.sha` stays the head and the grader follows the merge's first
parent. A bare head grade keeps the delivered base as its grader; the base a grade names stays the
delivered base. A head that shares no history with its base fails expansion. The plan groups units by
label, so each label is one gate with its own check run.

On dev, `python -m scripts.ci_lab.static_gates --root .` lists the gate steps of seven gates:

| Gate | Steps from |
|---|---|
| `lint` | The `lint` job of `test.yml` |
| `type-gate` | The `type-gate` job of `test.yml` |
| `semgrep/scan` | The `scan` job of `semgrep.yml` |
| `semgrep/gates` | The `gates` job of `semgrep.yml` |
| `semgrep/feature-tests` | The `feature-tests` job of `semgrep.yml` |
| `semgrep/charts` | The `charts` job of `semgrep.yml` |
| `test-count` | The `test-count` job of `test.yml` |

The `type-gate` gate step carries `TYPE_GATE_DIRECT_IMPORTERS: "1"` in its own step env, so this
gate and the lab unit `discover` builds from it grade only a pull request's changed files and
their direct importers. A separate `type-gate-tree` job grades the whole tree against its own
committed baseline at promotion; it runs on the gate's dispatched run on `dev`, and on any other `workflow_dispatch` whose
`admission` job succeeded (a plant proof), outside `STATIC_JOBS`, so the lab never discovers or
runs it, and its verdict stays with Actions.

Dev's `delivery.yaml` lists `lint`, `type-gate` and `test-count` under `lab.authoritative`, so on a pull
request those three Actions jobs are skipped and `Gate — Required` reads `lab/lint`, `lab/type-gate` and
`lab/test-count` in their place. `docs` and `writer-lock` stay on Actions because lab units have no Docker
daemon. The `semgrep` job stays too: the lab grades only its `scan`, `feature-tests` and `charts` parts, and
an authoritative gate with no unit posts skipped, which `Gate — Required` reads as red. The Semgrep incident
rule `lab-authoritative-gate-the-lab-cannot-grade` refuses those three names in the list, and
`python -m scripts.feature_checks.lab_authority` prints whether a checkout still holds the list, each
gate's authority, its lab check and the skip clause of its job, and refuses a static gate step of the
three listed jobs that reads a commit id context name outside `static_gates.COMMIT_ID_FIELDS` (one equal to
`github.sha` or ending in `sha`, excluding an earlier step's `steps.<id>.outputs.*`, `.outcome` or
`.conclusion`), or whose own run text or that of an earlier step whose output it reads names `GITHUB_SHA`
or runs `git rev-parse` in the shell, invisible to `reads` and so to the static key either way, with
`FAIL: the checkout lacks every gate of lint, type-gate and test-count reading only commit ids that its static key carries`.
Hazard: while the lab posts no `lab/lint`,
`lab/type-gate` or `lab/test-count` check on pull request heads, `lab-verdict` reads each missing verdict as a
failure once its 1200 second wait ends and `Gate — Required` fails every pull request. A unit the lab
lost leaves its check neutral, which fails the gate until the check is requested again. A gate is
listed only once its shadow report holds the acceptance rule over fifty heads. `AGENTIHOOKS_LAB_OFF=true` as a repository
variable hands the three gates back to Actions without a merge. A comma separated list of jobs, such as
`AGENTIHOOKS_LAB_OFF=type-gate,test-count`, hands back only those and leaves `lint` to the lab. A list with a
name no workflow job has hands every gate back, as does any other value but `false` or an empty one. A gate
run reads the switch through the code of its base, so the list works once a release carries it.

The eight lint steps that read `github.head_ref`, `github.ref_name`, `github.base_ref`,
`github.event.before`, `github.event.merge_group.base_sha`, a network, Docker or an earlier
repository checkout moved to the `lint-actions` job, and `test-count`'s own
`record-the-head-count-for-the-next-queue-group` step moved to the `collect` job; neither job is
in `STATIC_JOBS`, so `discover` never walks either one. A Python command that passes inline code,
`python -c '...'` or a combined form such as `python -Ic '...'`, makes no gate, whatever that code
imports, repository modules included; a step stays a gate only through its other commands. So
`type-gate`'s `install-dependencies` step and `test-count`'s `install-dependencies` and
`fetch-the-base-suite-count-recorded-on-dev` steps stay in their jobs but drop out of discovery
by that rule alone. A step whose verdict the lab must grade runs a module (`python -m`), a script
file or a script on standard input (`python -`), and
`test_the_real_static_jobs_leave_only_their_setup_and_record_fetch_steps_without_a_gate` names
every run step of the static jobs that `discover` yields no gate for today, the three that pass
inline code among them, so a new one is a decision.

Before pull request
[#11978](https://github.com/the-cloud-clockwork/agentihooks/pull/11978), the expander passed only
the workflow and the registry. The `semgrep` job's call to `semgrep.yml` then failed discovery
with `semgrep uses ./.github/workflows/semgrep.yml, which was not given`, so every agentihooks head
was dropped as `cannot expand` and the lab graded none at any class.

#### What a gate's steps read

A step's `if` condition and the `${{ }}` expressions in its `env` read context names.
`discover` records four things on each `StaticGate`:

- `producers`: the earlier steps of the gate's job whose `steps.<id>.outputs.<name>`,
  `steps.<id>.outcome` or `steps.<id>.conclusion` the gate reads, followed on through the names
  each such step with a `run` reads, in job order. A `uses` step can be a producer, but the lab
  never runs it, so its own `if` and `env` are never read.
- `reads`: every name the gate and its producers with a `run` read, sorted.
- `matrix`: each `matrix.<key>` in `reads` that the job's `strategy.matrix` holds at one value,
  with that value. A key that lists one value qualifies. A matrix written as an expression, or
  one with an `include`, gives none, since an `include` can add a combination with another value.
- `missing`: the names in `reads` the static executor cannot supply.

The static executor supplies these names:

| Name | Value |
|---|---|
| `inputs.base`, `github.event.pull_request.base.sha` | The lease's base revision: the merge's first parent for a resolved pull request grade, its event base otherwise |
| `github.sha` | The lease's graded commit, the test merge GitHub built for a resolved pull request, when it names one, else the lease's head |
| `github.event.pull_request.head.sha` | The lease's head, whether or not the lease names a graded commit |
| `github.event.inputs.head` | Empty: only a dispatched gate run names a commit to grade, and the lab stands aside when it is not the run's own |
| `github.event_name` | `pull_request`, at every class, since a static unit's key holds no class |
| `github.run_id` | The lease's job id |
| `github.run_attempt`, `github.run_number` | `1` |
| `runner.temp` | The unit's run folder, the `$RUNNER_TEMP` its steps see |
| `matrix.<key>` | The value the gate's `matrix` records |
| `secrets.<NAME>` | The worker's `CI_LAB_SECRET_<NAME>`, or empty when the worker has no such variable. Only the secrets the gate reads join the context |
| `steps.<id>.outcome`, `steps.<id>.conclusion`, `steps.<id>.outputs.<name>` | Set as each producer runs |

Since the event is `pull_request` in every class, a lab unit runs or skips each step as a pull
request run of Actions does. A merge group, promotion or backfill grade can therefore differ from
that class's Actions run: a step whose `if` needs another event is skipped, and a step whose `if`
needs `pull_request` runs. No lab gradable gate reads the event name on dev, and
`tests/ci_lab/test_static_gates.py` pins that empty list, so a new one fails the test until someone
checks the pull request event keeps its verdict. The three gates that once read it —
`lint/prove-the-mutation-gate-kills-with-the-real-test-and-fails-with-a-weakened-one` and
`test-count/fetch-the-base-suite-count-recorded-on-dev` and
`test-count/record-the-head-count-for-the-next-queue-group` — moved out of `lint` and `test-count`
into `lint-actions` and `collect`, neither of which `discover` walks.

`scripts.ci_lab.run_static.run` runs the producers before the gate, in job order, in the gate's
sandbox and run folder, and gives each its own `GITHUB_OUTPUT` file. A `uses` producer, or one
whose `if` is false, has outcome and conclusion `skipped`. A producer that exits 0 has outcome and
conclusion `success`, and its `name=value` output lines become its outputs. An output that no step
wrote reads as empty. A producer that exits non zero, or runs out of time, ends the unit with its
own code and log, and the gate never runs, as Actions ends the job. Any other output line,
including a delimited multi line block, raises `<id> wrote an output line that is not name=value`
without the line's text.

The executor writes no secret value into the unit report or log. As Actions masks a secret, it
replaces each non empty secret value the gate read with `***` in the unit log and in the step
summary the report carries.

A gate with any missing name is not lab gradable. The expander leases no unit for it, so its
verdict stays with Actions. `python -m scripts.ci_lab.static_gates --root .` prints each gate's
producers by id, its `reads`, its `matrix` and its `missing`. On dev no discovered gate is missing
a name: `lint/refuse-changelog-fragments-named-off-the-branch-or-opening-without-a-section-heading`
(missing `github.head_ref`, `github.ref_name`) and `lint/artifact-sanity-checks` (missing
`github.base_ref`, `github.event.before`, `github.event.merge_group.base_sha`) moved to the
`lint-actions` job, which `discover` never walks.

Before pull request
[#12486](https://github.com/the-cloud-clockwork/agentihooks/pull/12486), the executor supplied
neither `github.event_name`, `runner.temp` nor any `matrix.<key>`. Three of the four `test-count`
gate steps and `lint/prove-the-mutation-gate-kills-with-the-real-test-and-fails-with-a-weakened-one`
were not lab gradable, and `test-count` was not a static job.

Before pull request
[#12422](https://github.com/the-cloud-clockwork/agentihooks/pull/12422), the context held only
`inputs.base`. A gate that read any other name raised `no value for '<name>' in the context`
before its step ran, so its unit was requeued once and then lost.

#### Which grades run static units

[Expansion frames a head by its class](#scheduler-loop), and the frames keep these static gates:

| Class | Static gates with units |
|---|---|
| Pull request, hotfix | `lint`, `type-gate`, `test-count` and `semgrep`. The pull request rules name the job `semgrep` (`scheduler.PULL_REQUIRED`), and its frame takes the units filed under the `semgrep/scan`, `semgrep/gates`, `semgrep/feature-tests` and `semgrep/charts` labels, in that mapping's order: each required job grades its own units and those of every label that starts with the job and a slash |
| Merge group | `test-count`, the one static job the queue rules require (`scheduler.QUEUE_REQUIRED`) |
| Promotion, backfill | All seven |

#### Jobs the lab leaves to Actions

The pull request rules also require `docs` and `writer-lock`. The lab frames both as gates without
units, so their Actions jobs keep the verdict. `scripts.ci_lab.static_gates.CI_ONLY` names each
with its reason, and `ci_only` lists them with one more kind of job:

| Job | Reason |
|---|---|
| `docs` | It builds the pages with the Jekyll image under `docker run`, and lab units run with no Docker daemon |
| `writer-lock` | It runs a Postgres container and calls nested reusable workflows, and lab units run with no Docker daemon or network |
| `<static job>/<job>` | A job of a workflow a static job calls that calls a further workflow. Its reason names that workflow |

`--ci-only` prints one JSON line per such job in workflow order:

```bash
python -m scripts.ci_lab.static_gates --root . --ci-only
```

```json
{"job": "writer-lock", "reason": "runs a Postgres container and calls nested reusable workflows, and lab units run with no Docker daemon or network"}
{"job": "docs", "reason": "builds the pages with the Jekyll image under docker run, and lab units run with no Docker daemon"}
```

#### A head that cannot expand

The pass that releases a head from its lane catches a `ValueError`, `KeyError`, `SyntaxError`,
`yaml.YAMLError`, `jsonschema.ValidationError` or failed git command from expansion. A promotion or
backfill head raises the `SyntaxError` when a changed Python file under `hooks/` or `scripts/` does
not parse, as mutation expansion compares that file with its base. It records
the action `cannot expand <head>: <error>` and drops the head: the head has already left
`agentihooks-ci:waiting` and is not put back, so none of its units is graded. `Scheduler._refuse` then posts
one completed `lab-shadow/required` check run with conclusion `failure` on the head, whose summary
reads `cannot expand <head> against <base>: <error>`, so the head still shows a lab status. For a
failed git command, `<error>` is the command and its exit status followed by git's error output,
such as `fatal: Authentication failed` or `fatal: unable to access ...: Could not resolve host`,
collapsed to one line and cut to 600 characters; `git_auth.failure` masks any credential in a URL,
in the command or its output, as `***@` before that cut. The refusal of a plant head whose dev
merge base git cannot resolve carries the same text. A head
with no plan has no authoritative gates, so the check posts under the shadow name. A post of that
check that the App token, GitHub or the network refuses is recorded as
`cannot post the failed required check on <head>: <error>` and not retried, since the dropped head
keeps no grade, and the pass goes on. A head refused a second time in this pass, from another
waiting entry under a different lane, finds its required check already completed and that is
recorded instead of posted again, so the pass still goes on. A head pushed to a grade ref gets no
check run, since GitHub does not hold that head; `unexpanded.keep` stores a closed failed grade for it
instead, which [`GET /grades/<sha>`](#grades-of-a-commit) returns with the error and its type. A
manifest fetch that raises `FetchPending` or `FetchUnanswered` holds the head again instead, as
`holding <head>: <error>`, until the tenth `FetchUnanswered` in a row drops the head with this
check run, a rate limit not counted; [Test units](#test-units) describes both. The scheduler service prints
each action on its own line:

```bash
kubectl logs -n ci-lab deploy/ci-lab-scheduler | grep 'cannot expand'
```

| Text after `cannot expand <head>:` | Cause |
|---|---|
| `<repo> lacks lab inputs at <sha>: <paths>` | The grader revision `<sha>` carries no `.github/workflows/test.yml`, `.github/input-keys.json` or `delivery.yaml`, each missing one named, so the repository is not set up for the lab. Promotion and backfill expansion need only the first two; deciding the gate of main also requires the promotion head's `delivery.yaml`. Its absence names the repository, promotion commit and path and posts no gate of main |
| `<job> uses <uses>, which was not given` | A static job calls a workflow that is not a file directly in `.github/workflows` at the grader revision, such as a workflow of another repository (`<owner>/<repo>/.github/workflows/<file>@<ref>`), or the caller passed no reusable workflows |
| `<gate> names two gate steps` | Two gate steps resolve to the same gate name |
| `'steps'` or `'jobs'` | The called workflow has no `jobs`, or one of its jobs has neither `steps` nor `uses` |
| A YAML parse error | A workflow file directly in `.github/workflows` at the grader revision does not parse, even one that no static job calls |
| `no dependency manifest at or before <base>` | A merge group, promotion or backfill head needs [test units](#test-units) and no commit on the base's first parent chain has a stored or fetchable manifest |
| A `jsonschema` message, such as `0 is less than the minimum of 1` or `Additional properties are not allowed ('max' was unexpected)` | The grader revision's `delivery.yaml` breaks its schema. A hotfix, pull request or merge group head reads it for its authoritative gates and a merge group head also for its [entry limit](#configure-the-entry-limit), so every such head graded at that revision is dropped. The lines after the message name the schema rule and the instance path, such as `On instance['lab']['queue']['full_suite_entries']` |

#### A head no node mirror can hold

Each CI node's cache mirrors only the repository's `refs/heads/*` and `refs/pull/*/head` refs, never the test
merge `refs/pull/*/merge` GitHub builds and replaces, so a worker's lease API bundle request is the only path a
graded commit reaches a node, and so a
worker cannot fetch a commit no such ref reaches, such as the head of an ejected merge group whose
`gh-readonly-queue` branch is gone. Before the scheduler expands a released head it asks
`MirrorExpander.reachable`, which lists those refs with `git ls-remote`, once for all heads a pass
releases, and accepts the head when a
ref names it or when the dev branch head, fetched into the scheduler's mirror, descends from it. It
never fetches the head itself, since GitHub may no longer serve it. Any non-zero exit of the
ancestor check reads as not reachable, including the exit 128 git gives for a head the scheduler's
mirror does not hold. A head that check refuses is retired with the action
`retiring <head>: no branch or pull request head ref of <repo> carries <head>`: it gets no grade and
no unit, so no worker leases one. A unit whose commit the remote stops serving after it was
queued fails its fetch with git's `not our ref` or `unadvertised object`. The node mirror refuses a head
pushed within the last minute the same way, because the node cache refreshes it about once a minute:
on 1 January 2027 a type gate unit leased 30 seconds after its head was pushed ended `unserved` one
second before the refresh that brought the head. So `executors.Trees` reads the mirror's `fetched-at`
stamp before each try (`node_refresh.watch`) and, once the mirror refused, waits outside the pod's tree
lock and while the lease heartbeats until the node cache writes a later stamp, at most
`node_refresh.WAIT_S`, 150 seconds, and at once when that refresh came while the try ran; then it cuts
the tree again, at most `executors.REFRESH_TRIES` times, 2. A head that arrived is graded as if it had
been there, and its report counts no fetch, since the pod's store borrows the mirror's objects. A head,
a base, a grader revision and a private tree all wait this way. A graded commit is asked of the mirror
once and then of the scheduler's bundle; only a commit the mirror refused and no bundle brought waits
for the refresh, which brings only a commit a branch or a pull request head ref carries, never a pull
request's test merge. When
the stamp does not move within the wait, the mirror has no stamp, or two refreshes did not bring the
revision, the worker completes the unit as
`unserved` instead of leaving it to reap and lease again. `unserved` fails its
gate closed, never neutral, and the store keeps no verdict for it. The scheduler retires the job only
when no branch or pull request head ref carries its head and the dev head does not descend from it, so
no new enqueue of a head nobody wants leases it again; on a head GitHub still wants, or when its refs
cannot be read, the job stays retryable and the next push or enqueue of the head grades it again;
`agentihooks ci lab rerequest` takes only a neutral check. Any other fetch failure still crashes the unit to reap. A pull request head also gets one completed `lab-shadow/required`
check run with conclusion `failure` and that summary; a hotfix, merge group, promotion or backfill
head gets none. Such a pull request head is never the current head of a pull request, since GitHub
keeps `refs/pull/<n>/head` on each pull request's last head, so the post marks a superseded commit
and holds no merge. That post is tried once, like the cannot expand post: a refusal by the App
token, GitHub or the network ends the same action with
`; cannot post the failed required check on <head>: <error>`, is not retried, and the pass goes
on. A head retired a second time in this pass the same way finds its required check already
completed and that is recorded instead of posted again. A head pushed to a grade ref skips the
reachability check, since the lab remote serves it. A failed `git ls-remote` raises like any
other failed git command, so the head takes the [cannot expand](#a-head-that-cannot-expand) path.

#### The worker reads the same workflows

The static executor finds its gate again on the worker. `scripts.ci_lab.executors.gate(grader_tree,
name)` runs `discover` over the grader tree it cut for the lease, with `ci_wiring.load(grader_tree)`
as the reusable workflows, and returns the gate step the unit names. When that discovery raises,
or the grader workflow has no gate step of that name, the unit ends with no outcome. The worker
prints `ci-lab worker: unit <job> crashed: <error>` and its traceback to its standard error and the
lease expires, so the unit follows the expired lease rule of step 6 of the
[Scheduler loop](#scheduler-loop).

#### What a failed unit's check run shows

A gate's check run text shows, ahead of its unit keys, the last 4096 characters of each failed
static or test unit's stored log, `lab/<kind>/<digest>/log.txt`, with secret patterns redacted, in a
fence under the unit key, so a reader of the check run alone sees why the gate failed. The
blocks together stay within half of GitHub's 65535 character text limit; past it the blocks that
fit end with a note that the later ones are left out. The scheduler stops reading once the tails
read fill that half or it looked at 50 failed units, and the summary counts the units whose log it did not read.

A failed static or test unit with no log to show is named in the summary with the reason: none is
stored, because the worker uploaded none or it expired, the stored log is empty, or GitHub no longer
served its commit. A passing unit adds no log, and the required check shows only unit keys.

A static unit that ends red with a blank log writes the step that ended and its exit code or time limit to
its log, so its check run shows that line. A log with any output is kept as written.

A unit the lab lost, one that ended `lost` or `crash` once its lost retry was spent, shows a
log too, after those of the failed units and within the same limits. It says that the lab reached no
verdict on the unit, names the worker of each attempt and how the attempt ended, with the first line
of any crash reason cut to 500 characters, and ends with the retries spent. Secret patterns are redacted:

```
The lab lost this unit and reached no verdict on it: this is not a failed test or check.
Attempt 1 on worker-a: its worker stopped renewing the lease
Attempt 2 on worker-b: its worker stopped renewing the lease
Retries spent: 1
```

The scheduler writes that log from the unit's record in `lab/grades/<run>/units/<key>.json` and stores
no `log.txt` for it. A dropped unit, whose job record was gone, shows none.

A check run that concludes `neutral` adds one line below its unit keys naming how many of its
units ended without a verdict, their keys, and that `agentihooks ci lab rerequest` on the check run
url grades them again.
A failed or cancelled check adds no such line, whatever its units lost. That line names at most 50
unit keys and counts the rest, so a grade of thousands of units stays under GitHub's 65535 character
summary limit. The poster cuts any longer summary, adds a note that it did, and keeps the run, grader,
details and unit key lines after it.

#### A head whose packages the cache lacks

Every unit of a head runs on the environment its lock names, so one unit that misses a package answers for all of
them. When a worker names missing packages, the scheduler's next pass drops the head's pending units and ends every
open unit of each live grade of the head as `unbuilt`. A unit another worker leased before that pass, which runs every
2 seconds, ends on its own and is not tried again. The refused grade retries nothing, whatever `lab.retry` says, and a
unit that already ended keeps its verdict. Each check that holds an `unbuilt` unit says so once:

```
The lab refused this head: its environment needs packages the lab's package cache does not hold: tree-sitter, mcp==2.0.
```

The names are the ones uv printed, at most 50, so a resolve that stops at its first miss names one. The checks
conclude `neutral` unless a unit already failed, since the head did nothing wrong. The pass prints
`refused <run>: the package cache lacks <packages>`, and the grade carries them as `refusal`. A node that never
finished warming names no package, so its units still crash and run once more. `tests/ci_lab/test_unbuilt_head.py`
covers this as `lab-unbuilt-head-refused`.

##### The lab loads the packages and grades the head again

The refusal of a head of the repository also asks the node cache for the packages of that head's lock and of its
base's, and the check says so with the try it is. `scripts/ci_lab/loads.py` keeps the ask with the lock, the excludes and the project's
dependency lists of the head, of its base and, for a pull request grade, of the test merge it was graded on. The warmer of each
node reads the ask on its next pass, loads the packages into a cache folder of that lock's own and answers; see
[Loads for refused heads](ci-lab-node-cache.md#loads-for-refused-heads). Once every node that asked within the last 5
minutes answered that it holds them, the pass prints `grading <head> again: the node cache holds its packages` and
grades each refused grade of the head again as a rerequest does.

| Case | What happens |
|---|---|
| The head is a pull request head from a fork, or only a merge queue branch or no ref of the repository names it | Nothing is loaded and the refusal stands. A head counts as the repository's own when it is the tip of one of its branches, merge queue branches left out, when it is the head of a gate run and the dev branch reaches it, however far dev has moved on, or was pushed to a lab grade ref and no GitHub ref names it |
| Its lock or `pyproject.toml` cannot be read | Nothing is loaded and the refusal stands |
| A node could not load the packages, or not every node answered within 15 minutes | The try is spent; the pass prints `loading the packages of <head> once more` |
| The second try failed too | `gave up loading the packages of <head>: its refusal stands`. `agentihooks ci lab rerequest` or a new push grades the head once dev carries the packages |
| The head is refused again after its packages were loaded | It spends the next try; the third refusal asks nothing |
| A newer head took the lane, or waits in it | The older head is not graded again |
| 8 heads are loading at once | A further head is refused with no load |

A head is tried twice (`loads.TRIES`). Its ask and its cache folders are forgotten a day after its last try.
`tests/ci_lab/test_loads.py` and `tests/ci_lab/test_head_cache.py` cover this as `lab-head-packages-loaded`.

#### How a completed check run names its failed and lost units

The summary of every completed check run with units, the required check included, carries a line
`Units: F failed, L lost, P passed` and one line per failed or lost unit with its state, kind, whole
key and a link. A unit that failed, then passed on identical inputs, counts as passed and has a line of its own after
those, `passed only on its retry`, with the link to its report, whether this grade ran it or read it from the store.
A cancelled check carries neither. The link opens the unit's stored `report.json`; its
log is beside it as `log.txt`. A unit that ended with no stored verdict, such as a lost, crashed or
dropped one, links `lab/grades/<run>/units/<key>.json` instead: its outcome, worker, attempts and
lease history, or that its job record was gone. An `unbuilt` unit is in the count `L lost` and its line reads `refused (unbuilt)`; only
the unit that was tried has a record, and the others show no link. When the lines pass GitHub's summary limit, the ones
that fit end with a link to `lab/grades/<run>/checks/<check>.txt`, which holds all of them.

The links name port `9108` on the host of `CI_LAB_URL`, and the path is the object's own path in the
bucket. That port answers `GET` for these four kinds of object with secret patterns redacted, and 404
for every other object. A report or record is redacted one JSON string at a time, so it stays valid
JSON. With no `CI_LAB_URL` a line shows the object path without a link. A link works
as long as its object is stored: the deployed bucket expires `lab/test/` after 7 days and keeps the
records and pages under `lab/grades/`.

#### Limitations

- Only workflows directly in the grader's `.github/workflows` resolve. A static job that calls a
  workflow of another repository cannot expand.
- A reusable workflow resolves one level deep. A job of the called workflow that calls a third
  workflow gets no units, and its Actions job keeps the verdict; `--ci-only` names it.
- Every expansion parses each workflow file directly in the folder, so one file that does not
  parse drops every head the lab grades at that grader revision.
- The scheduler reads the grader tree with the discovery code of its image, which follows the
  `lab` tag of `agentihooks-swarm` by digest. A change to how gates are read that lands on `dev`
  together with the tree that needs it is misread until that tag moves to an image that holds it:
  after the job split the scheduler image then running graded the step `Install dependencies` as a
  unit of test count and of type gate. The `lint-actions` step `Hold the static gates the released lab reads equal to the
  gates the head reads` refuses such a head; it compares with `main`, which can be older than the
  running image.
  `python -m scripts.ci_lab.discovery_parity --released DIR --base DIR --head DIR` reads the gates
  a lab grades three times, each as the names the discovery command line of a code folder prints
  for a tree, less a gate that misses a context name and the names the catalog reader of that
  same code finds in the tree's exclusion catalog: the `scripts` folder of `main` over the head,
  the head's own code over the head, and the `scripts` folder of `main` over the base. The lab
  reads the base tree for a hotfix, pull request or merge group head and the head tree for a
  promotion or backfill head, so the head tree stands for what the lab grades once the head is on `dev`:
  every later pull request has it as base and its own promotion grade reads it. The command exits
  1 when the first reading differs from both others, and names the gates only one side grades; a
  released code that cannot read the head while it reads the base is refused without gate names,
  and so is a head its own code cannot read. A head whose tree both codes read alike passes and
  prints the count of gates; a head the released code reads unlike the head's code but as it
  reads the base, as when a head changes only how gates are read, or that it cannot read as it
  cannot read the base, passes with a notice and no count. Land the change to how gates are read first, and the tree that
  needs it once a release holds that change. The step runs the module from the grader copy, and
  from the head copy only on the pull request that introduces it, whose grader holds none.

#### Verify

List the gate labels discovery finds in a checkout, which match the keys a promotion grade's plan
holds:

```bash
python -m scripts.ci_lab.static_gates --root . \
  | python -c 'import json,sys; print(sorted({json.loads(line)["job"] for line in sys.stdin}))'
```

```text
['lint', 'semgrep/charts', 'semgrep/feature-tests', 'semgrep/gates', 'semgrep/scan', 'test-count', 'type-gate']
```

The `checks` of a promotion grade hold one key per gate with units, so the seven static gates
appear there beside `unit`, the mutation gates the head has units for and `required`:

```bash
curl -s http://lab:8800/grades/<sha> | jq '.grades[] | select(.class == "promotion") | .checks | keys'
```

| Guard | What it holds |
|---|---|
| `tests/ci_lab/test_scheduler.py::test_the_mirror_expander_expands_the_real_tests_workflow_with_its_reusable_workflows` | `MirrorExpander.expand` over a git origin holding the repository's real workflows and registry keys one unit per gate step that `discover` lists, under the same labels, `semgrep/scan`, `semgrep/feature-tests` and `semgrep/charts` included |
| `tests/ci_lab/test_executors.py::test_gate_returns_a_gate_of_a_reusable_workflow_the_real_tests_workflow_calls` | `executors.gate` over the repository tree returns a `semgrep/` gate step equal to the one discovery lists |
| `tests/ci_lab/test_scheduler.py::test_the_mirror_expander_keys_static_gates_from_git_objects_without_a_checkout` | The reusable workflows hold only the `.yml` and `.yaml` files directly in the folder, an empty file as `{}` |

The first two tests map to the `lab-reusable-workflow-gates` entry of `feature-map.json`. Before
the fix, both failed with `ValueError: semgrep uses ./.github/workflows/semgrep.yml, which was not
given` in
[Tests run 44270664482](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44270664482/job/134686811797),
and both passed in
[Tests run 44272811567](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44272811567).

#### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| A head gets no grade and no check runs, and the scheduler log reads `cannot expand <head>: semgrep uses ./.github/workflows/semgrep.yml, which was not given` | The scheduler runs an image older than pull request #11978, so its expander passes no reusable workflows | `kubectl -n ci-lab get deploy ci-lab-scheduler -o jsonpath='{.spec.template.spec.containers[0].image}'` names an image that carries the fix; the scheduler follows the `lab` tag of `agentihooks-swarm` |
| The same text names a workflow you just added to a static job | The called file is in a folder below `.github/workflows`, or not on the grader revision yet. A pull request, hotfix or merge group grade reads the base, so a new workflow counts only once the base holds it | `git ls-tree --name-only <grader> .github/workflows/` lists the file |
| Every head graded at one grader revision is dropped with a YAML error | A workflow file directly in `.github/workflows` at that revision does not parse | In a checkout of that revision, `python -c 'import pathlib,yaml; [print(p) or yaml.safe_load(p.read_text()) for p in sorted(pathlib.Path(".github/workflows").glob("*.y*ml"))]'` prints each file before parsing it, so the last name printed before the traceback is the file |
| The worker's standard error reads `ci-lab worker: unit <job> crashed: ValueError('semgrep uses ./.github/workflows/semgrep.yml, which was not given')` | The worker runs an image older than the fix while the scheduler expands with it | The `ci-lab-worker` image, which follows the `lab` tag; the unit's lease expires and follows step 6 of the [Scheduler loop](#scheduler-loop) |
| A pull request grade passes `semgrep` with no units | The scheduler runs an image from before pull request frames graded reusable workflow job units under their calling job; that frame looked the job `semgrep` up by its bare name while its units sit under the `semgrep/` labels | The `ci-lab-scheduler` image, read as in the first row, names an image built before the change to pull request frames that this row describes; see [Which grades run static units](#which-grades-run-static-units) |

### Test units

`scripts.ci_lab.expand_tests.units` turns the dependency manifest into test units of kind `test`:
one per `expand_tests.batches` batch, with batches cut at `BATCH_SECONDS` (60) by the seconds of each
test: the ones the lab measured itself, and the head's `.test_durations` for a test it never measured.
Each unit's key is `digests.test_key` over its tests' fingerprints on the head tree, the blob ids of the files its tests opened outside the manifest (their records' `outside`
list), the pytest invocation and the toolchain. The expander reads every head file in one
`git cat-file --batch` for the fingerprints, and `fingerprints` hashes each tree file at most once
per call, however many tests open, own or reach it.

A batch starts as one test file. A file is split only when its tests' summed durations pass 60
seconds and none of its tests carries an xdist group. `expand_tests._parts` then deals its tests,
longest first, each to the lightest part, and keeps the smallest part count from two up whose
parts each fit 60 seconds; when no count below the file's test count fits, every test is its own
batch. A test with neither time counts 0 seconds, and a head whose tests all lack one expands with no
durations, so each of its test files is one batch.

On a promotion or backfill head `expand_tests.joined` then puts whole files, in path order, into one unit while their
summed durations fit 60 seconds; it passes over a split or longer file between them. Here a test with
neither time counts the mean of the known ones, and with no durations nothing is joined. The parts
of a split file, a file over 60 seconds and a module that changed since the manifest stay units of their own. A merge
group or plant head joins nothing, since it picks units by the files they hold. Starting a unit costs about 9 seconds
beside its tests, measured on 111 units of 26 December 2026 ([issue
17003](https://github.com/the-cloud-clockwork/agentihooks/issues/17003)), while the median file holds 2.5 seconds of
tests.

`scripts.ci_lab.measured_times.MeasuredTimes` keeps the seconds of each test per repository. The scheduler takes them
from the `durations` of a passed test unit's report, saves them when a grade completes to
`lab/times/<owner>--<name>/<save>.json`, two saves at most, and reads the last one after a restart. A kept time moves
only to one more than twice or less than half of it and over 0.25 seconds away: a unit cut anew has another key and
loses its cached verdict, so the small swings of every run may not reach the cut. Nobody has to refresh
`.test_durations` for the lab; it answers for a test the lab never measured.

`MeasuredTimes.cut` gives the expander these seconds together with the path of a stored copy of them,
`lab/cut-times/<owner>--<name>/<copy>.json.gz`, and the grade state keeps that path in `times`. The
[audit](#reuse-audit) cuts the head again with that copy, so it needs no save, of which only two stay. A copy is written
when a time moved since the last one and at the first cut of a new scheduler. It leaves three days after the next one took
its place; a closed grade is kept two days, so a grade that stayed open more than a day longer than its copy was the
newest can outlive it.

The manifest is older than the head, so it can name tests the head no longer holds, and one such name
ends pytest before the batch's first test. `units` compares each listed module's blob on the head with
its blob at the manifest's commit. A module that changed runs whole, as one unit whose member is the
module's path, and a module the head lacks makes no unit. A merge group picks a whole module unit when
its entries invalidate any test the manifest lists for that module. Parameter ids can change while
their module does not: `run_tests.run` runs a batch that ended before any test ran again on its whole
modules. When those lack a name the batch holds, that run counts as the first attempt, not as the
retry of a flake. A whole module that holds no test passes.

The exit code of pytest alone does not pass a batch. `run_tests` copies the plugin `scripts/ci_lab/batch_record.py`
into the attempt's site folder, and the run's controller records there whether a worker finished collecting and which
collected tests never ended. An exit of 0, or of 5 for no tests ran, counts only with a record in which a collection
finished and every collected test ended. Any other such attempt is a failure, and its log ends with
`CI lab: the test run broke:` and the reason. So a file that kills its worker at import is red after the retry, while
a file that holds no test passes. The option stays out of the test keys. The plant `unit.broken-batch` adds such a
file.

A unit has no Docker daemon and no network. A test that needs one carries `@pytest.mark.docker` or
`@pytest.mark.network` itself, never through its module or class; `expand_tests.LEFT_OUT` lists the two.
`expand_tests.without_left_out_tests` reads the markers from the head's test sources and leaves those tests out of the
batches and out of the merge group choice, while the plain tests of the same module stay.
`PYTEST_INVOCATION` also deselects the markers, for a module that runs whole. A module that holds only
such tests makes no unit. They run in the Tests jobs on GitHub Actions, which have Docker and the network.

A test that runs past its limit, 60 seconds unless its marker says otherwise, ends as in the unit legs: `run_tests`
adds the thread timeout method and the plugin `tests.ci_leg_evidence`, which ends the worker at once, even inside a
native call that releases the interpreter lock, and prints the test's name and stacks in the log. The test does not
run again in the same attempt, since the lab gives it no retries there. These options
only change how a hung test ends, so they stay out of the test keys. The stacks of a crash in native code are added
at the end of the log.

Browser tests run in the lab. Every unit, mutation units included, receives the worker's
`PLAYWRIGHT_BROWSERS_PATH`, the folder of the Chromium its image holds. That Chromium belongs to one Playwright
version, so a head that pins another version needs a worker image built with it.

`tests/browser_marker.py` holds the marker rule on every test run: a test without its own
`@pytest.mark.browser` fails when it skips for a missing Chromium, or when a fixture it uses is an open
browser. A test that carries the marker skips without Chromium on a workstation and fails in a lab unit,
so a browser the lab cannot start is red. Under a mutant it keeps its skip, since a failure there would
count as a kill. A test that opens the browser in its own body is caught only where Chromium is missing.

| Head | Unit job |
|---|---|
| Pull request, hotfix | No test units; the manifest is read for the [mutation units](#mutation-units) only, beside the pass, by the search described there, and not at all when the head changes no function mutants come from |
| Plant pull request | The listed batches whose test module the plant changed and each test module it added or changed that the manifest does not list; none when it touches no test module. A plant that changes no test module and no function mutants come from reads no manifest for its grade and never waits for one |
| Merge group | The batches that hold a test the group's entries invalidate, or every batch when `interaction.decide` returns `FULL` |
| Promotion, backfill | Every batch, and one unit per test file of the tree that the manifest does not name and no batch holds; the verdict store is not consulted for the choice |

A push to `dev` is graded as a promotion. When the manifest its plan reads misses test files, because a unit shard of
that gate gave no part or because the files are newer, the text of its `unit` and `required` checks says how many:
`<count> test files are in the tree and not in the test list of <commit>, so each runs in a unit of its own.` A deleted
file gets no unit, and neither does a file whose every test needs Docker or the network. A manifest that names every
file adds nothing and says nothing.

The [mutation units](#mutation-units) of a promotion or backfill head are built from the same
manifest and test fingerprints.

The manifest comes from `scheduler.StoredManifests`: the packed manifest at
`lab/manifests/<owner>--<name>/<commit>.json` (`objects.manifest_folder`) of the first commit on
the first parent chain of the head's base that has one. Runners cannot reach the lab store, so the
lab pulls each manifest itself. Unless the base has one stored, one search, `manifests.nearest`, covers every
commit of the chain ahead of the nearest stored one: it lists the hundred newest gate runs of the Tests workflow and
the hundred newest `dep-manifest-packed` artifacts, takes the nearest commit a dev run graded, the one its title names
or else the one it started on, that kept a live artifact, and downloads that archive with a token
the lab's GitHub App scopes to actions read (`manifests.Actions`, one per repository through
`manifests.Fetcher`). Its `packed.json` is written once at that commit's key, so a stored commit is
never fetched again. `manifest_cache.Bases` keeps the two last used manifests of each repository
unpacked in the scheduler's memory, so a manifest is parsed once, by its fetch or its first read,
however many heads expand on it. While a head that gets test units waits, for its quiet window or for the end of an
earlier `dev` grade, `lists_ahead.Ahead` reads the manifest and its notes on one thread beside the pass, one head at a
time and the most urgent first, and goes on once a search it waits for ends. A start that needs a manifest that thread
still loads waits for that load instead of a second one, and a read that fails is logged and left to the start. The
pass alone fetches the head's base into the mirror. A kept manifest holds each repeated number, file path and escape reason once and
leaves out the lines each test ran, which no expansion reads; `python -m scripts.ci_lab.manifest_measure` prints the
memory repeated expansions of one packed manifest take. An expired artifact, an archive GitHub answers is gone (410),
an artifact of a fork or
of another branch and a manifest recorded for another commit are passed over. With none nearer, or when GitHub refuses
or does not answer, the nearest stored manifest is used. With none stored, a refused
or unanswered request or an archive without a readable `packed.json` raises `manifests.FetchRefused`.
A request GitHub never answered or answered with a server error, including token mint requests,
raises its subclass `manifests.FetchUnanswered`, and the scheduler puts the head back in its
lane with the quiet window restarted, so the first pass after that window fetches again. A request refused for a rate
limit raises `manifests.FetchLimited`, a kind of it, and no further request is sent before the limit is over. The head
then waits until the time GitHub names, at least 30 seconds (`waiting_heads.LIMIT_WAIT_MS`), printed once as
`holding <head>: <error>, asked again at <time> UTC`. Until then no pass starts it or asks ahead for it, and such an
answer adds nothing to the count below. The
head's waiting entry counts these fetches in a row, and the `UNANSWERED_FETCHES`th (10) drops the
head as `cannot expand <head>: 10 fetches in a row got no answer or a server error, the
last: <error>` and posts its failed `lab-shadow/required` check run naming them, so a head GitHub
keeps failing ends with a lab status. Any other refusal drops the head with its reason. The service
runs each search off the scheduler pass through
`manifests.Background`, at most `WORKERS` (4) at once. A base joins the search of the nearest base before it that started
less than `JOIN_S` (300) seconds ago, and starts its own when there is none, so pushes to `dev` that come faster than
a search are still graded and a search that never ends holds them no longer than that. While a search runs the call raises
`manifests.FetchPending`, and the scheduler puts the head back in its lane with its quiet window
unchanged, so the next pass reads the finished fetch and a manifest request GitHub never answers
holds no pass from reaping leases or advancing grades. Until the fetch finishes each pass repeats the head's expansion
up to the manifest, its git reads included; the mirror's `git fetch` of a missing sha still runs on the pass. So a
head waits for one search, however far back its manifest lies. A failed search answers once; one that found a manifest
answers every call for `FRESH_S` (300 seconds) after the search started, but lets the downloaded file go as soon as
the lab store holds it, and one that found none answers for `ABSENT_S` (3600 seconds). The gate run's artifact is kept
7 days, so a commit older than that is answered only from the store. A head that needs test units and finds none fails
with
`no dependency manifest at or before <base>` and is dropped with that reason, so a merge group
never folds green on an empty unit job.

A test batch's manifest, the dependency records of its tests, lives in the object store at
`lab/test/<digest>/manifest.json` beside its verdict, written once when a grade start holds the batch
for a job. `manifest_cache.keep_manifests` writes them `STORERS` (6) at a time, only for the units the grade holds, and
returns once all are stored. The grade is stored after that, so no job is leased without its manifest, and a refused
write ends the start with no grade. Neither the grade state nor the job hash carries it, so neither grows with a
batch's records, and the lease path reads it from there into the lease reply. Scheduler startup
reads and rewrites no stored grade or job.

A batch verdict lists the files the batch opened outside its tests' manifest records. The expander
puts the `commit` of the manifest it keyed a head's test units on in the plan's `manifest`, and the
grade's state keeps it; a pull request or hotfix grade keys no test units and keeps none. When the
scheduler stores the verdict of a graded job whose uploaded report carries a non empty `outside`
list, whatever its graded outcome, `note_outside` writes it as a note of that manifest commit at
`lab/manifests/<owner>--<name>/outside/<commit>/<digest>.json`, holding the unit's tests and the
sorted list, where `<digest>` is `digests.digest` of that note. A grade with no manifest commit writes
no note. The object store is write once, so the packed `<commit>.json` manifests are never rewritten,
and the same tests and list write one note per commit. A `StoredManifests` read that finds a stored
manifest lists the notes of that manifest's commit, fetches those it has not read before (`manifest_cache.Notes`), and
merges them into a copy of the kept manifest, in the
`outside` list of each test record the note names, sorted and without duplicates; the next expansion
keys those tests on the measured tree and the batch on the noted files' blob ids. A test module path
a note names that the manifest lists
no record for goes into the manifest's `unlisted` mapping instead, with the same merge, and an unknown
test node id is skipped. A note written
while grades keyed on an older commit's manifest never reaches a newer commit's records or keys. A
manifest the read fetches has no note yet. Every read first removes, through `Objects.remove`, each
note of the repository whose commit has no stored `<commit>.json`, which includes the notes at
`outside/<digest>.json` written before notes carried a commit. `scripts.dep_manifest.invalidated`,
pull request test selection in `scripts.ci_select.recorded_tests` and mutation test selection in
`scripts.ci_mutation.plan.covering_tests` and `line_covering_tests` count a change to a file in a
record's `outside` list as a change to that test, as they do for a file in its `files` list. The
list is per batch, so every test of the batch takes it.

For a merge group head the expander builds `interaction.Group` from the mirror: the group's
changes against the base, one entry per first parent commit between base and head with that
commit's own changes, and the `pyproject.toml` flag from `ci_select.pyproject_reaches_tests`. The
cached test units are the tests of every batch the verdict store answers, a negative verdict
included, and the entry limit is `interaction.entry_limit` of the grader's `delivery.yaml` lab
block. The clauses are in the
[Lab merge group interaction rule](delivery-tiers.md#lab-merge-group-interaction-rule). Beside the
batches the rule picks, or every batch on `FULL`, the expander adds one unit per test module in the
entries' changes that the head holds and the manifest lists no test of, built by
`expand_tests.unlisted_units`: its member is the module's path and its key is the module's broad
fingerprint over the head tree and the files its `unlisted` notes name, as
[Test files the manifest does not know](delivery-tiers.md#test-files-the-manifest-does-not-know)
describes.

Since a push grade folds only the static gates,
[Post merge testing with automatic revert](../research/post-merge-testing.md) measures the red
`dev` rate from the Tests workflow's runs on GitHub, not from lab push grades.

#### Configure the entry limit

`lab.queue.full_suite_entries` in `delivery.yaml` is the most entries a merge group may hold before
the `entries` clause sends it to the whole suite. The `queue` block and the key are optional:
`interaction.entry_limit` returns `FULL_SUITE_ENTRIES` (5), the merge queue's largest group, when
either is left out. Dev's `delivery.yaml` sets neither, so dev merge groups run at a limit of 5.

```yaml
lab:
  authoritative: []
  mutation:
    run_on: every_push
    mutants_per_changed_line: all
    arid: []
  check_prefix: lab
  queue:
    authoritative: []
    full_suite_entries: 3
```

With `full_suite_entries: 3`, a group of four or five entries runs every batch, and a group of one
to three runs only the batches its entries invalidate unless another clause holds. The expander
reads the key from the grader revision on every expansion, and a merge group's grader is its base,
so a change applies to the first merge group whose base holds it, with no scheduler restart.

`queue` accepts only `authoritative` and `full_suite_entries`, and `full_suite_entries` is an
integer of at least 1. Expansion validates the whole document against `delivery.DELIVERY_SCHEMA`
with `jsonschema` directly, so its error carries no `delivery.yaml` path prefix, while
`delivery.lab(root)` reports the same refusal with one:

| `queue` value | First line of the expansion error | `delivery.lab(root)` error |
|---|---|---|
| `{full_suite_entries: 0}` | `0 is less than the minimum of 1` | `delivery.yaml lab.queue.full_suite_entries: 0 is less than the minimum of 1` |
| `{full_suite_entries: 2.5}` | `2.5 is not of type 'integer'` | `delivery.yaml lab.queue.full_suite_entries: 2.5 is not of type 'integer'` |
| `{max: 2}` | `Additional properties are not allowed ('max' was unexpected)` | `delivery.yaml lab.queue: Additional properties are not allowed ('max' was unexpected)` |
| `[]` | `[] is not of type 'object'` | `delivery.yaml lab.queue: [] is not of type 'object'` |

A refused document drops the head as [a head that cannot expand](#a-head-that-cannot-expand): the
action is `cannot expand <head>: ` followed by the whole `jsonschema` message, whose next lines name
the schema rule and `On instance['lab']['queue']['full_suite_entries']`. Validate the file in a
checkout before it reaches dev:

```bash
python -c 'from pathlib import Path; from scripts.ci_lab import delivery; delivery.lab(Path("."))'
```

#### Check which clause a merge group took

The scheduler records the chosen batches, not the clause. The script below rebuilds the group from
a checkout that holds both commits, the way `MirrorExpander` does, and prints the clause
`interaction.full_reason` returns for the `harness`, `entries` and `overlap` clauses, or `None`.
It passes an empty manifest, so the `cache` clause never holds here:

```bash
cat > clause.sh <<'OUTER'
python - "$1" "$2" <<'EOF'
import subprocess
import sys
from pathlib import Path

import yaml

from scripts import ci_select, dep_manifest
from scripts.ci_lab import interaction

base, head = sys.argv[1:3]
root = Path(".")
commits = subprocess.check_output(["git", "rev-list", "--first-parent", f"{base}..{head}"], text=True).split()
entries = tuple(tuple(dep_manifest.changes(root, f"{commit}^", commit)) for commit in commits)
changes = tuple(dep_manifest.changes(root, base, head))
group = interaction.Group(changes, entries, ci_select.pyproject_reaches_tests(root, base, head))
lab = yaml.safe_load(subprocess.check_output(["git", "show", f"{base}:delivery.yaml"], text=True))["lab"]
limit = interaction.entry_limit(lab)
print(f"entries {len(entries)} of limit {limit}")
print("clause", interaction.full_reason(group, {"tests": {}}, (), limit))
EOF
OUTER
bash clause.sh <base> <head>
```

Run against dev's own first parent chain, three squash merges stay under the default limit and
seven do not:

```text
$ bash clause.sh "$(git rev-parse dev~3)" "$(git rev-parse dev)"
entries 3 of limit 5
clause None
$ bash clause.sh "$(git rev-parse dev~7)" "$(git rev-parse dev)"
entries 7 of limit 5
clause entries
```

A group that merged has its head on dev, so its base and head are both on dev's first parent
chain. An ejected group's commits leave with its `gh-readonly-queue` branch, so check it while it
runs.

| Guard | What it holds |
|---|---|
| `test_a_pull_request_or_hotfix_head_expands_no_test_units` | A pull request or hotfix head gets no test units |
| `test_a_merge_group_head_runs_only_the_batches_its_entries_invalidate` | A merge group runs only the batches holding an invalidated test |
| `test_a_merge_group_head_whose_entries_invalidate_no_test_runs_no_batch` | A group whose entries invalidate no test holds an empty `unit` job |
| `test_a_merge_group_head_runs_every_batch_when_an_interaction_clause_holds` | Every batch runs when a clause holds |
| `test_a_promotion_or_backfill_head_runs_every_batch_without_reading_the_cache` | Promotion and backfill heads run every batch and read no verdict |
| `test_a_head_without_stored_durations_keeps_each_test_file_whole` | No `.test_durations` keeps each test file one batch |
| `test_only_a_promotion_or_backfill_head_joins_small_test_files_into_one_unit` | Only promotion and backfill heads join small files |
| `test_a_head_that_needs_test_units_without_a_manifest_cannot_expand` | A head that needs test units and has no manifest cannot expand |
| `test_a_merge_group_head_refuses_an_entry_limit_the_delivery_schema_refuses` | `full_suite_entries: 0` raises `0 is less than the minimum of 1` |
| `test_a_head_whose_grader_delivery_breaks_its_schema_is_dropped_with_its_reason` | A schema refusal drops the head with its reason and no grade |

The tests are in `tests/ci_lab/test_scheduler.py` and `tests/ci_lab/test_expand_tests.py` and map to the
`lab-scheduler-test-units` entry of `feature-map.json`.

#### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| A merge group, promotion or backfill head gets no grade and the log reads `cannot expand <head>: no dependency manifest at or before <base>` | No commit on the base's first parent chain has a manifest stored, and none has a live `dep-manifest-packed` artifact among the hundred newest | `gh run list --workflow test.yml --branch dev --event workflow_dispatch --limit 10` lists those runs; an artifact older than 7 days has expired |
| `cannot expand <head>: 0 is less than the minimum of 1`, or another `jsonschema` message | The grader revision's `delivery.yaml` breaks its schema | [Configure the entry limit](#configure-the-entry-limit); run `delivery.lab` in a checkout of `<base>` |
| A merge group runs every batch | A clause of `interaction.full_reason` holds, or the entries' changes invalidate every test | Run the [clause check](#check-which-clause-a-merge-group-took). When it prints `None`, either the `cache` clause held, which the script does not evaluate, or an entry changes a global input `dep_manifest.global_input` names, such as `pyproject.toml`, `.github/test-requirements.lock`, `.test_durations` or a `.py` file outside `hooks/`, `scripts/` and `tests/`, or a `tests/` module whose name does not start with `test_`; `git diff --name-only <base> <head>` names the files. The `cache` clause holds when more than half the manifest's tests sit in batches whose key has no stored verdict, as on a new or emptied store |
| A merge group's `unit` job holds no test units and passes | No entry changes a file a manifest test reads, as in a group of documentation changes, and no entry adds a test module the manifest does not list | `git diff --name-only <base> <head>`; the result is expected |
| A merge group runs tests no entry touches | A batch runs whole when it holds one invalidated test, and an entry that changes a global input of the manifest, such as `.github/test-requirements.lock`, invalidates every test | The batch's members in the unit, and each entry's changes |
| The log repeats `holding <head>: <error>` | A manifest fetch is still running or GitHub did not answer it, or the head's mutation units are still prepared | The manifest paragraph above describes the first two holds, [Mutation units](#mutation-units) the third |

### Mutation units

A hotfix, ordinary or plant pull request, promotion or backfill head gets two more jobs, built by
`scripts.ci_lab.expand_mutation` in a temporary worktree of the commit the lab grades: the resolved
test merge when the grade has one, diffed against that merge's first parent, else the head against
its base, the commit and base the worker's mutation executor runs them on. `MirrorExpander._mutation` cuts it with `tempfile.mkdtemp` under
`CI_LAB_MIRROR_STORE` and `git worktree add` from the repository's store, and removes it with
`shutil.rmtree` and `git worktree prune` when expansion ends, also when it raises; the rest of
expansion still reads the mirror with `git ls-tree` and `git show`.

For a hotfix or ordinary pull request head the names of the changed files are read first
(`mutation_build.may_mutate`). When they hold no Python file but test modules and conftest files under `tests/`, the head has
no mutation units: it is graded in the same pass, queues no preparation and searches no manifest.

The service prepares the units of any other such head beside its pass, since they
take about a minute and release gates would wait behind them. `mutation_build.Builds` runs one head at
a time on its own thread, the most urgent class first, and does the work in child processes of
`python -m scripts.ci_lab.mutation_build`, one after the other. `changed` tells whether the head changes
a function mutants come from; when it changes none, the preparation ends there, before any manifest is
searched. A question git or the child cannot answer counts as a change to mutate. `mutants` takes the packed manifest
file unparsed and names the mutant units, about 1.1 GiB at its peak, `stats` computes the stats keys,
about 1.2 GiB at its peak, and each gives its memory back when it ends, so the scheduler parses no manifest for such a head. Until the units are there the head keeps waiting and each pass prints
`holding <head>: the mutation units of <head> are still prepared, <seconds> s of this pass`, the seconds
the pass spent on that head. The preparation is asked for before the static gates of the head are planned, so
a held head costs the pass none of that work. The head is then graded on the merge its build began with. A queued build no pass asked for in five minutes (`KEPT_S`), as after a
newer head took the lane, never begins, and a build that ends the process counts as an unfinished
start (`CUT_SHORT_STARTS`). A preparation of ten seconds or more ends with a line like that of a slow pass, also when it
fails: `preparation of <head> took 116.0 s: stats child 60.2 s in 1, every module 41.0 s in 9, ...`. A child counts its
own parts and prints them beside its answer, so the line holds them inside the seconds of that child. Plant, promotion and backfill heads still build theirs inside the pass.

That preparation finds its manifest with the same search, described under [Test units](#test-units), through
`manifests.Search`, which waits for it on the preparation's own thread. The preparation waits at most `SEARCH_WAIT_S` (180 seconds) for the search, so a manifest that arrives inside
that limit gives the head its units while the pass waits for nothing. Past the limit the nearest stored
manifest is used, and the head goes without units only when none is stored.

`manifest_cache.RecordPlaces` keeps the commit whose manifest a search found, by the base it searched from, for `FRESH_S`
(300 seconds). A later preparation of that base, or of a later base on the same first parent chain, reads the manifest
at that commit and searches neither the store nor GitHub; its notes are read each time. Only the commit is kept, never the file. A
nearer manifest this process stores drops the places of its repository, so the next preparation finds it, and one only
GitHub holds is found once the 300 seconds ended. The place a refused or unanswered search falls back to is not kept.
The line of a slow preparation counts reading the file and its notes as `manifest read`, inside `manifest search`.

A head graded without mutation units because they could not be built gets one line in the scheduler log,
`no mutation units for <head> against <base>: <error>: <cause>`:

| Error | Cause |
|---|---|
| `ValueError: no dependency manifest at or before <base>` | None is stored and GitHub keeps none on the chain |
| `FetchPending` | The search still ran at its limit |
| `FetchRefused`, `FetchUnanswered` | GitHub refused, or did not answer, and none is stored |
| Any other | Building the units failed with that error |

A head that changes no measured function has no units and no such line.

The jobs and their units:

| Job | Units |
|---|---|
| `mutation` | One `mutant` unit per function the head changes against its base, naming every mutant of that function, or several when those mutants price over the sandbox timeout |
| `mutation-stats` | One `stats` unit per test file the head's mutant units trace, with the worker's stats options |

The changed lines are `scripts.ci_mutation.scope.changes_since` of the base and head, the lines the
pull request mutation gate grades. `expand_mutation.covering` maps each function to the fingerprint
of every dependency manifest test that ran it or a function nested in it, and those fingerprints
enter the mutant key, so a changed covering test rekeys the unit.

Every mutant unit of a head traces the same test files, and the scheduler names them on the unit as
its manifest, a JSON list:

- the test files present at the head that hold a dependency manifest test running a changed
  function;
- each test module of the head that holds no manifest test (`expand_tests.unlisted_modules`);
- each test module the head changes against its base and still holds
  (`expand_mutation.changed_tests`).

The manifest is stored once under the unit's key, like a test unit's, and the lease carries it. It
is outside the key. One stats unit is planned per traced file, and none for a head that changes no
function. A test in a listed test module the head leaves as it was, which reaches a changed function
only at the head and ran no changed function when the manifest was recorded, is not traced. The
hash of each test module the head changes enters every mutant key of that head, with the hashes
described below, so a head that edits a test module rekeys its mutant units, also when none of that
module's manifest tests ran the function.

The stats units warm the stats cache the worker's mutant runner reads before it runs the mutants.
The manifest only names the tests of the base, while the mutant runner also runs every test module
the manifest lists no test of, so
`expand_tests.unlisted_test_hashes` hashes each test module of the head that holds no manifest test,
with every conftest pytest loads for it and every test tree module either imports, and those hashes
enter every mutant key too: a head that adds or edits such a module rekeys its units. The manifest
records no file such a module reads, so while the head holds one, the hashes also cover every file
under the measured trees and the test trees, the files its test unit is keyed on: an edit to a
fixture it reads rekeys the mutant units as well.

| Head | Mutation jobs |
|---|---|
| Pull request, hotfix | Both, unless the head changes no Python line under `hooks/` or `scripts/`, no dependency manifest is found for it, or building them raises an error that would leave any other head unexpanded; the scheduler log names the cause and the head's other gates expand either way. They post as `lab-shadow/mutation` and `lab-shadow/mutation-stats` until `lab.authoritative` lists `mutation`; the pull request's mutation jobs keep running on Actions, as [Pull request mutation gate](mutation-gate.md) describes. They lease and load as backfill, behind every check of a merge group or dev push |
| Plant pull request | Both, beside its test units, unless the head changes no Python line under `hooks/` or `scripts/` or building them raises an error that would leave any other head unexpanded. They diff against the dev merge base the plant is graded on and reuse the manifest and files its test units read, so a plant waits for its manifest as its test units already do and has no mutation skip of its own for it. They post as `lab-shadow/mutation` and `lab-shadow/mutation-stats` until `lab.authoritative` lists `mutation`. The [mutation gate's both ways plants](mutation-gate.md#required-gate-proof), pushed under `diffcheck/lab-plant-`, grade on the lab this way |
| Merge group | None. The merge group `Gate — Required` rules require no mutation job and the test workflow runs none on `merge_group` |
| Promotion, backfill | Both, unless the head changes no Python line under `hooks/` or `scripts/` |

A mutant unit passes only when every mutant is killed, so a surviving mutant fails the `mutation`
gate. A changed function no recorded test ran still gets its unit;
the runner finds no test reaching it, grades its mutants `no tests` and fails the unit.

A pull request, hotfix or plant grade requires its mutation gates, so a failed one folds the grade
red. A promotion or backfill grade carries no mutation flag, as the `Gate — Required` step of a gate
run on `dev` carries none, and its `required` check reads no mutation gate: surviving mutants are
worked off [beside a release](mutation-gate.md#beside-the-release) and hold none. Failed statistics
and mutant units leave that check green, units still running do not hold it open, and each mutation
gate keeps its own check run with its own conclusion. The `required` check names those gates in the
line `Beside this check, each with a check and a colour of its own`.
`scripts.ci_lab.github_gate.beside` returns them for a stored grade, a mutation gate that runs no
unit and shows a skipped check included. The line of the `required` check that names them
(`github_gate.beside_line`) names only those that have a check of their own: a gate with units or an
idle one. The plan of a promotion or backfill head lists no idle gate (`scheduler.frame`); on a pull
request or hotfix grade an idle gate posts its skipped check once, and a superseded grade leaves it
skipped while its other checks read cancelled. Such a grade that holds mutation units alone shows its
`required` check green at once, and one that holds no unit shows it green and no other check. A unit
a mutation gate shares with another gate still decides the check:
`scripts.ci_lab.github_gate.deciding` keeps every unit of a gate the verdict reads. A check run
posted completed never moves again, so a grade that closed before a lab image changed this rule
keeps the conclusion it posted.

#### Measured lines

`scripts.ci_mutation.scope.changes_since(root, base, head)` diffs the head against its merge base
with the base (`git diff <base>...<head>`) under `hooks/` and `scripts/`, and keeps:

- `.py` files the head still holds;
- files whose syntax tree still differs once docstrings, and the annotations of undecorated
  functions, are stripped, so a change to only those mutates nothing;
- lines the whole diff does not colour as moved unchanged (`--color-moved=blocks`, indentation
  changes allowed), so code moved between files mutates nothing.

A kept line selects the function or method mutmut trampolines whose span holds it, a nested
function selecting the function that holds it. A line of module level code selects no function.
A head with no kept line gets neither mutation job, and its grade folds on its other gates.

#### What a head needs

| Input | Where | Without it |
|---|---|---|
| A quoted `mutmut==<version>` requirement | The head's `pyproject.toml`, such as the `dev` extra of `[project.optional-dependencies]` | Expansion raises `<checkout>/pyproject.toml pins no mutmut version` |
| A dependency manifest stored at or before the base | The lab store, fetched as [Test units](#test-units) describes | Expansion raises `no dependency manifest at or before <base>` before any mutation unit is built |
| `CI_LAB_MIRROR_STORE` | The scheduler's [environment](#environment) | The scheduler does not start |
| `CI_LAB_MUTATION_CACHE`, `CI_LAB_KILLERS`, `CI_LAB_MUTATION_BUDGET`, `CI_LAB_MUTATION_CAP` | The worker's [environment](#environment) | The worker does not start |

The lab reads no mutmut setting, `source_paths` included: the changed files come from
`scope.changes_since`, which looks under `hooks/` and `scripts/`. The scheduler names the mutants
and the worker trampolines them in their own processes without loading mutmut's config, so neither
depends on its working directory. The worker writes the bootstrap of the GitHub gate into each such file, so a
program a test starts loads it too. Each statistics lane and each graded mutant runs in a child that leads a session
of its own, as a GitHub test worker does, and ends with the runner. The runner starts on a view of the venv that finds
the project in the unit's own tree, as a test unit does, so a program a test starts from a folder with part of the
project finds the rest. A head's `do_not_mutate_patterns` are not applied; its
`# pragma: no mutate` lines are.

This repository's `pyproject.toml` holds both:

```toml
[project.optional-dependencies]
dev = [
    # the other development requirements
    "mutmut==3.6.0",
]

[tool.mutmut]
source_paths = ["hooks/", "scripts/"]
```

A `ValueError`, `KeyError`, `SyntaxError`, failed git command, YAML error or schema validation
error raised in expansion makes the scheduler print
`cannot expand <head>: <error>` and drop the head; nothing of it is graded, and the head gets a
failed `lab-shadow/required` check run naming the error (see
[A head that cannot expand](#a-head-that-cannot-expand)).

#### Unit keys

A mutant unit's key is the sha256 of the JSON, object keys sorted, of a list holding:

1. the function's mutmut name, such as `scripts.alpha.x_second`, or `scripts.sample.xǁBoxǁgrow`
   for the method `grow` of the class `Box`;
2. the function's source text, without the blank lines and comments above it;
3. `expand_mutation.module_digest`: the syntax tree of the module's code outside its functions and
   methods, so whitespace and comments do not count;
4. the digest of the pair of `expand_mutation.runner_digest`, the mutmut pin and the sha256 of every
   tracked file under `scripts/ci_mutation/`, and `stats_cache.runtime_digest` of the head's
   `.github/test-requirements.lock`, `.github/test-excludes.txt` and
   `.github/test-constraints.txt`: the sha256 of each, or null without the file;
5. the function's entry of `expand_mutation.covering`: test id to fingerprint;
6. the unlisted test hashes described above.

Its members are `<name>__mutmut_1` to `<name>__mutmut_<n>`, one per mutation mutmut creates in the
function. A function whose mutants price over the 1800 second sandbox timeout gets several units
instead, each holding a part of its mutants under the sha256 of the list of the function's key and
the part's members, as [Mutant units over the sandbox timeout](#mutant-units-over-the-sandbox-timeout)
describes; a function priced within the timeout keeps one unit under the function's key.
A stats unit's key is `StoredStats.identity` of its test file at the head, over the
fields the `stats` rows of [Inputs per kind](#inputs-per-kind) list, with the worker's options
`-q -p no:cacheprovider`. The expander builds both digests itself, without the `digests` builders,
and puts the `<kind>-v<schema>-` prefix of the [digest specification](#digest-specification) before
each, with the kind's version in `digests.SCHEMAS`.

#### How a worker runs them

Both kinds run through `scripts.ci_lab.executors.mutation`, with the grader tree's runner grading a private copy of the head, as
[Worker executors](#worker-executors) describes. The executor first makes the lease's base present
in the pod's store and puts behind trampolines only the functions the head changes against that
base: for each file `scope.changes_since` names, `run_mutation.trampoline` rewrites the functions
whose lines meet the changed lines, from `expand_mutation.changed_functions`, the selection the
scheduler names the mutant units from. No other file of the copy is rewritten, so the step's memory
and time follow the size of the change.

| Kind | Runner requests | Passes when |
|---|---|---|
| `stats` | One stats request over the unit's test file, with the copy as root and `CI_LAB_MUTATION_CACHE` | The runner exits 0 |
| `mutant` | A stats request over the test files the unit's manifest names with the same cache, then a mutant request with the unit's mutant names, the tests those stats records show reaching its function with their seconds, `CI_LAB_KILLERS`, `CI_LAB_MUTATION_BUDGET` and `CI_LAB_MUTATION_CAP` | The runner exits 0 and every row reads `killed` |

A mutant unit whose stored manifest is gone when it is leased completes as `missing_manifest` before
any tree is made, as a test unit does: its gate fails, the check summary names the unit, no verdict
is stored and a requeue or a new push grades it again. A mutant unit with a member the copy holds
behind no trampoline raises `mutant unit <key> names mutants its tree holds behind no trampoline`
before the runner starts: the scheduler and the worker disagree on the change, which must not grade
as a surviving mutant.

The stats request of a mutant unit reuses every record in `CI_LAB_MUTATION_CACHE` whose inputs
still match, such as those the grade's stats units stored, then takes the ones it lacks from the lab's
object store, as [Shared stats records](#shared-stats-records) describes, and measures only the rest.
A stats collection over test files that collect no test, such as a traced test module that holds no
test, ends as a record with status 0 and no test: `run_mutation.collected_status` reads pytest's no
tests collected exit code as 0 and keeps every other code, which still fails the collection.
Each mutant row has a status:

| Status | Meaning |
|---|---|
| `killed` | A test failed against the mutant |
| `survived` | Every test the unit runs passed against the mutant |
| `suspicious` | The mutant's child process exited with a code other than 0 or 1 |
| `no tests` | No stats record shows a test reaching the function; every mutant of the unit reads it, at 0 seconds |

A mutant unit's uploaded report holds `collection_seconds`, the `rows` as `name`, `status` and
`seconds`, the unit's `seconds` and its cache lookups; a stats unit's report holds its `stats`
records in place of the rows. A runner that exits non zero, such as on a
collection error in the chosen tests, uploads no rows and fails the unit.

The report of a failed stats or mutant unit also holds `reason`. Its first line says how the unit's last
run ended: `exit code N`, `stopped at its limit of 1800 seconds`, or `not killed:` with each
mutant that lived and its status. The last lines of that run's output follow, at most 4096 characters, with
the values of the run's environment replaced by `***`; a value of one character, such as `1`, is replaced
only after its name. A passed unit's report has no `reason`.

#### Mutant units over the sandbox timeout

Each sandbox run of a mutant unit, its stats run and then its graded run, is bounded by
`executors.UNIT_TIMEOUT_S`, the worker's 1800 second `worker.UNIT_TIMEOUT_SECONDS`. A run past it
has its process group killed and writes no result, so the unit fails: its report holds no rows
and its `reason` names the limit, while its log stops where the kill landed. To keep a changed function
with many mutants under that limit, `MirrorExpander._mutation` passes the timeout to
`expand_mutation.mutant_units`, which prices each changed function's mutants before it builds
their units:

| Step | Rule |
|---|---|
| Price | `n` mutants times `scripts.ci_mutation.plan.MUTANT_SECONDS`, 5.6 seconds a mutant |
| Keep | A price at or under 1800 seconds, up to 321 mutants, keeps one unit of every mutant under the function's key |
| Split | Over it, `expand_mutation.split_members` cuts the mutants, in mutant order, into the fewest parts whose largest prices within 1800 seconds; part sizes differ by at most one, and every mutant lands in exactly one part |
| Key | Each part's key is the sha256 of the JSON of a list holding the function's key and the part's members, so each part gets its own slot, verdict, lease and worker run |

The parts the scheduler cuts at 1800 seconds:

| Mutants of the function | Units | Mutants per unit |
|---|---|---|
| 1 to 321 | 1 | all of them |
| 322 | 2 | 161 and 161 |
| 400 | 2 | 200 and 200 |
| 642 | 2 | 321 and 321 |
| 643 | 3 | 214, 214 and 215 |
| 1000 | 4 | 250 each |

The parts of one function share its `mutation-stats` units: the scheduler builds one stats unit
per test file that runs a function the mutant units name, whatever the number of parts. Each
part's worker run repeats the stats request over every test file, and that request reuses the
`CI_LAB_MUTATION_CACHE` records whose inputs still match. Each part's graded request names the
same covering tests, so every part grades its mutants against the same tests a single unit would.

The price is a fixed 5.6 seconds a mutant. It reads neither the seconds the stats records give the
covering tests nor the lanes `CI_LAB_MUTATION_BUDGET` and `CI_LAB_MUTATION_CAP` open in the graded
run, so a unit of 321 or fewer mutants whose covering tests are slow can still reach the limit.

No environment variable, `delivery.yaml` key or command line flag changes the split. Both inputs
are constants changed by a pull request: `worker.UNIT_TIMEOUT_SECONDS` also sets the worker's 2100
second termination grace, which the chart's `worker.terminationGracePeriodSeconds` matches, and
`plan.MUTANT_SECONDS` also prices the pull request mutation planner's `plan.estimate` and the lab's
`pricing.estimate` of a mutant unit with no measured duration. A caller of `expand_mutation.mutant_units` that passes no
`timeout` gets the default of infinity and never splits.

Print the parts a function of 400 mutants gets, from a checkout with the development environment:

```bash
python -c 'from scripts.ci_lab.executors import UNIT_TIMEOUT_S; from scripts.ci_lab.expand_mutation import split_members; members = tuple(f"scripts.alpha.x_second__mutmut_{i}" for i in range(1, 401)); print([(part[0], part[-1], len(part)) for part in split_members(members, UNIT_TIMEOUT_S)])'
```

```text
[('scripts.alpha.x_second__mutmut_1', 'scripts.alpha.x_second__mutmut_200', 200), ('scripts.alpha.x_second__mutmut_201', 'scripts.alpha.x_second__mutmut_400', 200)]
```

Count the units a changed line of a real file gets, here line 19 of `scripts/ci_lab/pricing.py`, in
`estimate`. The keys this prints differ from the lab's, since it passes no covering tests and no
unlisted test hashes, but the members and the split are the same:

```bash
python -c 'from pathlib import Path; from scripts.ci_lab import expand_mutation; from scripts.ci_lab.executors import UNIT_TIMEOUT_S; units = expand_mutation.mutant_units(Path("."), {"scripts/ci_lab/pricing.py": [19]}, {}, {}, timeout=UNIT_TIMEOUT_S); print([(unit.members[0], len(unit.members)) for unit in units])'
```

```text
[('scripts.ci_lab.pricing.x_estimate__mutmut_1', 20)]
```

One tuple per unit: 20 mutants price at 112 seconds and stay one unit.

#### Example

A promotion head changes line 6 of `scripts/alpha.py`:

```python
def first():
    return 1


def second():
    return 2
```

The base's manifest records `tests/test_beta.py::test_second` running `scripts/alpha.py::second`
and the tests of `tests/test_alpha.py` running `first`. Beside its `unit` job the grade gets:

| Job | Kind | Members |
|---|---|---|
| `mutation-stats` | `stats` | `tests/test_beta.py` |
| `mutation` | `mutant` | `scripts.alpha.x_second__mutmut_1` to `scripts.alpha.x_second__mutmut_<n>` |

`first` gets no unit because none of its lines changed, and `tests/test_alpha.py` no stats unit
because none of its tests runs `second`. Had the head also deleted `tests/test_beta.py`, the grade
would get no `mutation-stats` job and the same mutant members under a new key, since the deleted
file changes the covering test's fingerprint; the unit's stats request then finds any test of the
head that reaches `second`.

Had mutmut created 400 mutants in `second`, they would price at 2240 seconds, over the 1800 second
limit, and the grade would get the same `mutation-stats` unit and two units in place of the one
mutant unit:

| Job | Kind | Members | Key |
|---|---|---|---|
| `mutation` | `mutant` | `scripts.alpha.x_second__mutmut_1` to `scripts.alpha.x_second__mutmut_200` | sha256 of the function's key and these 200 members |
| `mutation` | `mutant` | `scripts.alpha.x_second__mutmut_201` to `scripts.alpha.x_second__mutmut_400` | sha256 of the function's key and these 200 members |

#### Read a grade's mutation gates

```bash
curl -s "http://lab:8800/grades/$SHA" | jq '.grades[]
  | select(.class == "promotion" or .class == "backfill")
  | {run, conclusion, mutation: .checks.mutation, stats: .checks["mutation-stats"]}'
```

A check run is posted only for a gate with units, so a promotion or backfill grade without
`mutation` and `mutation-stats` checks expanded no mutation unit. A `mutation` check that completes
`failure` turns `required` red; the report its worker uploaded names each mutant and its status.
A split function adds one unit per part to the grade's `units.total`. The `mutation` check
completes when every part is final and fails when any part fails.

#### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| A promotion grade has no `mutation` check | The head changes no kept line: only tests, docs, files outside `hooks/` and `scripts/`, docstrings, annotations or moved code | `git diff <base>...<head> -- hooks/ scripts/` |
| A pull request, plant or hotfix grade has no `mutation` check | The head changes no kept line, no dependency manifest was found for it, or building its mutation units failed; the lab then expands its other gates without them and logs `no mutation units for <head>` with the cause. A plant waits for its manifest instead, since its test units need it | `git diff <base>...<head> -- hooks/ scripts/`, and the manifest paragraph of [Test units](#test-units) |
| A merge group grade has no `mutation` check | Merge group grades hold no mutation gate, and the test workflow runs no mutation on `merge_group` | Nothing to fix |
| `cannot expand <head>: <checkout>/pyproject.toml pins no mutmut version` | The head's `pyproject.toml` holds no quoted `mutmut==<version>` | Pin mutmut in the head's `pyproject.toml` |
| `cannot expand <head>: no dependency manifest at or before <base>` | No manifest is stored or fetchable on the base's first parent chain | Read [Test units](#test-units) for how the lab fetches manifests |
| `cannot expand <head>:` naming a failed `git worktree add` | The repository's store lacks the head commit, or `CI_LAB_MIRROR_STORE` is not writable | `git -C <store> cat-file -t <head>` and the folder's permissions |
| `cannot expand <head>: <message> (<unknown>, line <n>)` | A changed Python file under `hooks/` or `scripts/` on a promotion or backfill head does not parse | `python -m py_compile <file>` on a checkout of the head names the line |
| Every row of a failed mutant unit reads `no tests` | No test of the head reaches the changed function | Add a test that calls the function |
| Rows read `survived` | A test runs the function but none fails against the mutant | Assert on the behaviour the mutant changes |
| Rows read `suspicious` | A mutant's child crashed or was killed | Read the unit's log |
| One changed function shows as several `mutant` units of the `mutation` job | Its mutants price over the 1800 second limit: more than 321 of them | Nothing to fix; each part's report names its own mutants, and [Mutant units over the sandbox timeout](#mutant-units-over-the-sandbox-timeout) prints the parts |
| A failed mutant unit's report holds no rows and its log stops mid run | A sandbox run passed the 1800 second limit and was killed, or the runner exited non zero | The report's `seconds` spans both runs: under 1800, no run hit the limit and the runner failed. At 1800 or more, a run may have hit it, and the unit's log is the output of its last run, the one that stopped. The price reads no test time, so slow covering tests let a unit of 321 or fewer mutants reach the limit: speed up those tests, or split the function in the code so it creates fewer mutants |
| A unit's log ends with `the lab ended this run: its processes held <n> MiB together` | The run passed `requirements.RUN_LIMIT`, most often a mutant whose loop never ends and keeps what it makes | Give the loop a bound the mutant cannot remove, or cut the loop out of the changed function |
| A folder with a random name stays under `CI_LAB_MIRROR_STORE` | The scheduler stopped during an expansion, before its cleanup ran | Remove the folder; the `git worktree prune` that ends the next promotion or backfill expansion of that repository drops its registration |

### Grades of a commit

`GET /grades/<sha>` on ports 8800 and 9108 answers every grade of one commit, open or closed, ordered by
run: the live grades of that head and the closed grades its evidence markers
(`lab/heads/<sha>/<run>`) name. The sha is 40 or 64 lowercase hex characters; anything else
answers `400` with `{"error": "a grade lookup names one full commit sha"}`. A commit the lab
never graded answers an empty list.

```bash
curl -s http://lab:9108/grades/0123456789abcdef0123456789abcdef01234567 | jq '.grades[] | {class, conclusion, units}'
```

The swarm asks port 9108, since a network policy can keep the lease port, 8800, closed to it.
`scripts.swarm.lab_wait.address` moves every grade url there, dropping the port and path prefix it names: the
lookup after a push to a grade ref, a wait on a
lab grade url and [`publish --via lab`](../pillars/swarm.md#publishing-through-the-lab) read a url printed or saved on port 8800 that way, and keep its text. A lab that does not
answer holds the wait. `tests/swarm/test_lab_grades_port.py` covers this as `lab-grades-on-metrics-port`.

A landing that changes a lint rule reads protected lint grades from `CI_LAB_URL`, the scheduler address.
It never derives that address from `AGENTIHOOKS_LAB_REMOTE`, which remains the git push destination.
Set `CI_LAB_URL` in the hive session environment to the scheduler host reachable from that hive;
the grade route uses port `9108`. If the setting is absent or the service cannot be reached, the landing
reports `lab grade unknown` with the missing setting or requested address. It proceeds only when GitHub
holds a green proof of the current candidate tree, checked again after rebase. A readable red lint grade
still refuses; pending lint still requests its exact protected grade. Explicit `publish --via lab` retains
its refusal when grades cannot be read.

Pending protected lint prints its wait target with `#lint`. A swarm wait on that target reads
only completed lint for the exact commit; green or red lint ends it even while mutation remains
queued. Missing or running lint holds it. The fragment is omitted from the HTTP request. Bare
grade URLs continue to wait for the whole grade; landing rechecks its protected grader before pushing.

Each grade is `scripts.ci_lab.scheduler.summary` of its state:

The head's required check names static and unit test coverage separately. Its Details link opens this
whole grade response on the metrics port when the lab address is configured. A green check can still
leave unit tests ungraded; these coverage counts describe the work performed and do not change verdicts.

| Field | Meaning |
|---|---|
| `run`, `repo`, `head`, `base`, `tree`, `grader` | What the grade grades and the grader revision it read |
| `class`, `lane` | Its scheduling class and lane |
| `conclusion` | `success`, `neutral` or `failure` once the grade closed, `null` while it is open |
| `superseded` | Whether a newer head of its lane cancelled it |
| `units` | `total` units and how many are `final` |
| `checks` | Each check run's last posted `status` and `conclusion`, `required` included |
| `coverage` | Separate `static` and `test` counts: `total`, `graded`, `passed`, `failed`, `ungraded` and `pending`. No test units means unit tests are ungraded, even when the static checks pass |
| `unit_reports` | Each available completed unit report or lost unit record, with its `kind`, `key`, `outcome` and a `url` relative to the lab host. Follow these links from the whole grade response to read the unit evidence |
| `error` | Only on the failed grade of a head pushed to a grade ref that [could not expand](#a-head-that-cannot-expand): the error's type and text, such as `CutShort: 5 starts of <sha> in a row were begun and not finished`. Secrets in it are redacted |
| `refusal` | Only on a grade [refused for its packages](#a-head-whose-packages-the-cache-lacks): the packages the lab's cache lacks |
| `refused_checks` | Only on a grade with a completed check run GitHub answered as invalid: per check, its `conclusion` and the refusal text as `reason`, secrets redacted. `checks` keeps the last status GitHub took for that check, or leaves it out when GitHub took none |
| `timing` | Only on the closed grade of a gate run on dev: the seconds of each part, `to start` from the gate run's ask to the start of the grade, `for a worker` until a worker took the unit that finished last, `running` while that unit ran, and `preparing or waiting to be read` for the rest: the preparation of the unit's tree and the wait for the pass that read its result |

The pass that closes a gate run's grade also prints those seconds and names the longest part:

```text
gate <head> took 99 s: 60 s to start, 10 s for a worker, 9 s running, 20 s preparing or waiting to be read; longest: to start
```

A long `to start` or `preparing or waiting to be read` points at the scheduler's own pass, which starts heads, reads
results and posts checks one after the other; a long `for a worker` at the queue. After a [refusal for its
packages](#a-head-whose-packages-the-cache-lacks) the second grade's `to start` holds the refusal and the load. `tests/ci_lab/test_gate_times.py`
covers this as `lab-gate-grade-times`.

A failed grade with an `error` has no units, an empty `tree` and the grader `unknown`, and there is one
per head and class: a second failure replaces its error. It shows beside any earlier grade of the head, is
left out while a held request of its class is about to grade the head again, and is removed once a later
push of the head expands. The relay ignores it and keeps the pushed branch pending.

### Skipped checks for authoritative gates

A gate the base's `delivery.yaml` lists under `lab.authoritative` leaves Actions on a pull request:
its Actions job is skipped and the `lab-verdict` job waits for the lab's `lab/<gate>` check run
instead ([Lab authority and back pressure](delivery-tiers.md#lab-authority-and-back-pressure)). A
pull request or hotfix grade runs units only for the jobs the pull request rules require, so a
listed gate such as `unit` or `mutation` never gets a unit there. For each such gate the lab posts a
`lab/<gate>` check run completed with conclusion `skipped`, and `lab-verdict` reads it on its first
poll instead of failing the gate when its 20 minute wait ends. Pull request
[#12432](https://github.com/the-cloud-clockwork/agentihooks/pull/12432) delivered it.

#### Which gates the lab skips

For a pull request or hotfix head, `MirrorExpander.expand`:

1. Reads `lab.authoritative` from `delivery.yaml` at the grader revision, which for these classes is
   the resolved test merge first parent when available, otherwise the delivered base (`authoritative_gates`).
   A head that edits the list changes nothing until it merges.
2. Drops each gate whose job has a step in `tests/ci_lab/static_gate_exclusions.json` at the
   grader revision (`static_exclusions.authority`). The authority step of `lab-authority` and `lab-verdict` drops the
   same gates, so an excluded gate stays on Actions on both sides.
3. Hands the rest to `scheduler.frame`, which keeps every listed gate its frame gives no unit as the
   plan's `idle` set. The grade state stores it as `idle`, so a restarted scheduler posts the same
   checks.

The frame holds the jobs the pull request rules require (`scheduler.PULL_REQUIRED`), each with the
static units [filed under it](#which-grades-run-static-units), and a plant pull request also holds
`split`, `unit` and `shard-check` with the head's test units under `unit`. A listed gate outside
the frame is always skipped. A listed gate inside it is skipped when the expander filed no unit for
it, as for `docs` and `writer-lock`, which the lab never grades
([Jobs the lab leaves to Actions](#jobs-the-lab-leaves-to-actions)); listing either keeps every pull
request red.

On a pull request into `dev` listing each gate gives:

| Listed gate | Lab check run on a pull request or hotfix grade | `Gate — Required` |
|---|---|---|
| `lint`, `type-gate`, `test-count` | Graded from its static units: `queued`, `in_progress`, then `completed` with the gate's conclusion | Passes on `success` |
| A gate whose job has a step in `static_gate_exclusions.json`, which names none now | None: the lab and `lab-verdict` both drop it | Reads the Actions job, which runs |
| `docs`, `writer-lock` | `skipped`: no unit | Red: every pull request requires them |
| `unit`, `shard-check` | `skipped` | Passes on a `selected` or `none` select scope, red on `full` |
| `mutation` | `skipped` | Red unless the mutation shard [runs inline](mutation-gate.md#when-the-shard-runs-inline) |

A merge group grade reads `lab.queue.authoritative` and posts `lab/<gate>` only for listed gates
with units; it never posts a skipped check. Promotion and backfill grades list no gate.

#### Configure the list

`lab.authoritative` is a list of job ids of the base's workflows, empty by default. With this block
on `dev`:

```yaml
lab:
  authoritative: [lint, unit]
  mutation:
    run_on: every_push
    mutants_per_changed_line: all
    arid: []
  check_prefix: lab
```

a pull request into `dev` runs as follows:

1. The authority step of `lab-authority` and `lab-verdict` prints `authoritative={"lint": true, "unit": true}`, and the
   Actions `lint` and `unit` jobs are skipped.
2. The lab grades the `lint` static units and posts `lab/lint` through to its conclusion. It frames
   no `unit` unit, so on its first pass it posts `lab/unit` completed `skipped`.
3. The verdict step polls both check runs and prints `lab_lint=success` for a green `lint` grade
   and `lab_unit=skipped`.
4. `Gate — Required` sets the `lint` result to `success` and the `unit` result to `skipped`. On a
   `selected` or `none` select scope `unit` is not required, so the pull request passes; on a `full`
   scope it is required and the pull request is red.

A name that is no job of the base's workflows fails the authority step with
`lab.authoritative names unknown gates: <names>`.

A listed job, in `lab.authoritative` or `lab.queue.authoritative`, that holds a static gate reading a context
name the lab cannot supply fails the authority step too, and `python -m scripts.ci_wiring` in the lint job, with
`<list> names <job>, but the lab cannot grade <gate> (<missing names>).` naming every such gate. The scheduler
builds no unit for such a gate, so the listed job would lose that part of its grade.

#### The check run the lab posts

The scheduler posts each skipped gate on the grade's first pass, beside the `queued` posts of the
other gates, and the check run never moves again:

| Field | Value |
|---|---|
| Name | `lab/<gate>`: a skipped gate is always authoritative, so it never posts as `lab-shadow/<gate>` |
| Status and conclusion | `completed`, `skipped` |
| Title | `<class> grade completed`, such as `pull_request grade completed` |
| Summary | `0 units of <gate> on <head> against <base>` |
| Units | None |
| Run, grader, details | The grade run, the grader revision and the head's commit page |

The pass prints `posted <gate> completed on <head>`. A head pushed to a `refs/grade/*` ref records
the post and prints `left <gate> completed on <head> to the relay` instead. The relay posts it only
once the grade is green and its head is pushed to the branch, as `lab/<gate>` completed `skipped`
with the title `<class> grade relayed`, the summary
`0 units of <gate> on <head> against <base>, relayed from the lab grade` and the lab grade page as
its details link. It prints `posted lab/<gate> skipped on <head>`. A red grade relays nothing.

#### How lab-verdict and Gate — Required read it

`scripts.ci_lab_verdict.conclusion` reads the newest `<check_prefix>/<gate>` check run of the App
named by `AGENTIHOOKS_LAB_APP` on the head, `lab/<gate>` with the base's `check_prefix: lab`.
`success` and `skipped` publish as posted (`PASSED`); any other completed conclusion publishes
`failure`. A check run that is absent, from another App or still
running is polled every 60 seconds (`POLL_S`) until the 1200 second wait (`WAIT_S`) ends, then
publishes `missing`, which passes no gate, and the step prints one error line that names the check:
`::error::The verdict of lab/<gate> never came: ...`, for a check the lab never posted for this commit
and base or had not finished. The step prints one `lab_<gate>=<result>` line per gate.

`python -m scripts.ci_lab_verdict current <grader root> <repo> <head> <app>` reads those checks once
more, without a wait, and returns the `NEEDS` JSON of `Gate — Required` with each `lab_<gate>` as it
stands at that moment. A check that is missing, still running, from another App or, on a gate run,
graded against another base publishes `missing` with the same error line. `Gate — Required` runs it before its script, from
the gate's base revision. The `lab_<gate>` of a gate whose GitHub job ran and ended other than
`success` or `skipped` is returned empty, so that job's own result decides and a green lab grade
never replaces a red check. A read GitHub does not answer, for the rate limit, a timeout, a network
or a server fault, is repeated every 10 seconds (`RETRY_S`) for at most 60 (`AGAIN_S`) over all checks;
a fault that lasts longer fails the gate.

On a `pull_request` run `Gate — Required` replaces the result of each authoritative job with its
non empty `lab_<gate>` output, then requires every gate the head requires to read `success` and
every other gate to read `skipped`:

| `lab_<gate>` | Gate required on this head | Gate not required on this head |
|---|---|---|
| `success` | Passes | Red |
| `skipped` | Red | Passes |
| `failure`: a red or neutral lab verdict | Red | Red |
| `missing`: no completed lab check for this commit and base | Red | Red |
| Empty or not published, as for a listed gate with no `lab_<gate>` output | The Actions job's own result decides | The Actions job's own result decides |

The head requires `select`, `collect`, `test-count`, `lint`, `lint-actions`, `type-gate`, `docs`,
`semgrep`, `writer-lock` and, unless the `select` job's `sonar` output is `skip`, `sonar`. A `full`
select scope adds `split`, `unit` and `shard-check`, a `selected` scope adds `unit-selected`, and a
pull request into `dev` adds `mutation-plan`, `mutation-stats` and, unless the shard runs inline,
`mutation`. `tests/fixtures/ci_lab/gate_required.json` records the step on these cases, among
them `pull request lab skipped for an authoritative gate the head does not run` (passes),
`pull request lab check missing at the deadline for an authoritative gate the head does not run`
(red) and `pull request lab skipped for an authoritative gate the head requires` (red).

#### Limits

- Only pull request and hotfix grades post skipped checks, and only `pull_request` runs read them:
  the `lab-verdict` job runs on no other event.
- `Gate — Required` reads a lab result only for the gates `lab-verdict` declares an output for:
  `lint`, `type-gate`, `docs`, `semgrep`, `writer-lock`, `test-count`, `unit-selected`, `unit`,
  `shard-check`, `sonar` and `mutation`. Another listed gate keeps its Actions job's result.
- `AGENTIHOOKS_LAB_OFF=true` empties the list `lab-authority` and `lab-verdict` publish, so every Actions job runs
  again. The scheduler does not read it and still posts the skipped checks, which nothing reads.
- A skipped check stands for a gate the lab does not run. Listing a gate the head requires keeps
  that head red until the lab grades the gate's units on pull requests.

#### Verify the skipped checks

Read the check run on the head:

```bash
gh api "repos/<owner>/<repo>/commits/<head sha>/check-runs?check_name=lab/unit&filter=latest" \
  --jq '.check_runs[] | {app: .app.slug, status, conclusion, title: .output.title, summary: .output.summary}'
```

It shows the lab App, `completed`, `skipped`, `pull_request grade completed` and
`0 units of unit on <head> against <base>`. `GET /grades/<sha>` shows the gate under `checks` as
`{"status": "completed", "conclusion": "skipped"}`, and the verdict step of the head's
`lab-verdict` job prints `lab_unit=skipped`.

The feature map entry `lab-skipped-authoritative-gates` holds the behaviour: the tests in
`tests/ci_lab/test_skipped_gates.py`, the relay test
`test_a_relayed_grade_posts_each_authoritative_gate_it_ran_no_unit_of_as_skipped` and the
`gate_required.json` cases above.

#### Troubleshooting skipped checks

| Symptom | Cause | Check |
|---|---|---|
| `lab-verdict` prints `lab_<gate>=missing` about 20 minutes in for a gate the head does not run, and `Gate — Required` is red | No completed `lab/<gate>` check run of the lab App reached the head: the lab has not graded it, or the check came from another App | The `gh api` read above shows each run's `app.slug` and `conclusion`; `GET /grades/<sha>` shows whether a grade of the head exists |
| `Gate — Required` prints `Every gate required for this event must succeed and other gates must be skipped.` while `lab_<gate>=skipped` | The head requires the gate: see the required list above | The `select` job's `scope` output; take the gate out of `lab.authoritative` by pull request until the lab grades it on pull requests |
| A head pushed to `refs/grade/<task>` shows no `lab/<gate>` check run on GitHub | The scheduler left the post to the relay, which relays only a green grade | The scheduler prints `left <gate> completed on <head> to the relay`; the relay prints `held <head> for <branch>: grade <run> is <conclusion>, failed units <units>` for a red grade |
| A listed gate gets no lab check and its Actions job runs | `tests/ci_lab/static_gate_exclusions.json` at the base names a step of its job | The `authoritative` line the authority step prints leaves the gate out |
| The authority step fails with `lab.authoritative names unknown gates: <names>` | A listed name is no job id of the base's workflows | Correct the name in `delivery.yaml` by pull request |
| The authority step fails with `<list> names <job>, but the lab cannot grade <gate> (<missing names>).` | A static gate of the listed job reads a context name outside `static_gates.LEASE_FIELDS` | Take the job off the list, or make the gate read a name the lab supplies |
| The verdict step prints `::error::The lab lost a unit of lab/<gate> and posted no verdict` | The lab posted `neutral`, which is a lost unit and no skip | Run `agentihooks ci lab rerequest` on the check run url, as the message says |

## Worker executors

`agentihooks ci-lab-worker` builds the pod from the [worker environment](#environment), leases units
from the scheduler and runs each through `scripts.ci_lab.executors`, the adapter its unit kind
names. Every grant of `POST /lease` carries the job's `head`, `base` and `grader` revisions: the
scheduler enqueues a grade's misses with its plan's grader revision and with the merge base of the
grade's head and base, which is the grade's base whenever that base is an ancestor of the head
and the head itself when the base descends from it.
`POST /lease` answers `426` with no grant, and records no offer, for a worker whose pod runs a
digest other than the wanted one, `CI_LAB_IMAGE` or the content of the file `CI_LAB_IMAGE_FILE` names,
under a floating tag; a pod pinned by digest is never stale, so a
release that leaves the chart's tag pinned changes nothing live. Every other request is answered
as before.

| Kind | Trees | Executor inputs |
|---|---|---|
| `static` | head, base and grader, read only, shared by the pod's units; a gate whose step passes `--baseline-commit` runs in a private writable tree of the head | the gate the unit names from the grader tree's workflow, input registry and reusable workflows (see [The worker reads the same workflows](#the-worker-reads-the-same-workflows)), the venv of the head's `.github/test-requirements.lock` digest and the lease fields and secrets its steps read (see [What a gate's steps read](#what-a-gates-steps-read)) |
| `test` | the head's open tree, a second worktree that keeps git's file modes, bound read only by the unit's sandbox and shared by the head's test units; the venv builds from the sealed head | the batch and its selected manifest records, read from the object store into its lease, the venv of the head's lockfile digest, `CI_LAB_FLAKES` and one pytest worker per slot |
| `stats` | a private copy of the head with the functions the head changes against the lease's base behind their trampolines, the base present in the pod's store, and the grader bound read only |  the tree as root, `CI_LAB_MUTATION_CACHE` and the venv of the copy's `.github/test-requirements.lock` digest |
| `mutant` | the same private trampolined copy and read only grader | the same venv, `CI_LAB_KILLERS`, `CI_LAB_MUTATION_BUDGET`, `CI_LAB_MUTATION_CAP` and the tests that the stats records of the test files its manifest names show reaching the mutant's function, with their seconds |

Before its unit runs, each executor selects or builds that venv as
[Head venv builds](#head-venv-builds) describes.

The mutation runner runs in the sandbox as `python -m scripts.ci_lab.run_mutation REQUEST OUTPUT`
from the grader tree, so the grader revision's copy of the runner grades the unit and a head change
to the runner changes no verdict. Each request names the private copy as its `tree`; every pytest
session the runner starts runs there and imports that copy's `scripts` package. The sandbox gives it the pod's
whitelist and the `PATH` a test unit gets, both from `run_static.tool_path`: the venv's `bin`, then `/usr/local/bin`,
where the worker image installs `nats-server`, then the system folders. A mutant unit passes only when every mutant is killed; a runner that exits
non zero fails its unit. The scheduler splits a function whose mutants price over the 30 minute
unit time limit into several mutant units, as
[Mutant units over the sandbox timeout](#mutant-units-over-the-sandbox-timeout) describes. Each adapter cuts every folder a unit needs, the report folder included, inside one fresh folder under
`CI_LAB_WORK_ROOT/runs` that the worker gives the lease; the worker removes that folder once the unit is delivered,
once its executor raises, and once its lease is lost or abandoned, after the report and log are read, read only
folders inside it included. The worker cuts the folder before the lease's first heartbeat, so a unit whose folder
cannot be cut sends no heartbeat and its lease reaps. Each adapter
uploads a JSON report with the unit's `seconds` (and `flaky`
for a test unit), which the scheduler stores with the verdict, and releases every tree it cut,
also when the executor raises. SIGTERM stops leasing and lets running units drain within the
termination grace: 2100 seconds, the 30 minute unit time limit (`worker.UNIT_TIMEOUT_SECONDS`,
which every executor's pod timeout reads) plus the five delivery calls of a unit (two upload
URLs, two puts and the completion) at the 60 second HTTP timeout. The worker Deployment of the
deployment repository's `ci-lab` chart sets `worker.terminationGracePeriodSeconds` to the same 2100 seconds, so
a rollout lets the longest unit finish and deliver before the pod is killed. A `426` lease answer
stops the worker the same way, without SIGTERM: it stops leasing, drains within the same grace and
its process exits 0, so the kubelet restarts the container in the same pod and pulls the floating
tag; its running units finish or are left to reap exactly as on a SIGTERM drain. The entry point
empties `CI_LAB_WORK_ROOT` first, sealed trees and folders without owner access included, so a
restarted or freshly scheduled pod always starts from an empty root: the venvs, mutation cache and
killers a worker built under it are built again after any container restart, a crash included.
Emptying changes a folder's mode only when the folder lacks one of its three owner bits, as a sealed
tree does: the work root itself is an `emptyDir` owned by root with mode 777, which the worker's
user may not change, and it is emptied as it is. A
worker answered `426` again after its restart, because the node has not pulled the wanted digest
yet, exits again at once; the kubelet's restart backoff is the only pause between those attempts.

Check the wiring offline:

```bash
agentihooks ci-lab-worker --self-test | python -c 'import json,sys; print(json.load(sys.stdin)["environment"]["names"])'
```

## Verdict store

`scripts.ci_lab.store.Store` keeps one verdict per unit key, the key the
[digest specification](#digest-specification) builds, such as `test-v1-<64 hex digest>`. Each
verdict lives in two places:

- A report object and a log object in the object store, each written once. They are the record.
- An index entry in the lab's records, the only thing `get` reads. A lost index is rebuilt from the report
  objects with `reindex`.

The scheduler environment names the NATS and object store the lab uses, `AGENTIHOOKS_BUS*` and
`CI_LAB_MINIO_*` (see [Environment](#environment)). The scheduler service builds its `Store` from them; any other
caller opens the lab's records and the object backend and passes both in, as in
[Use the store](#use-the-store).

### Verdicts

`store.Verdict` is a frozen dataclass:

| Field | Type | Meaning |
|---|---|---|
| `kind` | `str` | Unit kind in lowercase letters, such as `test` or `mutant`; it must equal the key's kind prefix |
| `key` | `str` | The unit key |
| `passed` | `bool` | Whether the unit passed; `False` is a negative verdict, stored and returned like a pass |
| `flaky` | `bool` | The unit failed, then passed on identical inputs |
| `seconds` | `float` | How long the unit took |

A flaky verdict is always a pass. `Verdict(..., passed=False, flaky=True)` raises
`ValueError: a flaky verdict is a pass: <key>`, and so does any stored verdict read back from the index
or a report that breaks the rule.

### Keys of the lab's records

| Key | Type | Holds |
|---|---|---|
| `agentihooks-ci:verdict:<kind>:<key>` | string | The verdict as JSON with sorted keys; a `static` or `test` entry expires seven days after its write (`EXPIRING`, `EXPIRY_S`) and no read renews it, an entry of any other kind has no expiry |
| `agentihooks-ci:disabled` | set | The kinds `get` never returns a verdict for |
| `agentihooks-ci:unfiled` | hash | Per kind, the JSON list of the reuse audit's mismatches whose ledger task is not filed yet; see [What a mismatch does](#what-a-mismatch-does) |
| `agentihooks-ci:loads` | hash | Per repository and refused head, the load asked of the node cache: its try, when it was asked, whether it is open, the grades to run again and the files of each lock |
| `agentihooks-ci:load-answers` | hash | Per load, lock digest and node, `loaded` or `failed` |
| `agentihooks-ci:load-nodes` | hash | Per node, when its warmer last asked for loads |

The constants are `PREFIX` (`agentihooks-ci:`), `INDEX` (`agentihooks-ci:verdict:`),
`DISABLED` and `UNFILED`. Other lab keys share the prefix, so a pattern that targets verdicts is
`agentihooks-ci:verdict:*`, never `agentihooks-ci:*`. An index value reads:

```json
{"flaky": false, "key": "test-v1-<64 hex digest>", "kind": "test", "passed": true, "seconds": 1.5}
```

Read an entry and the disabled kinds with the scheduler's environment, with `KEY` set to a unit key such as
`test-v1-<64 hex digest>`:

```bash
python - "$KEY" <<'PY'
import os
import sys

from scripts.ci_lab import lab_records

records = lab_records.opened(os.environ)
print(records.get(f"agentihooks-ci:verdict:test:{sys.argv[1]}"), records.smembers("agentihooks-ci:disabled"))
PY
```

### Object layout

`scripts.ci_lab.objects` names every path. Paths are relative to the store root: a directory for
`LocalObjects`, a bucket and key prefix for `S3Objects`.

| Path | Written by | Holds |
|---|---|---|
| `lab/<kind>/<digest>/report.json` | `Store.put` | `{"report": <report>, "verdict": <verdict>}` as JSON with sorted keys |
| `lab/<kind>/<digest>/log.txt` | `Store.put` | The unit's log bytes as given |
| `lab/stats-records/<digest>.json.gz` | A worker, through a [signed URL](#shared-stats-records) | One mutation stats record with the parts it refers to, as gzip JSON |
| `lab/grades/<run>/grade.json` | `evidence.record`, write once, called by the scheduler when it closes a grade | One grade run's evidence: its inputs and the units it used |
| `lab/heads/<head>/<run>` | `evidence.record`, write once | An empty marker naming each grade run of a head commit |
| `lab/times/<owner>--<name>/<save>.json` | The scheduler, when a grade completes and a kept time moved; the last two saves stay | The seconds the lab measured per test, which cut the next [test units](#test-units) |
| `lab/cut-times/<owner>--<name>/<copy>.json.gz` | The scheduler, when it cuts a head and a kept time moved since the last copy; a copy stays three days after the next one | The seconds per test a grade was cut with, named by `times` in its state |
| `lab/uploads/<job>/report.json` and `log.txt` | A worker, through an [upload URL](#worker-uploads) | A leased job's report and log |
| `lab/uploads/<job>/failed.jsonl` | The scheduler, before a failed test job goes back to pending, replacing earlier rows; removed when the job ends with a result or the scheduler drops it | The failed run's flake rows a [pass on the rerun](#a-pass-on-a-scheduler-rerun) writes |

`<digest>` is the 64 hex digest at the end of the key, so `test-v1-<digest>` lands in
`lab/test/<digest>/`. The schema version stays out of the path because the digest already covers
it. `unit_path(kind, key, name)` builds a unit path and raises `ValueError: not a <kind> unit key:
<key>` when the key does not read `<kind>-v<n>-<64 lowercase hex>` or names another kind.
`is_report(path)` matches only `lab/<kind>/<64 hex>/report.json`, so grade, head and upload objects
are never read as verdicts.

`scripts.ci_lab.folders.FOLDERS` lists every folder the lab writes. `tests/ci_lab/test_folders.py` reads the lab's
source and fails on a writer whose folder is not on that list, so a new folder is added there in the same change. With
the scheduler's `CI_LAB_MINIO_*` settings, this command reads the live expiry rules of the bucket, changes nothing and
exits 1 when a rule expires no folder of the lab:

```bash
python -m scripts.ci_lab folders
# lab/test/: expires lab/test/
# logs/: no folder of the lab
```

Two backends implement the `Objects` protocol of `write_once`, `read`, `keys`, `remove` and
`upload_url`. `remove(path)` deletes one object, unlinking the file or calling `delete_object`, and
takes a missing path as already gone:

| Backend | Construct | `write_once(path, data)` | `upload_url(path, expires_s)` |
|---|---|---|---|
| `LocalObjects` | `LocalObjects(root)` with a `Path` | Writes a staging file beside the path atomically, then hard links it to the path; an existing path fails the link and the call returns `False`. The staging file is removed either way | The `file://` URI of the path; it never expires |
| `S3Objects` | `S3Objects(client, bucket, prefix)` with a botocore or boto3 S3 client | `put_object` with `If-None-Match: *`; a `PreconditionFailed`, `412`, `ConditionalRequestConflict` or `409` answer returns `False`, any other error raises | A presigned `put_object` URL valid for `expires_s` seconds |

`S3Objects` stores each path at `<prefix><path>` in the bucket and strips the prefix again in
`keys`, which follows listing pages up to 10,000 and raises `ArtifactError` beyond that. The bucket
must honour `If-None-Match: *` on PUT; a server that ignores it lets a second put overwrite a
report. `LocalObjects` refuses any path that resolves outside its root.

### Store a verdict

`put(verdict, report, log)` takes the verdict, the report as a JSON-serializable mapping and the
log as bytes. It returns `True` when this call stored the verdict and `False` when the key was
already stored.

1. It writes `report.json` with `write_once`. The report object is the write once guard: the first
   put to create it owns the key.
2. When it created the report, it writes `log.txt` with `write_once` and sets the index entry to
   this verdict with a plain `SET`, which replaces an entry left over from objects that were lost.
   It returns `True`.
3. When the report already existed, it writes no log, reads the stored verdict from the report and
   indexes it with `SET NX`, so an existing entry stays as it is and a missing one comes back. It
   returns `False`.

| Situation | Result |
|---|---|
| A second put of a stored key, with any verdict | `False`; the report, the log and the index keep the first verdict |
| A put after the records lost the index | `False`; the index entry comes back holding the first verdict |
| A put after the unit's objects were lost | `True`; the new verdict is written and replaces the old index entry |
| A put that finds a report with no log, left by a writer that stopped between the two writes | `False`; no log is added, because a log of another run would not match the report |
| A put while the kind is disabled | Stored and indexed as usual; `get` misses it until `enable` |
| A key of another kind or shape | `ValueError` from `unit_path` before anything is written |

### Look up a verdict

`get(kind, key, *, bypass_negative=False)` reads the index only and returns the stored `Verdict`, or
`None`:

- when `kind` is in `agentihooks-ci:disabled`;
- when the key has no index entry, including once a `static` or `test` entry expired and after the
  records were lost, until `reindex` or a put of that key restores it;
- with `bypass_negative=True`, when the stored verdict has `passed` false. A pass is still
  returned, so a caller can rerun red units while it reuses green ones.

By default a negative verdict is a hit like a pass.

### Expire old verdicts

The key of a `static` or `test` verdict covers the worker image, so a new image leaves the older entries of
both kinds unread. Each entry of those kinds therefore expires seven days after its write. A unit whose entry
expired is queued and run like a unit never graded: the run's own outcome decides that grade. The put that
follows finds the unit's report object and indexes the first stored verdict again for seven days, as the
write once rule below says. A merge group head with fewer verdicts runs the same units or the whole suite.

### Keep the index on the bus

With `CI_LAB_VERDICTS_ON_BUS=true` the scheduler and the `audit` command read and write the index in two NATS key
value buckets. With any other value the index is the keys above in the lab's records and neither bucket is opened.

| Bucket | Kinds | Life | Cap |
|---|---|---|---|
| `ci-lab-verdicts` | `static`, `test` | The bucket's maximum age, seven days from the write | 512 MiB |
| `ci-lab-verdicts-kept` | every other kind | No age | 128 MiB |

An entry's key is `<kind>.<key>` and its value the same JSON as above. The disabled set and the unfiled record stay
in the lab's records. Nothing copies the index from one to the other: a unit with no entry runs, and its put indexes it.

A full bucket refuses new entries, and each refused write ends its pass. An entry takes about 300 bytes, so the caps hold
about 1.7 million and 430,000 entries. The scheduler's NATS user needs no purge right on either bucket and must not get
one: with it, writes would also look for pages of large values, which verdicts never have.
The buckets refuse the `Nats-Rollup` header, through which any login that may write one key could otherwise empty them.

The scheduler only opens the buckets, and one started without them stops with `BucketNotFoundError`. The hub creates
them when it starts, whether or not the switch is on, because the lab's login may not create streams. A second start
leaves them as they are. A hub that cannot create one prints `hub: the lab bucket <bucket> is not there (...)` and starts.

Without a hub, create them with a NATS user that may create and look up any stream. Leave
`AGENTIHOOKS_BUS_REPLICAS` unset here unless the hub runs with it: above 1, this command also raises every other stream of
the account to that count.

```bash
AGENTIHOOKS_BUS=nats python -m scripts.ci_lab verdict-buckets
# ci-lab-verdicts: created
# ci-lab-verdicts-kept: created
```

A grade's verdicts are read together before the grade is written, 32 exact reads at a time. `get_many` is not used: for
more than 256 keys it reads every entry of the bucket, which timed out on 561,440 entries.

When the bus does not answer, no verdict counts as missing. A head that was starting stays in the waiting set with
`holding <head>: verdict index: ...` and starts on a later pass, and a verdict that cannot be written ends its pass, as
a store error does.

Entries of disabled kinds are not read, so a head whose units are all of disabled kinds starts even then. An entry that
holds no verdict prints `verdict index: <entry> holds no verdict: <error type>` and counts as missing: its unit runs, and the
put that follows replaces it.

`reindex` fills whichever index is on from every stored report, so expired `static` and `test` verdicts come back for
seven more days.

### Keep the queue on the bus

The scheduler and the `audit`, `shadow report` and `load_measure` commands keep and read the queue, leases, grades,
disabled kinds and shadow rows in the NATS bucket `ci-lab-records`. No setting chooses another store, and `CI_LAB_RECORDS`
of earlier builds is not read. Set `CI_LAB_VERDICTS_ON_BUS=true` too. The hub creates the bucket when it starts and drops unused parts of large values from it every ten minutes. The
scheduler's login needs `STREAM.INFO`, `STREAM.MSG.GET` and `DIRECT.GET` on `KV_ci-lab-records` and may publish
`$KV.ci-lab-records.>`.

The scheduler keeps the waiting order and the jobs it read. Each ask of a worker reads the head record of the order, and
when that moved, only the parts of the order written since and the records of jobs with a new place. Each load build
takes the slots of the pending jobs from the same kept jobs. After a restart or a lost connection the scheduler reads the
whole queue once more.

### Leave a lab Redis behind

Release 2.17.1581 is the last whose lab keeps its queue, leases and grades in a Redis of its own. No command copies them:
`python -m scripts.inbox.records_move` of that release moves the swarm's keys and leaves the lab's `agentihooks-ci:` keys
where they are. To move a lab to a later release:

1. On 2.17.1581, stop sending the lab new heads and let it finish its queue.
2. Start a hub on NATS, which creates `ci-lab-records` and the two verdict buckets.
3. Set `AGENTIHOOKS_BUS=nats`, `AGENTIHOOKS_BUS_URL` and the lab's NATS credentials for the scheduler and remove
   `CI_LAB_REDIS_URL`. A lab that still names it does not start:

   ```text
   CI_LAB_REDIS_URL names a Redis, and the CI lab keeps its queue and grades in NATS. Release 2.17.1581 is the last whose lab reads that Redis: let it finish its queue there, then remove CI_LAB_REDIS_URL; the lab starts with an empty queue in NATS
   ```

4. Set `CI_LAB_REINDEX_ON_START=true` for the first start, so the verdicts are indexed again from the report objects.
   Disable each kind again that was disabled before; see [Disable and enable a kind](#disable-and-enable-a-kind).

### Disable and enable a kind

`disable(kind)` adds the kind to `agentihooks-ci:disabled` and `enable(kind)` removes it. While a
kind is disabled, every `get` of it misses, so every unit of that kind runs again; puts still store
and index its verdicts, which become hits after `enable`. Other kinds keep hitting.

The start of a grade asks once per kind whether that kind is disabled, not once per unit, so a kind
disabled while a grade starts misses from the next start on.

```python
verdicts.disable("test")
verdicts.enable("test")
```

The disabled set lives only in the lab's records. Losing them enables every kind again, and `reindex` does
not restore the set, so disable the kind again after that.

The [reuse audit](#reuse-audit) is the caller that disables a kind, when a regrade of one of its
units differs from the cached verdict.

### Rebuild the index

For a running deployment, [Recover the verdict index](#recover-the-verdict-index) explains how
to request this operation at scheduler startup without writing code inside its pod.

`reindex()` lists every object under `lab/`, keeps the paths `is_report` matches, reads each report
and indexes its verdict with `SET NX`. It returns how many entries it added. Entries already present
stay unchanged and are not counted, so a second run returns `0`. Grade, head and upload objects are
skipped. It reads every report once, so its time grows with the number of stored verdicts. Run it
after the lab's records lost the verdict index, such as a new bucket. With `client` and `verdicts` built as in
[Use the store](#use-the-store), two verdicts stored, and `key` and `stored` set to the first one's
key and verdict:

```python
>>> client.flushall()
>>> verdicts.get("test", key) is None
True
>>> verdicts.reindex()
2
>>> verdicts.get("test", key) == stored
True
>>> verdicts.reindex()
0
```

### Worker uploads

A worker writes a leased job's report and log through URLs the scheduler mints.
`Uploads(objects, expires_s=900)` is the lease API's `UploadSigner`: `upload_url(job, name)`
returns the URL for `lab/uploads/<job>/report.json` with `name="report"` or `log.txt` with
`name="log"`. On `S3Objects` it is a presigned PUT URL valid for 900 seconds unless `expires_s`
says otherwise; on `LocalObjects` it is a `file://` URI. An upload is not write once: a second PUT
to the same URL replaces the object. A presigned URL grants a write to that one object until it
expires, so keep it out of logs.

The scheduler builds its `S3Objects` with `scheduler.storage`, whose client signs SigV4 URLs over
the host alone, region `us-east-1` and path style, so a worker's PUT may carry any `Content-Type`.
A SigV2 URL, which botocore signs when no signature version is set, also signs the `Content-Type`:
the form type urllib adds to every worker PUT then makes MinIO answer 403 `SignatureDoesNotMatch`.
A refused PUT crashes the unit with that status, and the worker's crash line names the storage error code
from the response body, plus `request has expired` for an expired URL, never the URL or any other body field.

An upload URL, upload or completion call that gets no answer (refused, reset, closed or timed out), a server
error, or a malformed answer (no JSON object, or an upload URL answer without a `url`), is tried again. The worker prints `ci-lab worker: delivery call failed, retrying in <n>s`, waits 1 second,
doubling up to 10, and keeps the lease's heartbeat going until the delivery ends. It starts no new try that could
still run 300 seconds after the delivery began (`worker.DELIVERY_SECONDS`, less the client's 60 second timeout), so
the delivery fits the termination grace; the unit then crashes with the last error and its lease reaps. A refused lease token or the end of the termination grace stops the delivery with no crash.

A scheduler that starts reaps no lease for one lease life, 120 seconds (`leases.ReapHold` over
`scheduler.LEASE_TTL_MS`), counted from its first pass. A lease that expired while no scheduler ran is still its
worker's: a heartbeat the new scheduler answers in that time renews it, and the unit is neither requeued nor lost. A
lease no worker renews is reaped by the first pass after that time.

Workers ask the scheduler's lease API on port `8800`:

```http
GET /upload-url?job=<job>&token=<lease token>&name=report
```

| Status | Body | When |
|---|---|---|
| 200 | `{"url": "<upload URL>"}` | The token holds the job's lease and `name` is `report` or `log` |
| 403 | `{"error": "lease token refused"}` | `job` or `token` is missing, or the token does not hold the lease; checked before `name` |
| 400 | `{"error": "upload name must be report or log"}` | Any other `name` |

On `LocalObjects` the worker writes the file at the `file://` path. On `S3Objects` the URL signs only
the host header, so a plain PUT of the bytes uploads the file:

```bash
url="$(curl -fsS "$CI_LAB_SCHEDULER_URL/upload-url?job=$JOB&token=$TOKEN&name=log" | jq -r .url)"
curl -fsS -X PUT --upload-file log.txt "$url"
```

### Shared stats records

`CI_LAB_MUTATION_CACHE` is private to a pod, so the workers share its records through the object store
(`scripts.ci_lab.shared_stats`). A stats request, alone or before a mutant request, runs like this:

1. The runner gets the request with `share` set. When the pod holds every record that fits, it answers the
   stats and nothing else happens. When it lacks some, it traces nothing and names, per test file, the record's
   key, the pointer the cache finds it by and the object's name.
2. The worker fetches those objects into `CI_LAB_MUTATION_CACHE`, 16 at a time.
3. The runner gets the plain request. It checks each fetched record against its tree as it checks the pod's own,
   and traces only the test files no record fits.
   It traces them in batches of 8 (`run_mutation.BATCH`), each in a child process of its own and at most 4 side
   by side (`run_mutation.LANES`), and itself keeps the records of a batch in `CI_LAB_MUTATION_CACHE` when that
   batch ends green. After a red batch it starts no other and keeps the green ones that still ran beside it.
   The lanes go on while it saves, so the saves are bound by the unit's time limit alone.
4. The worker stores the records that run made and no object held, also when the run failed or was stopped at the
   unit's time limit, so the next worker traces only the files that are left.

A test file that reaches a module loaded under a computed name may reach any module, so naming or storing its record
takes the closure of every module of the tree. The runner walks it once and keeps it as a `.walk` file in
`CI_LAB_MUTATION_CACHE` (`scripts.ci_lab.module_walk`), which the next run or unit over a tree of the same content reads
back. Its name covers the content of every tracked file, the runner's own code and the Python version, so a walk of any
other content is never used. The pod keeps the newest four.

A walk over other content parses only the files that changed. The runner keeps what the walk reads from each source file
(its imports, its text constants, its folder scans and whether it loads a module under a computed name) as a line of
`modules.facts` in the same folder, under the file's content and package, the runner's own code and the Python version.
What those facts mean in a tree is worked out on every walk, where folder scans that find the same files are matched
once: the folders the tree holds, whether the scan lists modules and its pattern decide what it finds. A pattern that
names no folder of the tree is tried only on the files that end as it does. A line that cannot be read is made again.
The file keeps to 64 MiB (`module_walk.FACTS_BYTES`), the facts of the current walk first, and drops facts no walk used
for seven days (`module_walk.FACTS_DAYS`). Over 18 commits of dev, five apart, naming the records of eight test files
took 8.7 seconds on average instead of 50.3, measured on GitHub runners on 26 December 2026.

Keying the tests of a head reads the hashes of the functions, the class names and the imports of every source file the
manifest names (`scripts.ci_lab.sources`). The scheduler keeps them the same way, as lines of `sources.facts` in the
`walks` folder below, under the file's content, the package its imports are resolved in, the code that reads it and the
Python version. The pass and the child processes beside it share the file, so a head hashes the bytes of every file
but parses only those whose text no head of the last seven days held.

The scheduler names the same records for the [mutation units](#mutation-units) of a head, so it keeps the walks and the
facts too, in the `walks` folder of `CI_LAB_MIRROR_STORE`, for the builds beside its pass and in it. A replacement Pod
adopts the facts but not the walks, so its first build walks every module once and parses only the files whose text or
reader changed. The folder counts toward
`CI_LAB_CACHE_LIMIT_BYTES`.

A test file whose batch did not end green has no record. A further batch costs about 0.4 seconds to start, measured on
25 December 2026, against 8 seconds an average test file takes to trace.

The key is the one of the test file's stats unit: the sha256 over the content of the test file and all it
reaches, the configuration, the lockfile and the options. The object's name also covers the content of
`run_mutation.py` and the Python version, so another runner or Python never meets an older record.

The worker holds no store credentials and asks the lease API for the URLs, at most 500 names a call:

```http
POST /stats-urls
{"job": "<job>", "token": "<lease token>", "method": "get", "names": ["<64 lowercase hex>"]}
```

| Status | Body | When |
|---|---|---|
| 200 | `{"urls": {"<name>": "<signed URL>"}}` | The token holds the lease of a stats or mutant unit; `method` is `get` or `put`, and a URL allows only that |
| 403 | `{"error": "lease token refused"}` | The token does not hold the lease |
| 400 | `{"error": "bad request"}` | A unit of another kind, another method, or a name that is not 64 lowercase hex |

The store only saves time. A missing object, a broken one, a refusal or no answer leaves the test file to be
traced, and the unit's outcome is the one that trace gives. Fetching and storing each stop after 60 seconds, a
call after 10, and the first call without an answer or with a server error ends that step. No unit waits for
another, so two units that start together on two pods both trace. A broken object is replaced by the next worker
that traces its file. The worker logs `ci-lab worker: stats records of <job>: <n> wanted, <m> from other workers`.

Nothing in this package expires `lab/stats-records/`; give the prefix a lifecycle rule on the bucket. A record
that expired is traced and stored again.

### Use the store

With a local directory:

```python
import os
from pathlib import Path

from scripts.ci_lab import digests, lab_records, objects, store

client = lab_records.opened(os.environ)
verdicts = store.Store(client, objects.LocalObjects(Path("/srv/ci-lab")))

key = digests.test_key(inputs)
hit = verdicts.get("test", key)
if hit is None:
    verdict = store.Verdict(kind="test", key=key, passed=True, flaky=False, seconds=12.4)
    verdicts.put(verdict, {"tests": 40, "failed": []}, log)
```

With an S3 compatible bucket such as MinIO, reusing `client` from the local example, where
botocore reads its credentials from its usual environment variables:

```python
import botocore.session

s3 = botocore.session.get_session().create_client("s3", endpoint_url="https://objects.example.test")
blobs = objects.S3Objects(s3, "ci-lab", "ci/")
verdicts = store.Store(client, blobs)
signer = objects.Uploads(blobs)
```

`inputs` is the unit's `digests.TestInputs` and `log` the batch log as bytes. The tests in
`tests/ci_lab/test_store.py` run the store behaviours on the store double against both backends; the case
of lost objects runs on `LocalObjects` only.

### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| `get` returns `None` for a unit that ran | The kind is disabled, the index entry is gone, or the caller bypassed a negative verdict | `SISMEMBER agentihooks-ci:disabled <kind>` and `EXISTS agentihooks-ci:verdict:<kind>:<key>`; after a flush run `reindex()` |
| `put` returns `False` and `get` returns another verdict than the one put | The key was stored first by another put; the first verdict stands | Read `lab/<kind>/<digest>/report.json` |
| `ValueError: not a <kind> unit key: <key>` | `Verdict.kind` differs from the key's kind, or the key is not `<kind>-v<n>-<64 hex>` | Build the key with the `digests` builder of that kind |
| `ValueError: a flaky verdict is a pass: <key>` | A verdict has `flaky` true and `passed` false | Set `flaky` only on a pass that followed a failure |
| `reindex()` returns `0` right after a flush | No report objects under `lab/` at this root, from a wrong directory, bucket or prefix; or every entry was already indexed | `verdicts.objects.keys("lab/")` lists the stored objects |
| A unit folder holds `report.json` without `log.txt` | The writer stopped between the two writes; later puts never add a log | To run the unit again, delete its folder and its index entry; the next put stores a fresh verdict |
| A worker gets `403` from `/upload-url` | The lease expired or the token belongs to another lease | Heartbeat before the lease expires; once it has expired, lease the job again |

## Recovery

The node mirror and uv cache can be rebuilt from the repository. The verdict index can
be rebuilt from report objects; a lost object bucket needs its backup restored first. The
deployment repository owns the CI lab chart, node cache script and
[bucket backup runbook](#deployment-recovery-runbook).
Change chart values through that repository's delivery process. Pod recreation and scheduler
restarts below retain the deployed code.

The scheduler supports startup reindexing. The node recovery steps use the deployment's
node-cache DaemonSet. The scheduler's mirror age gauge is one unlabelled series read from the
`fetched-at` stamp under its own `CI_LAB_GIT_MIRROR`, as listed in [Metrics](#metrics), so it
shows no other node's mirror. A worker with `CI_LAB_NODE_NAME` reports its own node's stamp as
`ci_lab_node_mirror_age_seconds{node}`, so a fresh node has a series only once a worker runs
there; a successful fetch log alone does not prove the fresh-node metric requirement.

### Deployment recovery runbook

In the deployment repository, open `docs/2K-CI-LAB.md`, section `Recovery`, for the cluster's
cache paths, bucket addresses and backup target. Chart overrides belong in
`k8s/charts/ci-lab/values.yaml`; the refresh script is
`k8s/charts/ci-lab/files/warm-node-cache.sh`. Keep deployment addresses in that repository.
[Where they live and how they deploy](#where-they-live-and-how-they-deploy) also lists the
deployment's lab monitoring resources.

### Configure node recovery

These chart overrides use an example host cache root. Keep the root consistent with worker
mounts, and retain the chart's node selection and tolerations so a cache pod reaches each CI node:

```yaml
nodeCache:
  path: /var/cache/example-ci-lab
  uid: 1001
mirror:
  intervalSeconds: 60
scheduler:
  repository: https://github.com/the-cloud-clockwork/agentihooks.git
  reindexOnStart: false
```

The chart's refresh interval defaults to 60 seconds. The `ci-lab-node-cache` DaemonSet mounts
`nodeCache.path` as `/cache`; its `prepare` init container creates `git` and `uv` for
`nodeCache.uid`. A cold autoscaled node needs no manual cache creation. Its first refresh:

1. Creates the bare mirror at `git/agentihooks.git` under the cache root.
2. Fetches all branches and pull request heads from `scheduler.repository`.
3. Atomically updates the mirror's `fetched-at` stamp with the last successful fetch time in
   epoch seconds.
4. Warms `uv` from the dev branch's `.github/test-requirements.lock`, applying
   `.github/test-excludes.txt` when present.

The uv marker `uv/warmed-lock` records the blobs of the lockfile, the excludes file and
`.github/test-constraints.txt`. Three unchanged blobs skip another install; a repository without that dev lockfile logs a skip. This cache contains packages for
venv creation, not the verdict index.

Inspect the cache pods and their refresh output:

```bash
kubectl -n ci-lab get daemonset ci-lab-node-cache
kubectl -n ci-lab get pods -l app.kubernetes.io/component=node-cache -o wide
kubectl -n ci-lab logs -l app.kubernetes.io/component=node-cache -c warm --tail 20
```

A successful refresh logs `mirror fetched`, followed by `uv cache warmed for lock <blob>` or
`uv cache current for lock <blob>`. The stamp advances before uv warming, so a failed package
install can follow a successful git fetch. When the scheduler's `CI_LAB_GIT_MIRROR` is a node
cache mirror, verify that its `ci_lab_mirror_age_seconds` sample is below `mirror.intervalSeconds`
after one completed loop. For every other node, read its `fetched-at` stamp with the commands
above and retain the fetch output as cache evidence.

### Recover an interrupted refresh or deleted cache

Each refresh first acquires `git/.warm.lock` with `flock`. With that lock held, it removes
stale `*.lock` files inside the mirror before fetching. A killed fetch therefore recovers on
the next loop. A concurrent refresh logs
`node cache refresh skipped: another run holds the cache lock` and tries again on the next loop.

Deleting the host cache root leaves running pods mounted on the deleted directory. Deleting
only its `git` directory also needs pod recreation: the root belongs to root, so the refresh
user cannot recreate that directory. The refresh logs `node cache refresh failed` and the
stamp stops advancing. Recreate the node-cache pod on the affected node so the kubelet and
`prepare` init container recreate the directories:

```bash
NODE=example-ci-node
kubectl -n ci-lab delete pod -l app.kubernetes.io/component=node-cache \
  --field-selector "spec.nodeName=$NODE"
```

Restart affected worker pods as well when they retain the deleted mount. A replacement cache
pod rebuilds the mirror and uv cache like a cold node; cache loss does not restore or remove
the report objects in the bucket.

### Recover the verdict index

Restore access to NATS and the existing report bucket before starting the scheduler. Preserve
the [scheduler startup prerequisites](#run-the-scheduler-service), including bus consumers,
repository access and `CI_LAB_URL`; reindexing runs after dependency construction and before
either HTTP listener starts.

For a host service with that environment already configured, request one recovery startup:

```bash
CI_LAB_REINDEX_ON_START=true agentihooks ci-lab-scheduler
```

Only lowercase `true` requests recovery. Unset, `false`, `True` and `1` all skip reindexing.
For the chart deployment, deliver this override through git instead:

```yaml
scheduler:
  reindexOnStart: true
```

The chart injects `CI_LAB_REINDEX_ON_START=true` and rolls the scheduler. Read its startup output:

```bash
kubectl -n ci-lab logs deployment/ci-lab-scheduler \
  | grep --line-buffered -E 'reindexed [0-9]+ verdicts'
```

The scheduler prints and flushes `reindexed N verdicts`, where N counts entries added, then
starts serving. The line `reindexed 1 verdicts` is an example for one missing entry, not a
deployed recovery result. Existing entries remain unchanged; another run can print
`reindexed 0 verdicts`. The [store rebuild rules](#rebuild-the-index) explain the report scan.

If another recovery pass is needed while the chart setting remains on, restart the scheduler:

```bash
kubectl -n ci-lab rollout restart deployment/ci-lab-scheduler
kubectl -n ci-lab rollout status deployment/ci-lab-scheduler
```

After verification, deliver `scheduler.reindexOnStart: false` through git, or remove the
environment override from the host service. Leaving it on reads every report on every start
and delays readiness as the bucket grows. Reindexing restores verdict entries only: queued
and leased units remain lost, and disabled kinds become enabled once the lab's
records are lost. Restore those disable decisions before resuming reuse; see [Disable and enable a kind](#disable-and-enable-a-kind).

### Restore a lost bucket

Use the [deployment recovery runbook](#deployment-recovery-runbook) to identify the backup
endpoint and retained copy.
The supplied deployment's nightly MinIO backup mirrors buckets without deleting objects from
the backup. A restore cannot recover reports written after the last successful backup; their
units miss the verdict cache and grade again.

From a workstation with `mc`, inject the endpoints and credentials through the approved secret
mechanism. Set `CI_LAB_RESTORE_ENDPOINT` and `CI_LAB_BACKUP_ENDPOINT` to the destination and
backup addresses, and `CI_LAB_MINIO_BUCKET` to the bucket, for example `ci-lab-artifacts`.
`MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD` below are environment references, never literal values:

```bash
mc alias set lab-restore "$CI_LAB_RESTORE_ENDPOINT" "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD"
mc alias set lab-backup "$CI_LAB_BACKUP_ENDPOINT" "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD"
mc mb --ignore-existing "lab-restore/$CI_LAB_MINIO_BUCKET"
mc mirror --overwrite --preserve "lab-backup/$CI_LAB_MINIO_BUCKET" "lab-restore/$CI_LAB_MINIO_BUCKET"
```

Restore the bucket before recovering its index. Retain both the fresh-node metric sample
and the deployed scheduler's `reindexed N verdicts` line to prove full recovery.

### Recovery troubleshooting

| Symptom | Check and action |
|---|---|
| No cache pod on the new node | Check DaemonSet readiness, node selection, tolerations and the `prepare` init container before investigating the refresh script |
| `mirror fetched` followed by `node cache refresh failed` | The stamp was already updated; inspect repository lockfile access, package downloads and uv cache permissions |
| Refresh repeatedly skips | Another run holds `git/.warm.lock`; confirm that run's state before treating a stale mirror lock as the cause |
| Refresh fails after cache directory deletion | Recreate the affected node-cache pod and workers holding deleted mounts |
| Mirror age sample is absent | The scheduler found no `fetched-at` stamp holding a whole number under its `CI_LAB_GIT_MIRROR` at the scrape; check that path is a node cache mirror and read its stamp |
| No reindex line | Check the exact environment value and startup dependency errors; the chart's default `false` omits the variable |
| Reindex prints zero | Existing entries are preserved, or no matching reports exist in the configured bucket; check the endpoint, bucket and report objects |
| Scheduler readiness is delayed during recovery | Reindex reads every report before serving; inspect startup logs and object store access, then disable the startup setting after recovery |
| Verdicts return but queued work or disabled kinds are missing | Reindex restores only verdict entries; reconstruct pending work and restore disable decisions separately |

## Reuse audit

`scripts.ci_lab.audit` checks the [verdict store](#verdict-store)'s reuse. The `grade` method of
`ports.lab` grades units again with no store reuse, and the audit compares each fresh verdict with
the cached one. When one differs, the audit stops reuse of that kind, files a ci task on the ledger
and raises `CILabVerdictMismatch`. The task asks for the fix of an input the kind's key misses; the
audit itself only detects the difference, not its cause.

| Call | Units it grades again | Class |
|---|---|---|
| `promotion_audit(ports, head)` | Every unit of the head's cached promotion grade, from `ports.lab.suite(head)` | `Priority.PROMOTION` |
| `sample(ports, day, share=audit.SHARE)` | A deterministic share of the units the store answered on `day`, from `ports.lab.hits(day)`; `SHARE` is `0.05`, 5 percent | `Priority.BACKFILL` |

Both return the audit's `Regrade` and write nothing when every compared verdict agrees.

The production command supplies the adapter and calls `promotion_audit` for an explicit development
head and its completed promotion run. Run it with the scheduler's bus, object storage, mirror and
GitHub App environment settings:

```bash
python -m scripts.ci_lab audit \
  --head "$DEV_HEAD" --run "$SOURCE_RUN" \
  --repo "$CI_LAB_REPOSITORY" --ledger "$LEDGER_SLUG" --url "$CI_LAB_URL"
```

The adapter checks the original immutable grade evidence, its cached reports and every recorded
unit. Fresh promotion expansion must reproduce the complete test batch inventory and its inputs.
That expansion cuts with the [test times the grade names](#test-units), so times that moved since change nothing. A
grade that names none, such as one stored before grades named them, or whose copy is gone or damaged is refused with `audit source
is not auditable` and exit two, before anything is queued.
Every recorded unit then receives a new job key in the promotion class, with the original checkout
and copied manifest. Completed queue jobs and stored verdicts cannot answer those fresh jobs.
The command captures the original verdicts before enqueueing, so a concurrent reuse disable cannot
remove a unit from comparison. Original objects remain unchanged.

The command prints JSON containing the source run, audit run, head, comparison conclusion,
immutable report path and a real `/grades/<head>` URL served by the lab. The report includes the
expected and received unit counts and each original unit's fresh execution. Matching comparisons
exit zero; mismatches exit one after the existing reuse disable and ledger filing behavior.
Missing or incomplete inputs, lost execution and absent reports fail. `--timeout` bounds the wait
in seconds, defaulting to 3600. The command is an explicit invocation; automatic promotion
invocation remains a separate integration.

`python -m scripts.ci_lab audit-compare` runs only the first part of the audit, with the same settings: it cuts the
commit again with the times the grade names and compares the units. It takes the newest finished grade of a push to dev,
or the one `--run` names, queues and stores nothing and leaves reuse on. It prints the run, head, unit counts, the copy
of the times and how many times `moved` since the cut, and exits zero; a refused grade exits two with the audit's own
words.

Daily sampling still requires a recorded history of actual cache hits. The production adapter's
`hits(day)` reports that history as unavailable. It never substitutes grade membership or an empty
sample for missing history.

### Ports

`audit.Ports(store, lab, tasks, slug)` is a frozen dataclass:

| Field | Type | What the audit does with it |
|---|---|---|
| `store` | `store.Store` | Reads each cached verdict with `get`, stops reuse with `disable` and keeps each kind's mismatches with `keep_unfiled` until `filed` |
| `lab` | `audit.Lab` | Lists the units to compare and grades them |
| `tasks` | `audit.Tasks` | Files one task per differing kind with `add_task(slug, fields, by)`; `scripts.swarm.ledger_client.LedgerClient` has that method |
| `slug` | `str` | The ledger the tasks go to |
| `baseline` | Optional mapping from kind and key to `store.Verdict` | Compares captured verdicts when provided; otherwise reads the store as before |

`audit.Lab` is a protocol of three methods:

| Method | Returns |
|---|---|
| `suite(head)` | Every unit of the head's cached promotion grade, as `audit.Cached` |
| `hits(day)` | Every unit the store answered on that UTC day, once per unit and head, as `audit.Cached` |
| `grade(units, tier)` | An `audit.Regrade`: the run of a grade of those units in the tier's class with no store reuse, and the `store.Verdict` of each unit it graded |

`audit.Cached(kind, key, head, run)` names one unit a grade answered: its kind and key, the head it
graded and the run whose verdict that grade used. That run is the cached run a mismatch names.
`audit.Regrade(run, verdicts)` holds the audit's own run and a tuple of verdicts.

### Sample of a day's hits

`chosen(day, hits, share)` picks the units `sample` grades. `sample` takes one day per call;
nothing calls it on a schedule yet.

1. The seed is `digest({"day": day})`, the sha256 hex of the record's canonical JSON, as in the
   [digest specification](#digest-specification).
2. Each hit ranks by `digest({"seed": <seed>, "unit": "<kind>:<key>", "head": <head>})`, lowest
   hex string first.
3. It returns the first `ceil(share * len(hits))` hits of that ranking.

The same day and hits give the same units on every machine and every run, in whatever order the
hits arrive. Another day gives another selection. The same unit hit on two heads is two hits that
rank apart, so one can be picked without the other. `day` is hashed as given and never parsed: the
tests pass a UTC day as `YYYY-MM-DD`, and two callers that format the day differently pick
different units.

| Hits that day | Units graded at `share=0.05` |
|---|---|
| 0 | 0 |
| 1 to 20 | 1 |
| 21 to 40 | 2 |
| 41 | 3 |
| 100 | 5 |

```python
>>> from scripts.ci_lab import audit
>>> hits = [
...     audit.Cached("test", f"test-v1-{n:064x}", "a" * 40, f"grade-v1-{n:03d}")
...     for n in range(40)
... ]
>>> len(audit.chosen("2026-11-18", hits, audit.SHARE))
2
>>> audit.chosen("2026-11-18", hits, 0.05) == audit.chosen("2026-11-18", hits[::-1], 0.05)
True
>>> audit.chosen("2026-11-18", hits, 0.05) == audit.chosen("2026-11-19", hits, 0.05)
False
```

### Mismatches

`mismatches(store, units, regrade)` reads each unit's cached verdict with `store.get` and its
fresh verdict from the regrade, in the order of `units`:

| Cached verdict | Fresh verdict | Result |
|---|---|---|
| Pass | Fail | Mismatch |
| Fail | Pass | Mismatch |
| Flaky pass | Fail | Agrees: a flaky pass already failed once on the same inputs |
| Pass or fail | The same | Agrees |
| None: no index entry, or the kind is disabled | Any | Not compared |
| Any | None: the regrade holds no verdict for the unit | Not compared |

`get` runs with its default, so a cached negative verdict is compared like a pass. A disabled
kind's `get` misses, so an audit compares nothing of a kind that is already disabled. It still
grades that kind's units: the audit passes every unit it listed to `grade` and skips only the
comparison, so each later audit spends a grade on a disabled kind for nothing.

### What a mismatch does

The audit first reads the mismatches an earlier audit could not file with `audit.unfiled(store)`
and puts them ahead of the ones it finds itself. When any mismatch remains, the audit:

1. Disables every differing kind with `Store.disable` and records its mismatches with
   `Store.keep_unfiled`, all of them before it files any task. The whole kind stops hitting, its
   agreeing units included; other kinds keep hitting.
2. Files one task per kind, in sorted kind order, with `tasks.add_task(slug, fields, "swarm")`,
   and drops the kind's record with `Store.filed` once the ledger takes the task. `"swarm"` is
   `audit.SENDER`.
3. Raises `CILabVerdictMismatch`.

Each task carries these fields:

| Field | Value |
|---|---|
| `task` | `lab-mismatch-<kind>-<16 hex>`, where the hex is the first 16 characters of `digest({"kind": <kind>, "run": <audit run>})`, so one id per kind and audit run; the prefix is `audit.TASK_PREFIX` |
| `title` | `Lab verdict mismatch: <kind> reuse disabled` |
| `lane` | `ci` |
| `kind` | `ci` |
| `rank` | `urgent` |
| `description` | Every mismatch of the kind with its cached run and the audit run, then the rule that reuse stays off until a pull request enables the kind again |
| `not_duplicate` | `audit.NOT_DUPLICATE`: `The lab audit files one task per kind and audit run whose regrade differs from the cached verdicts.` |

A description reads, with two units of the kind differing:

```text
The lab audit regraded test units differently from their cached verdicts: <key one> cached passed by run grade-v1-first, regraded failed by run grade-v1-audit; <key two> cached passed by run grade-v1-second, regraded failed by run grade-v1-audit. Reuse of test verdicts is off until a pull request enables the kind again with the fix for the input its key misses.
```

`CILabVerdictMismatch` is a `RuntimeError`. Its `mismatches` attribute is a tuple of
`audit.Mismatch(cached, regraded, cached_run, audit_run)` across every kind, in the order of the
units, and its message names the differing kinds sorted and comma separated:

```text
regraded verdicts differ from the cached ones for static, test
```

When the ledger refuses a task, the exception `add_task` raised propagates and
`CILabVerdictMismatch` is not raised. Every differing kind is already disabled, so none is reused.
The refused kind and every later kind in sorted order have no task, and their mismatches stay in
`agentihooks-ci:unfiled` with each cached verdict, regraded verdict, cached run and audit run. The
next `promotion_audit` or `sample` files those tasks again with the same units, under its own audit
run's task id, although it no longer compares the disabled kind, and raises `CILabVerdictMismatch`
naming them. `audit.unfiled(store)` returns the recorded mismatches as `audit.Mismatch` values,
ordered by kind.

### Enable reuse again

The audit never enables a kind. Reuse of a kind comes back through a pull request that fixes the
input its key misses, as the task says. No code enables a kind when that pull request merges, and
no service, command or workflow calls `Store.enable` yet. The call is:

```python
verdicts.enable("test")
```

It removes the kind from `agentihooks-ci:disabled`. Losing the lab's records empties that set too, which
enables every kind again; see [Disable and enable a kind](#disable-and-enable-a-kind).

`enable` leaves the kind's entry in `agentihooks-ci:unfiled`. A kind enabled before its task is
filed is disabled again by the next audit, which files the recorded units; a recorded unit that
differs again in that audit is listed twice in the task.

### Use it

With `client` and `verdicts` built as in [Use the store](#use-the-store), `lab` an object with the
`Lab` methods, `slug` the ledger and `head` a dev head:

```python
import datetime

from scripts.ci_lab import audit
from scripts.swarm.ledger_client import LedgerClient

ports = audit.Ports(store=verdicts, lab=lab, tasks=LedgerClient(), slug=slug)

try:
    audit.promotion_audit(ports, head)
    audit.sample(ports, datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d"))
except audit.CILabVerdictMismatch as found:
    for mismatch in found.mismatches:
        print(mismatch.cached.kind, mismatch.cached.key, mismatch.cached_run, mismatch.audit_run)
    raise
```

A mismatch in the promotion audit stops the sample in this example; call each in its own `try` to
run both.

### Verify

The tests in `tests/ci_lab/test_audit.py`, under the feature map entry `lab-reuse-audit`, run in CI
on a verdict store over the store double, a fake lab and a recording ledger. They cover a seeded mismatch that
disables its kind, files the task with both runs and raises; matching verdicts that file nothing;
the flaky pass rule; units with no verdict on either side; one task per differing kind; a ledger
that refuses the task; the sample's share and class; and the sample's ranking from the day digest.

After an audit raised, read the disabled kinds and the task it filed, with `KIND` set to a
differing kind, `RUN` to the audit run and `SLUG` to the ledger in `Ports.slug`:

```bash
python -c 'import os; from scripts.ci_lab import lab_records; print(lab_records.opened(os.environ).smembers("agentihooks-ci:disabled"))'
task="$(python - "$KIND" "$RUN" <<'PY'
import sys

from scripts.ci_lab.audit import TASK_PREFIX
from scripts.ci_lab.digests import digest

kind, run = sys.argv[1:]
print(f"{TASK_PREFIX}{kind}-{digest({'kind': kind, 'run': run})[:16]}")
PY
)"
agentihooks ledger --slug "$SLUG" get "tasks/$task"
```

Run the `python` step from the root of a checkout of this repository. With `KIND=static` and
`RUN=grade-v1-audit` it prints `lab-mismatch-static-73a2319d23e54d76`.

### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| `CILabVerdictMismatch: regraded verdicts differ from the cached ones for <kinds>` | A regrade differed from a cached verdict of each named kind | `found.mismatches` lists every unit with its cached run and the audit run; the filed task names the same |
| Every unit of a kind runs again after an audit | The audit disabled the kind | `SISMEMBER agentihooks-ci:disabled <kind>`; reuse comes back as in [Enable reuse again](#enable-reuse-again) |
| A later audit finds nothing for a kind that differed before | The kind is disabled, so its `get` misses and nothing of it is compared | `SISMEMBER agentihooks-ci:disabled <kind>` |
| A unit that ran is never compared | It has no index entry, or the regrade holds no verdict for it | `EXISTS agentihooks-ci:verdict:<kind>:<key>`, and the verdicts of the `Regrade` the lab returned |
| A cached pass regraded red is not reported | The cached verdict is flaky; a flaky pass agrees with a failure | The `flaky` field of the index entry |
| The ledger's error propagates instead of `CILabVerdictMismatch` | `add_task` raised for one kind | The ledger error names the ledger and its refusal detail, not the kind; `SMEMBERS agentihooks-ci:disabled` lists the disabled kinds, this audit's among them. Each differing kind is already disabled, so none is reused. The refused kind and every later kind in sorted order have no task, and a later audit files none because a disabled kind is not compared. The mismatch list is lost with the exception. Each unit's cached run comes from `ports.lab.suite(head)`, or from `chosen(day, ports.lab.hits(day), share)` for a sample. The audit run and the fresh verdicts exist only in the `Regrade` that `grade` returned, which the audit does not return on this path, so they are recoverable only from the lab's own record of that grade. File those ci tasks by hand, naming the kind and both runs |
| An audit grades units of a kind it then does not compare | The kind is disabled; the audit grades every listed unit and skips only the comparison | `SMEMBERS agentihooks-ci:disabled`; leave a disabled kind's units out of what the lab lists |
| Two callers sample different units on the same day | They pass the day in different formats, or their lab returns different hits | Pass the UTC day as `YYYY-MM-DD` and compare the `hits(day)` lists |

## Retry policy

`scripts.ci_lab.retry` decides whether a unit runs again after a result. Under the default counts a
unit whose worker was lost gets one more run, and a test failure, a static gate failure or a
survived mutant is final at once. The one rerun of a failed test is the
[flake rule](#the-flake-rule) in the run tests engine; a test unit that passes on a rerun this policy
allows is [graded flaky too](#a-pass-on-a-scheduler-rerun). `decide` returns `retry` or `final`, and
`red` says whether a final result makes its unit's grade red. `retry.policy` reads the counts from `lab.retry` in
`delivery.yaml`.

The scheduler calls it on every finished job; [What reaches the policy](#what-reaches-the-policy)
covers the lease and crash paths.

### Outcomes

`retry.UnitResult` is a frozen dataclass:

| Field | Type | Meaning |
|---|---|---|
| `outcome` | `str` | How the run ended, one of the outcomes below |
| `attempts` | `int` | How many times the unit already ran again: `0` on its first run, `1` on its first rerun |

`decide` compares the outcome text exactly, case included, and sorts it into one of three kinds:

| Outcome | What happened | Kind | Count it spends |
|---|---|---|---|
| `passed` | The unit passed | pass | none; always final and green |
| `lost` | The unit's lease expired | loss | `lost` |
| `crash` | The worker running the unit crashed | loss | `lost` |
| `unbuilt` | The lab's package cache lacks packages of the unit's head | refusal | none; always final |
| `failed` | A test failed | failure | `failed` |
| `gate_failed` | A static gate failed | failure | `failed` |
| `survived` | A mutant survived | failure | `failed` |
| Any other text, such as `Passed` or `timeout` | Unknown to the policy | failure | `failed` |

An outcome the policy does not know is a failure, so a misspelled outcome never earns a retry
under the default counts.

### Decide

`decide(result, rules=retry.DEFAULT)`:

1. `passed` and `unbuilt` are `final`.
2. A loss may run again `rules.lost` times; any other outcome `rules.failed` times.
3. It returns `retry` while `result.attempts` is below that number, else `final`.

Under the default counts, `lost: 1` and `failed: 0`:

| Outcome | `attempts` 0 | `attempts` 1 | `attempts` 2 |
|---|---|---|---|
| `passed`, `unbuilt` | `final` | `final` | `final` |
| `lost`, `crash` | `retry` | `final` | `final` |
| `failed`, `gate_failed`, `survived`, any other | `final` | `final` | `final` |

`red(result)` is `True` for a failure, `failed`, `gate_failed`, `survived` or an outcome unknown to
the policy, and `False` for `passed` and for an outcome that ends without a verdict, `lost`,
`crash`, `cannot_run` or `unbuilt`, which leaves the grade neutral instead. It does not check that the result
is final, so call it only after `decide` returned `final`. A unit lost on its first run and lost
again on its rerun is `final` and leaves the grade neutral:

```python
>>> from scripts.ci_lab import retry
>>> first = retry.UnitResult(outcome="lost", attempts=0)
>>> second = retry.UnitResult(outcome="lost", attempts=1)
>>> retry.decide(first)
'retry'
>>> retry.decide(second)
'final'
>>> retry.red(second)
False
```

With `retry.Policy(lost=2, failed=1)` a lost unit runs again twice and a failed one once:

| Result | `decide` |
|---|---|
| `UnitResult("lost", 1)` | `retry` |
| `UnitResult("lost", 2)` | `final` |
| `UnitResult("failed", 0)` | `retry` |
| `UnitResult("survived", 0)` | `retry` |
| `UnitResult("failed", 1)` | `final` |

### Configure the counts

`lab.retry` in the repository's `delivery.yaml` sets the two counts. The block is optional, and so
is each key; a missing count keeps its default.

```yaml
lab:
  authoritative: []
  mutation:
    run_on: every_push
    mutants_per_changed_line: all
    arid: []
  check_prefix: lab
  retry:
    lost: 1
    failed: 0
```

| Key | Default | Allowed | Effect |
|---|---|---|---|
| `lost` | `1` | An integer, `0` or more | Reruns `decide` allows after an expired lease or a crashed worker; `0` makes the first loss final, which leaves the grade neutral |
| `failed` | `0` | An integer, `0` or more | Reruns `decide` allows after a test failure, a static gate failure, a survived mutant or an unknown outcome; above `0` it reruns graded failures |

The scheduler reads the counts from the repository's dev `delivery.yaml` when it starts; see
[What reaches the policy](#what-reaches-the-policy).

`scripts.ci_lab.delivery.lab(root)` validates the block with the rest of `lab` and raises
`delivery.DeliveryError` naming the path:

| `retry` value | Error |
|---|---|
| `{lost: -1}` | `delivery.yaml lab.retry.lost: -1 is less than the minimum of 0` |
| `{lost: 1.5}` | `delivery.yaml lab.retry.lost: 1.5 is not of type 'integer'` |
| `{lost: one}` | `delivery.yaml lab.retry.lost: 'one' is not of type 'integer'` |
| `{lost: true}` | `delivery.yaml lab.retry.lost: True is not of type 'integer'` |
| `{extra: 1}` | `delivery.yaml lab.retry: Additional properties are not allowed ('extra' was unexpected)` |
| `[]` | `delivery.yaml lab.retry: [] is not of type 'object'` |

`policy(lab)` turns a validated block into a `retry.Policy`:

```python
from pathlib import Path

from scripts.ci_lab import delivery, retry

rules = retry.policy(delivery.lab(Path(".")))
result = retry.UnitResult(outcome="crash", attempts=0)

if retry.decide(result, rules) == "retry":
    print("run the unit again with attempts", result.attempts + 1)
elif retry.red(result):
    print("grade the unit red")
```

Pass `policy` only a block `delivery.lab` returned. It does not validate: an unknown key raises
`TypeError: Policy.__init__() got an unexpected keyword argument`, and a negative count passes
through.

### The flake rule

The one rerun of a failed test lives in the run tests engine, not in this policy.
`scripts.ci_lab.run_tests.run` runs a failed batch a second time on identical inputs inside the same
unit run:

- A pass on the second attempt is `passed` with `flaky` set, and writes one flake ledger row per
  test the first attempt's `flakes.jsonl` names. When that file names none, it writes one row per
  test in the batch with the error `pytest exited with code <code>`.
- A second failure is `failed` and final, so the store keeps the negative verdict.

`lab.retry.failed` does not control that rerun. `run_tests.Verdict.attempts` counts attempts inside
the run, `1` or `2`, while `UnitResult.attempts` counts reruns of the unit; with the default
`failed: 0` every failure is final whichever number is passed. A failure that stays red after the in run
retry and then passes on a rerun `lab.retry.failed` allows is flaky too; see
[A pass on a scheduler rerun](#a-pass-on-a-scheduler-rerun).

### A pass on a scheduler rerun

With `lab.retry.failed` above `0` the scheduler also reruns a failed unit as the same job. Before a
failed test unit goes back to pending, the scheduler stores that run's flake rows in
`lab/uploads/<job>/failed.jsonl`, in place of any rows an earlier failed run kept: one row per batch
test with the error `lab attempt <n> failed`, because the report of a red run names no failing test
and the rerun's worker replaces the job's `report.json`. The job is runnable again only once the rows
are stored: a write the store refuses, or a scheduler that stops in between, leaves the failed job for
the next pass, which stores the rows again. A move the queue refuses removes them.

- A pass on the rerun is stored with `flaky` set, and the unit's flakes object gets the kept rows
  with `outcome` `flaky`, `run` the unit key, and `attempts` and `run_attempt` the number of runs. A
  rerun report that carries flake rows of its own, from the in run retry, writes those rows instead.
- A rerun that fails again is final and red, and writes no flake rows.
- A lease that runs out, or a worker that crashes, keeps no rows of its own: a pass after a lost
  lease or a crash is flaky only when an earlier run of the job failed, and then writes that failed
  run's rows.
- A job that ran again removes its kept rows when it ends with a result, and the scheduler removes
  them for every pending test job that ran again when it drops the jobs of a head, for a newer head
  or a retired grade, so a fresh job under the same `<head>:<kind>:<key>` id never reads them.

Static gate and mutant units keep no rows: a pass on their rerun is stored as a plain pass.

### Export the lab flake rows

The scheduler stores the flake rows of a passed flaky unit once, in `lab/flakes/<kind>/<digest>.jsonl`.
Each row is a flake ledger line whose `run` is the unit key. `agentihooks ci lab flakes` copies the
rows of every such object written within a window into one file that `tests.flake_budget` reads:

```bash
agentihooks ci lab flakes \
  --out reports/lab \
  --hours 168
```

| Setting | Default | What it sets |
|---|---|---|
| `--out FOLDER` | required | The folder that receives `lab-flakes.jsonl`, created when missing |
| `--hours N` | `168` | The window: objects written in the last N hours, 1 to 168, at most the seven days the flake budget keeps |
| `--objects ROOT` | the lab object store | A local objects folder to read instead of the object store |
| `CI_LAB_MINIO_ENDPOINT`, `CI_LAB_MINIO_BUCKET`, `CI_LAB_MINIO_ACCESS_KEY`, `CI_LAB_MINIO_SECRET_KEY` | none | The object store it lists and reads without `--objects`; a read only key is enough |

No CI job runs this export; the gate run's `flake-budget` job counts GitHub Actions flakes only. The swarm tick reads the
same week of rows from `POST /flakes` on the [control port](#control-routes) and counts them in the
[flake budget it acts on](ci-result-cache.md#slice-3-as-delivered), so no object store key leaves the lab.

The rows land in path order, unchanged. On success the command prints the file path and exits 0;
an empty store writes an empty file, which the budget still reads. A missing setting, an object
store error, a listing longer than the store backend's page cap or an `--objects` path that is not a
folder prints one `ci lab flakes: <reason>` line on standard error, writes no file and exits 1.

The budget counts a test once per run, and a lab row's run is its unit key, so a cached flaky unit
that every gate run rereads counts once however many exports carry it. The command refuses `--hours`
outside 1 to 168 and exits 2, so a row leaves the export before its history line expires.

### What reaches the policy

Each scheduler pass applies the counts on two paths:

| Event | What the scheduler does |
|---|---|
| A lease expires | `queue.Queue.reap` moves the job back to pending with one more `attempts` while `attempts` is below `lab.retry.lost`, its hash kept with no expiry, else sets its state and outcome to `lost`, its hash and its head's done set expiring after the retention |
| A worker completes a lease | `decide` reads the job's outcome and `attempts`; on `retry`, `queue.Queue.retry` moves the job back to pending with one more `attempts` and the unit stays open, else the outcome is final |
| A unit's executor raises | The unit stops heartbeating and its lease is never completed, so it reaches the scheduler as an expired lease. The worker prints `ci-lab worker: unit <job> crashed: <repr of the error>` to standard error on its next lease cycle, followed by the error's traceback, whose last line names the path a missing file error could not open |

A worker that completes a lease with `crash` therefore runs once more under the default
`lost: 1`, and a second `crash` is final and leaves the grade neutral. `tests/ci_lab/test_retry.py`
covers the decision table, and the `lab-scheduler-test-units` feature tests cover the scheduler's
retry path.

`queue.Queue.retry` moves only a job whose state is `done`: it adds one to `attempts`, clears the
job's worker and outcome and adds it back to the pending set under the same job id with a new
sequence number at the back of the class it was enqueued under, while `queue.Queue.reap` puts an
expired lease's job at the front, and removes the expiry its finish set, so a job running again never expires mid run; a job in
any other state is left as it is and the call returns `False`. A job
reaping marked `lost` never reaches it, since reaping marks a job `lost` only once its `attempts`
reached `lab.retry.lost`, where `decide` is `final`.

An attempt that is run again leaves no trace in the verdict store: the scheduler stores a verdict,
report and log only for the final attempt, and only when that attempt is graded and uploaded a
report. Each finished attempt with an uploaded report is still counted once in the unit metrics of
its class, because `queue.Queue.tally` marks the attempt by its
`attempts` number. With `retry: {failed: 1}`, a unit that fails and then passes stores one passing
verdict, and both attempts count when both uploaded a report.

A passed unit is counted on one thread beside the pass (`beside.Beside`), since one count took 0.4 to 0.7 seconds of a
live pass; any other unit, and every unit while 300 counts wait (`beside.WAITING`), is counted in the pass. So the
gauges of the last finished attempt may show a passed unit that ended before a failed one. A count that fails beside
the pass is logged as `lab unit <job> is not counted`. These figures live in the scheduler's memory: a restart also
loses the counts that still wait, at most 300, about three and a half minutes of counts at 0.7 seconds each. It loses
no grade, and no unit is counted twice.

### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| A failed test, gate or mutant is never rerun | `failed` defaults to `0`: a graded failure is final | Read `lab.retry.failed` in `delivery.yaml`; the flake rule reruns a failed test batch once on its own |
| A lost unit ends without a verdict after one rerun | `lost` defaults to `1`, so the second loss is final | Read `lab.retry.lost`; search the worker's standard error for `crashed` |
| A lab check concluded `neutral` | A unit of the gate ended without a verdict: its lease expired past `lab.retry.lost`, its worker reported `crash` or `cannot_run`, or its job vanished | Read the check summary for the lost unit keys; grade them again with `agentihooks ci lab rerequest` on the check run url; search the worker's standard error for `crashed` |
| An expired lease stays leased and is never rerun | No scheduler pass ran since it expired, or the scheduler restarts more often than every 120 seconds, and each start holds reaping that long | Check the scheduler service is running and its pod's restart count; each pass after the first 120 seconds reaps expired leases |
| An outcome that should retry is final | The outcome text is not exactly `lost` or `crash`, so it counts as a failure | Compare the outcome the worker sent with the strings `lost` and `crash` |
| `DeliveryError` naming `lab.retry` | A count is negative, not an integer, a boolean, or the block holds another key or is not a mapping | Match the message to the error table in [Configure the counts](#configure-the-counts) |
| `TypeError` from `retry.policy` | The block was not validated and holds an unknown key | Read the block with `delivery.lab(root)` first |
| Changing `lab.retry` leaves reruns unchanged | The scheduler reads the counts only when it starts | Restart the scheduler service after the change reaches dev |
| The scheduler exits at start with a `jsonschema.ValidationError`, such as `-1 is less than the minimum of 0` | Dev's `delivery.yaml` breaks its schema; `build` reads the counts through `MirrorExpander.retries`, which validates the whole document before any listener binds | Run `delivery.lab` in a checkout of dev, as in [Configure the entry limit](#configure-the-entry-limit), and fix the file by pull request |
| A unit ran twice but the store holds one verdict | The first attempt was run again, so only the final attempt's verdict is stored | Expected; the unit metrics count each attempt that uploaded a report |

## Red merge group culprit

`scripts.ci_lab.culprit` names what made a red merge group red. It reads the lab's verdict of each
entry graded alone against `dev`, in queue order, and names either one culprit or an interaction
of entries that are red only together. It renders the comment the lab posts on each pull request it
names, posts it and removes one entry from the merge queue through the GitHub App, and tells the hub
first, so the hub's `merge.dequeued` event of that pull request carries `culprit`.

The module is a library with no live caller. Nothing in the scheduler, the hub or the workflows
calls it, so no red group gets a comment or a removal from it on `dev` today, and no code on `dev`
builds its inputs. A caller must supply a cached verdict of each merge group entry graded alone
against `dev` and the pull request url of each entry. Dev's `delivery.yaml` also lists no
`lab.queue.authoritative` gate, so a merge group grade posts no `lab/<gate>` check run (see
[Skipped checks for authoritative gates](#skipped-checks-for-authoritative-gates)). Wiring the
comment and the dequeue into the queue path is the successor task.

### Name the culprit

The caller passes three things:

| Argument | Type | Meaning |
|---|---|---|
| `verdicts` | any object with `get(kind, key)` returning a `Verdict` or `None`, such as the [verdict store](#verdict-store) | The lab's verdict cache; `None` is a miss |
| `group` | `str` | The merge group head, quoted in the comment and the event |
| `entries` | sequence of `culprit.Entry(url, units)` | One entry per pull request in queue order: its url and the units its change runs, graded alone against `dev` |

`alone(verdicts, entry)` reads the cached verdict of every unit of the entry:

| Cached verdicts of the entry's units | `alone` returns |
|---|---|
| Any one failed, whatever the others hold, misses included | `False`: red alone |
| None failed and at least one misses | `None`: unknown |
| Every one passed, or the entry has no units | `True`: green alone |

`name(verdicts, group, entries)` walks the entries in queue order and stops at the first entry that
decides the group:

| What the walk finds | `name` returns | Entry that leaves the queue |
|---|---|---|
| An entry red alone, with every entry ahead of it green alone | `Finding("culprit", group, (url,))` | That entry |
| An entry whose verdict is unknown, before any red entry | `None`: undecided | none |
| Every entry green alone, two or more entries | `Finding("interaction", group, urls)` with every url in queue order | The last entry |
| One entry green alone, or no entries | `None` | none |

The walk never reads the entries behind the culprit, so a miss behind it does not hold the finding.
A miss ahead of it stops the walk: the lab names nothing rather than blame a later entry it has not
graded. `Finding.removed` is the entry that leaves the queue, the last url of the finding.
`culprit.CULPRIT` and `culprit.INTERACTION` hold the two kinds. An interaction here is a group red
only together; [`scripts.ci_lab.interaction`](#test-units), which picks the test units a merge
group head must run, or the whole suite, is a different module.

```python
>>> from scripts.ci_lab import culprit
>>> from scripts.ci_lab.store import Verdict
>>> from scripts.ci_lab.units import Unit
>>> class Cache:
...     def __init__(self, passed):
...         self.passed = passed
...     def get(self, kind, key):
...         known = self.passed.get(key)
...         return None if known is None else Verdict(kind, key, known, False, 1.0)
...
>>> first = culprit.Entry("https://github.com/example/repo/pull/7", (Unit("tests", "one", ()),))
>>> second = culprit.Entry("https://github.com/example/repo/pull/8", (Unit("tests", "two", ()),))
>>> culprit.name(Cache({"one": True, "two": False}), "c0ffee", (first, second))
Finding(kind='culprit', group='c0ffee', urls=('https://github.com/example/repo/pull/8',))
>>> both = culprit.name(Cache({"one": True, "two": True}), "c0ffee", (first, second))
>>> both.kind, both.removed
('interaction', 'https://github.com/example/repo/pull/8')
>>> print(culprit.name(Cache({"two": False}), "c0ffee", (first, second)))
None
```

### The comment

`body(finding, details)` returns the comment the lab posts on every pull request a finding names.
`details` is free text the caller appends, such as a link to the grade. For a culprit:

```text
The lab graded the merge group at <group> red. Graded alone against dev from the lab's cache, <url> is red, so it is the culprit. The lab is removing <url> from the merge queue so the queue re-forms without it.

Details: <details>
```

For an interaction, with every named url joined by a comma:

```text
The lab graded the merge group at <group> red. Every entry is green alone against dev from the lab's cache, so the group is red only together: an interaction of <url>, <url>, <url>. The lab is removing <last url> from the merge queue so the queue re-forms without it.

Details: <details>
```

### Post and dequeue through the GitHub App

`Culprits(repo, auth=None)` comments on and dequeues pull requests of one repository, given as
`owner/name`. Without `auth` it mints installation tokens through `GitHubAppAuth`, which reads
`GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID` and `GITHUB_APP_PRIVATE_KEY`. Each token is asked for
that one repository with `culprit.PERMISSIONS`, `contents: write` and `pull_requests: write`. A
granted token is refused when it covers any repository set but that one repository, or carries
`contents` or `pull_requests` at another level or not at all; other permissions on the token are not
checked, so a token that also carries them is accepted. Any object with a
`get_token()` method that returns a token can stand in as `auth`. The worker contract refuses every
`GITHUB_APP_` variable (see [Entry points](#entry-points)), so a caller runs where the App variables
are set, such as the scheduler, which already posts check runs through the App.

Every request is a POST to `https://api.github.com` with `Authorization: Bearer <token>`, the token
`auth.get_token()` returns on that request, plus `Accept: application/vnd.github+json` and
`X-GitHub-Api-Version: 2022-11-28`, and a 30 second timeout. `GitHubAppAuth` reuses one
installation token until five minutes before it expires.

| Call | Requests | Accepted | Returns |
|---|---|---|---|
| `comment(url, text)` | `repos/<repo>/issues/<number>/comments` with `{"body": text}`, the number taken from the end of `url` | 201 | The comment's `html_url` |
| `dequeue(url)` | `graphql` with `culprit.NODE` and `{"url": url}` to read the pull request's node id, then `graphql` with `culprit.DEQUEUE` and `{"id": <node id>}` | 200 with no `errors` | nothing |

```graphql
query($url: URI!) { resource(url: $url) { ... on PullRequest { id } } }
mutation($id: ID!) { dequeuePullRequest(input: {id: $id}) { mergeQueueEntry { id } } }
```

A refused request raises `scripts.ci_lab.checks.PostRefused`, and nothing retries it:

| Message | When |
|---|---|
| `POST repos/<repo>/issues/<number>/comments answered <status>` | The comment request answered anything but 201 |
| `POST graphql answered <status>` | A GraphQL request answered anything but 200 |
| `POST graphql answered errors: <message>; <message>` | GitHub answered 200 with an `errors` list, such as for a pull request that is not queued |
| `GitHub has no pull request at <url>` | The node lookup found nothing at the url, or something other than a pull request; no dequeue is sent |

A token `GitHubAppAuth` cannot get raises `GitAuthRefused` instead, with the message
`GitHub App cannot supply scoped contents write and pull_requests write credentials: <answer>`.
The answer is `GitHub answered <status>` when the token request answers anything but 201, and
`GitHub answered 201 with a token outside that scope` when the granted token covers another
repository set or carries `contents` or `pull_requests` at another level or not at all. A missing
`GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID` or `GITHUB_APP_PRIVATE_KEY` raises `KeyError` naming
it when `Culprits(repo)` is built without `auth`.

### The dequeued event carries the culprit

`observation(finding, comments)` returns the hub observation that `finding.removed` left the queue:
`Observation(finding.removed, queued=False, culprit=...)`. `Pulls.observe` compares it with the
hub's record of that pull request. When a swarm tracks the pull request and the hub has neither
recorded it merged or closed nor already recorded it out of the queue, the hub publishes
`merge.dequeued` on `swarm.<swarm>.merge.dequeued` for every swarm that tracks it, and the event
data carries `culprit`:

```json
{
  "url": "https://github.com/example/repo/pull/8",
  "state": "open",
  "head": "<head sha>",
  "queued": false,
  "culprit": {
    "kind": "interaction",
    "group": "<merge group head>",
    "urls": ["https://github.com/example/repo/pull/7", "https://github.com/example/repo/pull/8"],
    "comments": [
      "https://github.com/example/repo/pull/7#issuecomment-10",
      "https://github.com/example/repo/pull/8#issuecomment-11"
    ]
  }
}
```

| `culprit` field | Value |
|---|---|
| `kind` | `culprit` or `interaction` |
| `group` | The merge group head the caller passed |
| `urls` | Every pull request the finding names, in queue order; the last one left the queue |
| `comments` | The `html_url` of each comment `remove` posted, in the order of `urls` |

A dequeue the hub learns from its GitHub poll or a webhook carries no `culprit` key, only `url`,
`state`, `head` and `queued`. After the culprit observation the hub already records the pull
request as not queued, so a later poll that reads it out of the queue publishes nothing. A second
`merge.dequeued` event of the same removal can still follow: `Pulls.poll` reads GitHub and then
calls `observe`, which publishes a queue event whenever the read `queued` differs from the hub's
record of an open pull request, with no check that the read is newer than the record. A poll that
read the pull request as queued before GitHub removed it, and lands after the culprit observation,
records it as queued again and publishes `merge.queued`; the next poll that reads it out of the
queue then publishes a second `merge.dequeued`, without `culprit`. A late `enqueued` webhook
delivery does the same. The `wait-ends-dequeued` reactor re-checks merge waits on either
`merge.dequeued` event, the one with `culprit` or a polled one, the same way and reads no `culprit`.

### Remove a named entry

`remove(finding, details, culprits, pulls)` runs the three steps in this order and returns the
comment urls:

1. Posts `body(finding, details)` on every url of the finding, in queue order.
2. Publishes `observation(finding, comments)` through `pulls.observe`.
3. Dequeues `finding.removed`.

The hub hears of the removal before GitHub does, which is how the event carries `culprit`. A
refused comment raises before the event and the dequeue; comments already posted stay. A refused
dequeue raises after the event: the hub then records the pull request as not queued while GitHub
still queues it, and the next hub poll that sees it queued publishes `merge.queued`.

```python
from scripts.ci_lab import culprit

finding = culprit.name(store, group_head, entries)
if finding is not None:
    comments = culprit.remove(finding, grade_url, culprit.Culprits("example/repo"), pulls)
```

Here `store` is the lab verdict store, `entries` the group's entries in queue order, `grade_url` the
details link and `pulls` the hub's `scripts.hub.pulls.Pulls`. An undecided group returns `None` and
posts nothing.

### Guard tests

`tests/ci_lab/test_culprit.py` holds the behaviour under feature `lab-red-group-culprit` in
`feature-map.json`:

| Behaviour | Tests |
|---|---|
| Naming | `test_the_first_entry_red_alone_is_the_culprit`, `test_an_entry_is_red_alone_when_any_unit_fails_while_another_misses_the_cache`, `test_a_red_group_green_entry_by_entry_is_an_interaction_naming_both`, `test_an_entry_with_no_units_to_grade_is_green_alone`, `test_a_miss_ahead_of_the_first_red_entry_leaves_the_group_undecided`, `test_a_miss_behind_the_culprit_does_not_hold_the_finding`, `test_a_group_of_fewer_than_two_entries_green_alone_names_nothing` |
| Comment text | `test_the_culprit_comment_names_the_group_and_that_it_leaves_the_queue`, `test_the_interaction_comment_names_every_entry_and_the_one_that_leaves` |
| App token and requests | `test_the_culprit_token_carries_only_pull_requests_and_contents_write`, `test_a_culprit_token_granted_on_another_repository_set_is_refused`, `test_a_culprit_token_with_contents_or_pull_requests_not_at_write_is_refused`, `test_a_culprit_token_carrying_other_permissions_as_well_is_accepted`, `test_comment_posts_the_body_on_the_pull_request_and_returns_its_url`, `test_a_refused_comment_raises_naming_the_request`, `test_dequeue_removes_the_pull_request_by_its_node_id`, `test_a_graphql_error_refuses_the_dequeue`, `test_a_url_that_names_no_pull_request_refuses_the_dequeue`, `test_a_refused_graphql_answer_raises_naming_its_status` |
| Hub event and order | `test_the_dequeue_event_of_the_removed_entry_carries_its_culprit`, `test_a_dequeue_seen_on_github_carries_no_culprit`, `test_remove_comments_on_each_named_entry_then_announces_and_dequeues_the_removed_one`, `test_remove_announces_the_culprit_before_the_dequeue_is_sent` |

### Limitations

- No live caller: the lab posts no culprit comment and removes no entry until the successor task
  wires `remove` into the queue path.
- `comment` takes the pull request number from the end of the url and posts in the repository
  `Culprits` was built for, without checking the url's owner and name, so pass urls of that
  repository only. `dequeue` resolves the url itself.
- Nothing retries: a rate limit answer raises `PostRefused` like any other status.
- The hub publishes only for a pull request a swarm tracks; for any other url `remove` still comments
  and dequeues, and no event is published.
- An undecided group, a single green entry or an empty group names nothing; the caller decides what
  to do with such a group.
- A failed dequeue undoes nothing: when the node lookup or the dequeue raises `PostRefused`,
  `remove` has already posted the comment on every named url and announced the removal to the hub.
  Delete each stray comment by hand.

### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| `name` returns `None` for a red group | An entry misses a unit verdict before any entry red alone, or the group has fewer than two entries and none is red alone | Read each unit's verdict with the store's `get(kind, key)`, in queue order |
| The interaction removes an entry that looks innocent | An interaction always removes the last entry of the group | Expected; the comment on every named pull request says which one leaves |
| `PostRefused: GitHub has no pull request at <url>` | The url names an issue, a deleted pull request or a mistyped path; `remove` has already posted the comment on every named url and announced the removal before the dequeue lookup fails | Open the url; it must end in `/pull/<number>`. Delete the stray comment, which sits on whatever issue or pull request carries that number |
| `PostRefused: POST graphql answered errors: ...` naming a queue error | The pull request already left the queue or GitHub refused the removal | The pull request's merge queue state on GitHub |
| `GitAuthRefused` naming `contents write and pull_requests write` | GitHub refused the token request, or granted a token that covers another repository set or carries `contents` or `pull_requests` at another level or not at all; other permissions on the token are not checked | The installation's permissions and repositories |
| `KeyError: 'GITHUB_APP_ID'`, or the installation id or private key variable, when `Culprits` is built | A `GITHUB_APP_` variable is not set where the caller runs | The three `GITHUB_APP_` variables are set in the caller's environment |
| A `merge.dequeued` event has no `culprit` | The hub learned the dequeue from its GitHub poll or a webhook, not from `remove` | Whether `remove` ran for that pull request; nothing calls it on `dev` yet |
| `remove` raised but `merge.dequeued` with `culprit` was published | The dequeue was refused after the announcement | The pull request is still queued on GitHub; the next hub poll publishes `merge.queued` |

## Shadow comparison

`scripts.ci_lab.shadow` compares the lab's shadow verdicts with GitHub Actions, one row per gate
and head. `Shadow.observe(payload)` takes each `check_run.completed` delivery: a check run from the
`github-actions` app gives the Actions verdict of the gate its job name maps to, and a
`lab-shadow/<gate>` check run from the lab's own GitHub App gives the lab verdict and the grader
revision its summary names. `Sources(static, lab_app)` names that App's slug; a `lab-shadow/` run
from any other app, a workflow token included, is ignored. The scheduler feeds it the completed
checks of its repository one at a time once `AGENTIHOOKS_LAB_APP` names the lab App.

### Gates

| Check run name | Gate |
|---|---|
| `unit*`, such as `unit-selected (3.12, 1)` | `tests` |
| `mutation*`, such as `mutation-stats` | `mutation` |
| A static job, such as `lint`, `type-gate (3.12)` or `semgrep / scan` | its gate id: `lint`, `type-gate`, `semgrep/scan` |
| A static step on the lab side, such as `lab-shadow/lint/lint-check` | the gate id of its job, `lint` |
| Anything else | listed in `agentihooks-ci:shadow-unmapped` |

The matrix suffix in parentheses and the ` / ` of a reusable workflow job drop before the match;
`static_jobs(root)` returns the static gate ids discovered from the workflow tree. A success is a
pass, a failure or a timeout is a fail, and every other conclusion carries no verdict, so a
cancelled or skipped rerun leaves the earlier verdict of its check run in place. Each side folds
its check runs: a gate fails on a head when any of its check runs failed, and a rerun with a
verdict replaces the run it repeats. A row is recorded on every delivery once both sides hold a
verdict, so a head whose shards land one by one can turn into a mismatch and back; the counter
counts each turn into a mismatch, and the report reads the row as it stands.

### Rows

Once a gate and head hold both verdicts, `Shadow.record(head, gate, lab_verdict, actions_verdict,
grader)` writes:

| Where | What |
|---|---|
| The lab's records, `agentihooks-ci:shadow:<gate>:<head>` | A hash with one `lab:<check run>` or `github-actions:<check run>` field per check run, and `head`, `gate`, `grader`, `lab_verdict`, `actions_verdict`, `mismatch` (`0` or `1`) |
| `lab/shadow/<gate>/<head>/<lab>-<actions>.json` | The row, written once per verdict pair |
| ClickHouse `swarm.lab_shadow` | One row per gate, head and verdict pair. The scheduler's root filesystem is read only, so `scripts.ci_lab.memory_sink` keeps the rows in memory under their event ids, at most ten thousand, and posts them every second in inserts of at most a thousand rows when `AGENTIHOOKS_METRICS_URL` and `AGENTIHOOKS_METRICS_USER` name the writer; a refused post keeps its rows for the next flush. An error a flush raises is logged with its traceback and stops the flushes until the scheduler restarts. Rows still waiting when the scheduler restarts are lost from ClickHouse only. Without the writer settings the rows are dropped |
| `ci_lab_verdict_mismatch_total{gate}` | Plus one each time a gate and head turn into a mismatch |

### Report

```bash
python -m scripts.ci_lab shadow report --since "$GRADER_REVISION" --repo .
```

Run it with the scheduler's environment. `--repo` defaults to the current directory, a git checkout
that holds the grader revisions. A `--since` revision that names no commit in `--repo` exits 2.
The report counts the rows whose grader revision is the given one or descends from it:

```text
since 5c6db6a99a1b
heads compared 2
gate lint compared 1 mismatches 1
gate tests compared 2 mismatches 0
unmapped docs
```

`shadow report --gate <gate>` is a different command: the acceptance rule report that a gate's
flip pull request pastes. It reads Actions jobs and `lab-shadow/<gate>` check runs from GitHub,
not these rows. See [CI lab shadow acceptance report](lab-shadow.md).

### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| A gate never appears in the report | Only one side has a verdict for it, or its check runs were skipped or cancelled | `HGETALL agentihooks-ci:shadow:<gate>:<head>` shows which side is missing |
| A job you expect to compare is listed unmapped | Its name matches no gate rule, or the static job is not in the workflow tree the recorder read | `python -m scripts.ci_lab.static_gates` lists the static jobs |
| A row is left out of a report since a revision | Its grader revision does not descend from that revision in `--repo`, or is not fetched there | `git merge-base --is-ancestor <since> <grader>` in that checkout |
| `the CI lab keeps its queue and grades in NATS: set AGENTIHOOKS_BUS=nats ...` | The command runs outside the scheduler's environment | Export `AGENTIHOOKS_BUS=nats`, `AGENTIHOOKS_BUS_URL` and the lab's NATS credentials |
| `error: --since <revision> names no commit in <repo>` | The revision is mistyped or not fetched into `--repo`, or `--repo` is no git checkout | `git -C <repo> rev-parse --git-dir` succeeds; `git -C <repo> fetch origin dev`, then `git -C <repo> cat-file -t <revision>` prints `commit` |
| Lab verdicts never land although `lab-shadow/` check runs exist | The runs come from an app other than `Sources.lab_app` | The check run's `app.slug` in the delivery |

## Unit sandbox

`scripts.ci_lab.sandbox.Sandbox` runs each lab unit. The static gate executor,
`scripts.ci_lab.run_static.run`, runs one gate step in it, and the run tests engine,
`scripts.ci_lab.run_tests.run`, runs each test batch in it. Every run gets:

- A private run folder under the sandbox root, made with `tempfile.mkdtemp`. It holds `home`,
  `tmp` and `runtime`, each mode `0700`, and the combined standard output and error in `log.txt`.
  The sandbox does not delete the folder; the caller removes it.
- An environment cleared with `env -i` and rebuilt from the caller's whitelist and the private
  variables. A private variable replaces a whitelisted variable of the same name.
- A port range from its `PortAllocator`, given back when the run ends.
- No network unless the caller passes `net=True`.
- Its own session. When the unit exits, cleanly, with a failure or at its timeout, the sandbox sends
  `SIGKILL` to the whole process group, so no child it left behind outlives the run. A timeout's
  outcome code is `None`.

| Variable | Value |
|---|---|
| `HOME` | `<run folder>/home` |
| `TMPDIR` | `<run folder>/tmp` |
| `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME` | `.config`, `.cache`, `.local/share` and `.local/state` under `HOME` |
| `XDG_RUNTIME_DIR` | `<run folder>/runtime` |
| `TZ`, `LANG`, `CI`, `PYTHONDONTWRITEBYTECODE` | `UTC`, `C.UTF-8`, `true`, `1` |
| `CI_LAB_PORT_FIRST`, `CI_LAB_PORT_LAST` | The first and last port of the unit's range |
| `CI_LAB_BASE` | Test batches only: the base commit the lease names, which the executor holds in the pod's store. Unset for a lease with no base. It is not part of the test unit's key |

The private folders are environment variables only. The host filesystem stays shared through the
root bind, and only the read only trees are protected.

### Read only trees

`Sandbox(..., readonly=(tree, ...))` takes the trees to protect. Pass absolute paths: `Sandbox`
does not check them, and no test covers a relative tree. Inside bubblewrap,
`scripts.ci_lab.sandbox.argv_for` binds each tree read only with `--ro-bind`, after the
`--dev-bind / /` root bind, so the read only bind covers the writable root at that path. Under a
read only tree a unit cannot create a file or rewrite one, and it cannot restore a write bit with
`chmod`. Each attempt fails with `EROFS`, which the shell prints as `Read-only file system`.
Every other path stays writable, including the unit's working folder.

For a static gate step with the grader tree at `/srv/ci-lab/grader` and the base tree at
`/srv/ci-lab/base`, the unit runs under:

```text
env -i <NAME=value ...> /usr/bin/bwrap --dev-bind / / \
  --ro-bind /srv/ci-lab/grader /srv/ci-lab/grader \
  --ro-bind /srv/ci-lab/base /srv/ci-lab/base \
  --unshare-net --die-with-parent -- \
  bash --noprofile --norc -eo pipefail -c '<the step run>'
```

The binds follow the order of `readonly`, and the static gate executor passes the grader tree
first. `--unshare-net` follows the binds when the unit has no network. A unit runs inside
bubblewrap whenever it needs network isolation or holds a read only tree:

| `net` | Read only trees | bubblewrap | Network inside the unit |
|---|---|---|---|
| `False` | none | required | none: only loopback in a new namespace |
| `False` | one or more | required | none |
| `True` | none | not used; the unit runs under `env -i` only | the host network |
| `True` | one or more | required | the host network |

When bubblewrap is required and `bwrap` is not on `PATH`, `Sandbox.run` raises `CannotRun`
before starting anything. `CannotRun` means the unit cannot run on this worker and its verdict is
red; `run_static.run` and `run_tests.run` do not catch it, so their caller records that red
verdict.

| Unit | `CannotRun` message |
|---|---|
| With read only trees, with or without network | `bwrap is not installed, so a unit with read only trees cannot run` |
| Without network and without read only trees | `bwrap is not installed, so a unit without network cannot run` |

### Which units get read only trees

| Runner | Runs from | Read only trees | Network |
|---|---|---|---|
| `run_static.run(gate, head_tree, base_tree, grader_tree, settings)` | The head tree | The grader tree and the base tree | Never |
| `run_tests.run(batch, tree, venv, slots, lab)` | The tree the batch runs from | That tree | `lab.net` |
| `python -m scripts.ci_lab.run_mutation REQUEST OUTPUT` | The grader tree; its pytest sessions run in the request's `tree` | The grader tree | Never |

`run_static.run` prepares the step the way the workflow runs it:

- `RUNNER_TEMP` is a fresh folder under `settings.root`. Its `grader` and `base` entries are
  symlinks to the real tree paths, and it holds the empty `GITHUB_STEP_SUMMARY` file.
- `GITHUB_WORKSPACE` and the working folder are the head tree. For a gate whose step passes
  `--baseline-commit` (`StaticGate.rewrites_tree`) that is a private writable tree of the head,
  cut for the lease's head and base and dropped when the gate ends: Semgrep resets its working
  tree to the baseline commit and back whenever the current scan has a finding, and the leased
  tree is sealed and read by every unit of the head at once.
- `PATH` is `settings.venv/bin`, then `/usr/local/bin`, where the worker image installs semgrep
  and helm, then `/bin:/usr/bin`. `RUFF_CACHE_DIR` is the `ruff` folder inside `RUNNER_TEMP`,
  since the worker seals the leased head tree and ruff would otherwise write `.ruff_cache` into
  it. `AGENTIHOOKS_TYPE_WORKERS` is `1`, so the type gate runs one basedpyright checker at a
  time: a worker's memory holds one beside its other units, and the lease grants a worker one
  static gate of the job `type-gate` at a time, whatever its free slots.
  `SEMGREP_ENABLE_VERSION_CHECK` is `0`: a unit has no network, and each request Semgrep makes for
  its newest version at the end of a scan would wait 96 seconds in retries.
  `settings.whitelist` and the step's own `env` values, with their `${{ }}` expressions read
  from `settings.context`, come after these and can replace them. Neither can replace
  `RUNNER_TEMP`, `GITHUB_WORKSPACE` or `GITHUB_STEP_SUMMARY`.

The bind applies to the real tree paths, so a write through `$RUNNER_TEMP/grader/...` or
`$RUNNER_TEMP/base/...` is refused as well. A gate step can therefore read the grader's scripts
and the base files but cannot rewrite the grader that grades it, or the base it compares against.
It can still write into the head tree, its step summary and its private folders.

Limitations:

- A test unit's sandbox binds only the tree its batch runs from. The open trees of other heads keep
  their write bits, so only the unit's own source is protected by the bind.
- A tested head holds two worktrees, sealed and open, of about 93 MiB each. The worker keeps up to 16
  trees, so eight tested heads stay cut, before it evicts idle ones.
- `RUNNER_TEMP` is writable, so a step can delete or replace its own `grader` or `base` symlink.
  That changes only what its own run reads; the trees stay unchanged.
- The worker service runs both runners through `scripts.ci_lab.executors` (see
  [Worker executors](#worker-executors)).

### Head venv builds

When a tree carries `scripts/packaging/brain.lock`, preparation first requires its sha256 to
match `/opt/ci-lab/brain-cache/lockfile.sha256`. A different lock raises `CannotRun` before any
build command: `the brain lock of <tree> is not held by this worker image`. The image must be
rebuilt for that lock before those units can run. Historical trees without this lock keep
their existing environment selection.

For a locked tree, `venvs.environment_key` appends the brain lock sha256 to the dependency
digest when naming the environment directory and build lock. The node package cache still
uses the original dependency digest; its warming protocol does not change. Baked reuse
requires both the dependency marker and the image brain cache marker to match.

After the project install, preparation installs the pinned brain archive with
`uv pip install --python <venv>/bin/python --offline --cache-dir <brain-cache-copy> --no-deps --require-hashes -r scripts/packaging/brain.lock`, run from the tree.
The image keeps the verified archive under its source hash and the wheel uv built from it in
`/opt/ci-lab/brain-cache`. Preparation copies this cache once per image warming under
`root/brain/uv-cache`, using the existing cache copy lock. Reusing an environment runs no
install and copies no cache. No unit downloads the archive or receives network access for it.

`venvs.venv_for(lockfile_digest, tree, root, build)` returns `(venv, built)`: the venv the unit
runs on and whether this call built it. It returns the baked image venv with `built` false when
its marker holds the digest. The executors pass the sha256 of the head's tracked
`.github/test-requirements.lock` (`venvs.LOCKFILE`) followed by its `.github/test-excludes.txt`
(`venvs.EXCLUDES`), the two files the install reads and the image hashes into that marker;
`uv.lock` is not tracked and is never read. Otherwise it builds `root/<digest>` once (`root` is
`Pod.venvs`, `/work/venvs` on the worker Deployment), under a lock per digest, by running uv
in a `Sandbox` from `build` (`venvs.Build`: ports, whitelist, time limit and node uv cache), and
only the call that ran the build returns `built` true. The executors pass `Pod.build`, the pod's
ports, whitelist, unit time limit and node uv cache, and count `built` in the unit report as a uv cache miss and a
reused venv as a hit (see [Metrics](#metrics)).

| Part | Value |
|---|---|
| Commands | the worker's `uv` with `venv --clear --python <worker python> root/<digest>`, then `pip install --python root/<digest>/bin/python --constraint <tree>/.github/test-requirements.lock --excludes <tree>/.github/test-excludes.txt -r <tree>/pyproject.toml --extra dev --extra all` |
| Runs from | the head tree, under `env -i`; with a node uv cache inside bubblewrap without network, otherwise with network and no bubblewrap |
| Environment | `build.whitelist`, `PATH` (the whitelist's, else `/bin:/usr/bin`) and the sandbox's private folders; with a node uv cache also `UV_CACHE_DIR=<copy>`, `UV_OFFLINE=1`, `UV_PYTHON_DOWNLOADS=never` and `UV_LINK_MODE=copy` |
| Run folder | one per command under `root/builds`, removed after the command ends with code 0 |

uv and every build hook it starts get no other worker variable in their environment. A build
that runs past the unit time limit or ends with a
nonzero code raises `CannotRun` naming its kept log and writes no marker, so the next call
builds again. A worker without `uv` on its `PATH` raises
`uv is not installed, so a venv cannot be built`. A build with a node uv cache runs inside
bubblewrap with no network, so it needs `bwrap` and reaches no address; a build without one runs
under `env -i` only and shares the worker's network. Either way uv and its build hooks run as the
worker's user and can read and write the host filesystem, `/proc`, the pod's trees and other venvs
included. When each uv command
ends, on success, failure or timeout, the sandbox sends `SIGKILL` to its process group, so a
background child a hook leaves in that group does not outlive the command.

#### Packages a test installs with pip

A unit has no network. The worker image therefore holds the packages that the parser and lint tool locks and
`cryptography` of the browser lock under `.github/ci-tools` pin, in `/opt/ci-tools-wheels`, and `/etc/pip.conf` in
the image sends pip there and to no index. A test that installs these packages passes as it does in GitHub, and pip
refuses any other package by name. A new version of one of these locks builds the image again; until a worker runs
that image, a head that raises such a pin is red in the tests that install it.

#### Packages only the base needs

A unit of the `test-count` job collects the base's tests beside the head's, on the venv of the head's lock.
When the two trees hold different locks, `venvs.lend_base` first installs each package the base's lock names
and the head's lock dropped, at the pin of the base and without its dependencies. It runs
`.github/scripts/base-only-deps.sh`, the script the GitHub jobs run, from the copy the worker image holds at
`/opt/ci-lab/base-only-deps.sh`, so a head cannot change what is installed. The install runs like a venv
build, from the base tree and from the node cache loaded for the base's lock when there is one.

The packages land in the folder `base-packages` of the unit's own view of the venv, removed with it. A start
file in the view adds that folder last to the import path of a Python process whose working folder is inside
the base tree. The head's collection starts in the head tree, so a head that still imports a package it
dropped stays red. A package the node cache lacks refuses the unit by name, and [the load that
follows](#the-lab-loads-the-packages-and-grades-the-head-again) asks for the base's lock too.
`tests/ci_lab/test_base_packages.py` covers this as `lab-count-base-only-packages`.

#### Offline builds from the node uv cache

A build whose lock the node loaded for a refused head runs from `heads/<digest>` of the node cache, any other from
the node cache itself (`uv_cache.lent_for`). The copy of the node cache leaves `heads` out, and the copy of a head's
cache is kept under `root/heads/uv-cache`, so neither displaces the other.

`uv_cache.cache_for(source, root)` copies the node cache to
`root/uv-cache/<sha256 of its warmed-lock marker>`: links and execute bits are kept, every file is
writable by the worker, and entries uv has not finished (`.tmp*`) are left out. The first build
after a warming makes the copy and later builds reuse it. Once the marker changes, the next build
makes a new copy and removes each older one no running build holds. A copy during which the marker
changed or a file could not be read is made once more, then fails. Copies count against the pod's
20 GiB `ephemeral-storage` limit, and the copy time is outside `Build.timeout`.

#### Worker build settings

The worker service fills `Pod.build` from constants in `scripts.ci_lab.executors`, the same
values its units run with:

| `Build` field | Value on the worker | Source |
|---|---|---|
| `whitelist` | `{"LANG": "C.UTF-8"}` and the worker's `PLAYWRIGHT_BROWSERS_PATH` when it is set | `executors.WHITELIST` and the worker environment, also every unit's whitelist |
| `ports` | ranges of 10 ports between 20000 and 29999 | `PortAllocator(FIRST_PORT, LAST_PORT, PORT_WIDTH)`, the one allocator the pod's units take their ranges from; each uv command holds one range while it runs |
| `timeout` | 1800 seconds for each of the two uv commands | `executors.UNIT_TIMEOUT_S`, which reads `worker.UNIT_TIMEOUT_SECONDS` |
| `node_cache` | `/cache/uv` | the worker's `UV_CACHE_DIR`; unset or empty, builds use the network |

The two commands of one build can therefore run for up to 3600 seconds before the unit's own run
starts. `executors.settings` reads the work paths from the [worker environment](#environment)
but passes the first three settings as constants, the browser path aside, so no other pod variable or chart value changes them;
changing one means changing `scripts.ci_lab.executors` and rolling a new worker image.

The build's environment is built in this order, each later entry replacing an earlier one of the
same name:

1. `PATH=/bin:/usr/bin` (`os.defpath`).
2. Every `Build.whitelist` entry, so a whitelisted `PATH` replaces the fallback.
3. The four uv variables above, when the build has a node uv cache.
4. The sandbox's private variables from the [Unit sandbox](#unit-sandbox) table: `HOME`,
   `TMPDIR`, the XDG folders, `TZ`, `LANG`, `CI`, `PYTHONDONTWRITEBYTECODE`,
   `CI_LAB_PORT_FIRST` and `CI_LAB_PORT_LAST`.

The worker's whitelist names `LANG`, which the private `LANG` sets to the same value, and the browser path, so on a
worker pod uv and its build hooks see exactly the private variables, the browser path, the uv variables and
`PATH=/bin:/usr/bin`. Without a node uv cache, `HOME` and `XDG_CACHE_HOME` inside the run folder make
uv's default cache private to each command and empty at its start. The worker finds `uv` with `shutil.which` on its own `PATH` before the
environment is cleared, and creates the venv on its own interpreter (`--python` with
`sys.executable`); a `PATH` in `Build.whitelist` changes only where build hooks look for other
executables.

#### Which venv a unit gets

Every unit kind selects its venv the same way before it runs: the `static` and `tests` executors
from the shared head tree, and `mutation`, for both `stats` and `mutant` units, from its private
trampolined copy of the head. Each calls
`venvs.venv_for(lockfile_digest(tree), tree, pod.venvs, pod.build)`, where
`executors.lockfile_digest(tree)` is the sha256 of the bytes of
`<tree>/.github/test-requirements.lock` followed by those of `<tree>/.github/test-excludes.txt`,
or of the lock alone when the tree has no excludes list:

| Case | Venv the unit runs on | uv cache lookup in the unit's report |
|---|---|---|
| The digest equals the text of `/opt/agentihooks-venv/lockfile.sha256` | The baked image venv `/opt/agentihooks-venv`, used as it is, without taking the build lock | hit |
| An earlier unit on this pod built the digest | `<CI_LAB_WORK_ROOT>/venvs/<digest>`, whose `lockfile.sha256` holds the digest | hit |
| Neither | `<CI_LAB_WORK_ROOT>/venvs/<digest>`, built by the two commands above, then marked with the digest | miss |
| The head has no `.github/test-requirements.lock` | None: `lockfile_digest` raises `FileNotFoundError` and the unit crashes before it runs | none, no report |

`<CI_LAB_WORK_ROOT>` is `/work` on the worker Deployment, so a pod keeps its built venvs at
`/work/venvs/<digest>`, the build lock of each digest at `/work/venvs/<digest>.lock` and the run
folders of builds in progress or kept after a failure under `/work/venvs/builds`. Units on the
same pod that need the same digest wait on that lock, and only the first one builds. `/work` is an
`emptyDir`: built venvs count against the pod's 20 GiB `ephemeral-storage` limit, nothing removes
the venv of a digest no head uses any more, and a new pod starts with none of them. The
[uv cache](ci-lab-node-cache.md) under `/cache/uv` is read only to the worker, so a build reads the
worker's copy of it under `/work/venvs/uv-cache`.

The image writes the marker when it bakes the venv. `docker/ci-lab/Dockerfile` installs the
project with `--constraint .github/test-requirements.lock --excludes .github/test-excludes.txt`
into `/opt/agentihooks-venv`, then runs
`cat .github/test-requirements.lock .github/test-excludes.txt | sha256sum | cut -d ' ' -f 1 > /opt/agentihooks-venv/lockfile.sha256`.
The `CI lab image` workflow runs `docker/ci-lab/smoke.sh <image> <digest>` with the same digest of
the two files it built from, and the smoke fails when the baked marker holds any other digest. A push to
`dev` that changes `.github/test-requirements.lock`, `.github/test-excludes.txt` or
`scripts/packaging/brain.lock` runs that
workflow and publishes a new image. The chart runs the digest in `worker.pinnedImage`, so worker pods
carry a venv baked from the new lock once the `lab` tag moves to that image, after
a green short set and at most once in three hours.
A head whose lock and excludes match the commit the image was built from therefore runs on the
baked venv, and any other pair costs one build per pod.

A change to `.github/test-constraints.txt` gives a head's units new keys but no new venv, because no lab
install reads that file: it shapes the lock when `.github/scripts/lock-test-deps.sh` writes it.
A change to `.github/test-excludes.txt` gives new keys and a new venv.

A change to `.github/test-requirements.lock` gives the head's units a new venv: the worker
computes a new digest and builds that venv on each pod that leases one of them. It also rekeys
the head's static, test, stats and mutant units. The scheduler keys the `toolchain.lockfile` input
of static and test units on the git blob id of the same file in `MirrorExpander.expand`, and the
`runtime` of stats units on the sha256 of its bytes through `stats_cache.runtime_digest`. Mutant
unit keys, built in `expand_mutation`, take that same sha256, so no verdict stored under the old
lock answers any of them. A head without the lock is still expanded, with an empty `lockfile` input
and a null stats and mutant `runtime`, and its units then crash on the worker as the last row above
shows.

Each test unit attempt runs on its own writable view of that venv. `run_tests._attempt` calls
`venvs.view(venv, folder)`, which builds `<attempt folder>/venv`, and removes it once the
attempt's sandbox run ends, so a retry builds a fresh one. The view holds real folders only on
the way to `bin` and each `lib/python*/site-packages` (`venvs.VIEWED`). Every other entry, and
every entry inside those folders, is a link that keeps the venv entry's own link text. The
attempt runs the view's `bin/python` with the view's `bin` first on `PATH`, then `/usr/local/bin`,
where the worker image installs `nats-server`, then `/bin:/usr/bin`, so Python reads the
view's `pyvenv.cfg` link and takes the view as `sys.prefix`. A new file a test writes directly into
`sysconfig.get_path("purelib")` or `bin`, such as the `.pth` file `tests/dep_inputs.py` writes
before it starts a child pytest, lands in the view: the shared venv, read only for the baked venv,
never sees it, and the retry does not either. A prefix with no `pyvenv.cfg`, such as a system
Python, still resolves its real prefix through the interpreter link and runs as before.
`venvs.grade` then takes the venv's own `hooks`, `scripts` and `profiles` out of the view and adds an
import finder, loaded by a `.pth` file, that looks them up in the graded tree after the import path,
as the editable install on GitHub Actions does. So a child process in another folder, or in a partial
copy of the project, imports the graded code and never the copy the worker image was built with. The finder answers
`hooks`, `scripts`, `profiles` and what lies directly under them, the names the editable install's own finder answers, so
a module missing from a nested package of a partial copy stays missing. A static
unit runs on such a view too, `venv` in the unit's own folder, which `venvs.graded` makes for the tree the unit grades and
removes when its gate ends, so a type checker that reads the view's `site-packages` finds no installed copy of
the project. Mutation units run on the shared venv unchanged. A write that opens an existing file, or creates
one inside a linked package folder, follows the link into the shared venv. `venvs.grade` writes each
console script whose shebang names the shared venv's python as a file of the view that names the
view's, so a command found by name runs the graded code too. The view costs one link per entry and
copies only those scripts: the worker image's bubblewrap, from the Ubuntu 24.04 packages, predates the
overlay options of bubblewrap 0.11.0, and a full copy of a venv costs gigabytes per attempt
against the pod's 20 GiB `ephemeral-storage` limit.

#### Verify the venv keying

From a checkout, print the digest a head's units select their venv by:

```bash
head=origin/dev
{ git show "$head:.github/test-requirements.lock"; git show "$head:.github/test-excludes.txt"; } | sha256sum | cut -d ' ' -f 1
```

Read the digest the running worker image baked, and the venvs that pod built:

```bash
pod=$(kubectl -n ci-lab get pods -l app.kubernetes.io/component=worker \
  -o jsonpath='{.items[0].metadata.name}')
kubectl -n ci-lab exec "$pod" -- cat /opt/agentihooks-venv/lockfile.sha256
kubectl -n ci-lab exec "$pod" -- sh -c 'ls /work/venvs; cat /work/venvs/*/lockfile.sha256'
```

When the first command and the baked marker print the same digest, the head's units run on the
baked venv and `/work/venvs` gains no folder for it. Otherwise the first unit of that head on the
pod builds `/work/venvs/<digest>`, and its marker prints the digest once the build ends.
`executors.settings` creates `/work/venvs` when the worker starts, so on a pod that has built no
venv `ls` prints nothing and `cat` fails with `No such file or directory` on the unmatched
pattern. The uv lookups reach the scheduler's counters, read as in
[Verify the running service](#verify-the-running-service):

```bash
curl -fsS http://lab:9108/metrics | grep -E '^ci_lab_cache_(hits|misses)_total\{cache="uv"\}'
```

Misses rise once per pod and lock while a new lock is first leased, and hits rise for every other
unit.

#### Build a venv from Python

The worker service builds venvs by itself; there is no separate build command. A library caller
builds or reuses one with the worker's own settings like this:

```python
from pathlib import Path

from scripts.ci_lab.executors import FIRST_PORT, LAST_PORT, PORT_WIDTH, UNIT_TIMEOUT_S, WHITELIST, lockfile_digest
from scripts.ci_lab.sandbox import PortAllocator
from scripts.ci_lab.venvs import Build, venv_for

head = Path("/srv/ci-lab/head")
root = Path("/srv/ci-lab/venvs")
build = Build(PortAllocator(FIRST_PORT, LAST_PORT, PORT_WIDTH), WHITELIST, UNIT_TIMEOUT_S)
digest = lockfile_digest(head)
print(venv_for(digest, head, root, build))
print(venv_for(digest, head, root, build))
```

On a host whose `/opt/agentihooks-venv/lockfile.sha256` holds another digest, the first call runs
both uv commands and the second reuses the marked venv:

```text
(PosixPath('/srv/ci-lab/venvs/<digest>'), True)
(PosixPath('/srv/ci-lab/venvs/<digest>'), False)
```

Run it with `python` from the root of an agentihooks checkout, on a venv that has the `dev` extra:
`scripts.ci_lab.sandbox` imports pytest through the mutation runner, so a venv without it fails
with `ModuleNotFoundError: No module named 'pytest'`. The baked `/opt/agentihooks-venv` of the
worker image has it. Requirements:

- `head` and `root` are absolute paths: each uv command runs from the head tree, so a relative
  path would resolve inside it. `venv_for` creates `root` when it is missing.
- The head tree holds `.github/test-requirements.lock`, `.github/test-excludes.txt` and a
  `pyproject.toml` with the `dev` and `all` extras.
- `uv` is on the caller's own `PATH`, and the package index the lock resolves from is reachable. To
  build offline instead, as the worker does, pass a warmed uv cache as `Build.node_cache` on a host
  with `bwrap`.

A digest that matches the baked marker returns `(PosixPath('/opt/agentihooks-venv'), False)` and
builds nothing. A second caller with the same digest waits on `root/<digest>.lock` while the first
builds, then returns `built` false. A library caller sets any whitelist it needs by passing its
own mapping as `Build.whitelist`; the worker service has no such setting. The marker records only
the digest, so changing `Build.whitelist` or `Build.timeout` neither rebuilds nor invalidates a
marked venv.

#### Build failures

Every failure raises `CannotRun` from `venv_for` and writes no marker:

| Message | Raised when | Left behind | Next call with the digest |
|---|---|---|---|
| `the brain lock of <tree> is not held by this worker image` | The tree's brain lock does not match the image cache marker | No build commands, environment or cache copy | Refuses until the worker image carries that lock |
| `uv is not installed, so a venv cannot be built` | `shutil.which` finds no `uv` on the caller's `PATH`, before any sandbox run | No run folder, log or venv; `venv_for` has already created `root` and `root/<digest>.lock` | Raises the same until `uv` is on that `PATH`; a `PATH` in `Build.whitelist` does not help |
| `uv venv for <tree> ended with code <n>; its log is <log>` | `uv venv` exits non zero | That command's run folder and `log.txt` under `root/builds` | Builds again from `uv venv --clear` |
| `uv pip install for <tree> ended with code <n>; its log is <log>` | `uv pip install` exits non zero: a package cannot be resolved, fetched or built, or a build hook fails | Only that command's run folder and log, since the `uv venv` folder was removed when it passed, and an unmarked venv | Builds again; `--clear` replaces the unmarked venv |
| `uv cache miss: the node uv cache <source> holds no warmed-lock marker, so node warming never finished` | The node cache is missing or its first warming has not succeeded | No copy and no venv | Builds once the [node cache](ci-lab-node-cache.md) is warm |
| `uv cache miss for <tree>: <packages>; its log is <log>` | The offline install needs packages the node cache does not hold | That command's run folder and log, and an unmarked venv | Raises the same until the node loaded the head's packages, or dev's lock carries them and the node warms again |
| `the node uv cache <source> could not be copied: <reason>` | Two copies in a row failed or were torn by a warming | No copy and no venv | Copies again |
| Either uv message with `code None` | The command ran past `Build.timeout` and the sandbox killed its process group | The run folder with the output written so far | Builds again |

On the worker, a kept log stays at `/work/venvs/builds/<run folder>/log.txt` until the container
restarts and the entry point empties `/work`. The executors do not catch `CannotRun`: the worker
prints `ci-lab worker: unit <job> crashed: CannotRun(...)` with its traceback, delivers nothing
and leaves the lease to reap, and the [retry policy](#retry-policy) requeues the unit once. The one
exception is `uv cache miss for <tree>`, which [refuses the head](#a-head-whose-packages-the-cache-lacks). Find
the failure and read its log, with `pod` set as in [Verify the venv keying](#verify-the-venv-keying):

```bash
kubectl -n ci-lab logs "$pod" | grep 'crashed: CannotRun'
kubectl -n ci-lab exec "$pod" -- sh -c 'tail -n 40 /work/venvs/builds/*/log.txt'
```

The `lab-venv-build-sandbox` feature tests in `tests/ci_lab/test_venvs.py` run a stand in `uv`
that starts a child process the way a build hook runs and record that child's whole environment.
They assert it equals the whitelist, the `PATH` fallback and the sandbox's private variables with
a host variable absent, for a whitelist with and without `PATH`. They also assert that a failed
build keeps its log, writes no marker and builds again on the next call, that a failed
`uv pip install` keeps only its own log, and that a command past its time limit raises with code
`None` and writes no marker. The `lab-venv-offline-cache` feature tests cover the copy and the
offline steps, and `tests/ci_lab/test_sandbox.py` runs real uv inside real bubblewrap against a warm
cache and one that lacks a package.

### Use it

Run one gate step of the grader's workflow over a head:

```python
import json
from pathlib import Path

from scripts import ci_wiring
from scripts.ci_lab import run_static, static_gates
from scripts.ci_lab.sandbox import PortAllocator

grader = Path("/srv/ci-lab/grader")
base = Path("/srv/ci-lab/base")
head = Path("/srv/ci-lab/head")

workflow = (grader / ".github/workflows/test.yml").read_text()
registry = json.loads((grader / ".github/input-keys.json").read_text())
gates = {gate.name: gate for gate in static_gates.discover(workflow, registry, ci_wiring.load(grader))}

settings = run_static.Settings(
    root=Path("/srv/ci-lab/runs"),
    venv=Path("/srv/ci-lab/venv"),
    ports=PortAllocator(first=20000, last=20999, width=100),
    whitelist={},
    timeout=600,
    context={"inputs.base": "origin/dev"},
)
result = run_static.run(gates["lint/lint-check"], head, base, grader, settings)
print(result.green, result.code, result.log, result.report)
```

`python -m scripts.ci_lab.static_gates --root /srv/ci-lab/grader` prints one JSON line per gate,
and its `name` field is the key above. Discover gates from the grader tree, never from the head.
Pass absolute paths for the trees, `settings.root` and `settings.venv`. Nothing checks them, and
the step runs from the head tree, so a relative `RUNNER_TEMP`, `GITHUB_WORKSPACE` or `PATH` entry
resolves against the head. The worker needs bubblewrap for every static gate run.

To run any other command with read only trees, build the sandbox directly:

```python
from pathlib import Path

from scripts.ci_lab.sandbox import PortAllocator, Sandbox

trees = (Path("/srv/ci-lab/grader"), Path("/srv/ci-lab/base"))
unit = Sandbox(
    root=Path("/srv/ci-lab/runs"),
    cwd=Path("/srv/ci-lab/head"),
    ports=PortAllocator(first=20000, last=20999, width=100),
    whitelist={"PATH": "/usr/bin:/bin"},
    readonly=trees,
)
outcome = unit.run(["bash", "-c", 'touch "$1/planted.txt"', "probe", str(trees[0])], timeout=60)
print(outcome.code, outcome.log.read_text())
```

That run exits non zero, and its log reads
`touch: cannot touch '/srv/ci-lab/grader/planted.txt': Read-only file system`.

### Verify

Check that bubblewrap can create user and network namespaces on the worker host:

```bash
bwrap --dev-bind / / --unshare-net true && echo isolates
```

Check that a read only bind refuses a write on that host:

```bash
probe="$HOME/ro-probe"
mkdir -p "$probe"
bwrap --dev-bind / / --ro-bind "$probe" "$probe" --unshare-net --die-with-parent -- \
  bash -c 'echo planted > "$1/planted.txt"' probe "$probe"
ls -A "$probe"
```

The `bwrap` command prints `Read-only file system` and exits 1, and `ls` prints nothing.

The daily `Lab sandbox` workflow proves the sandbox under real bubblewrap. It also runs when a person
or agent dispatches it, and fails when any of its tests fails or skips. See
[The job under real bubblewrap](#the-job-under-real-bubblewrap).
These tests prove the read only trees:

| Test | Proves |
|---|---|
| `test_run_tests.py::test_a_batch_runs_with_its_source_tree_bound_read_only` | The exact bubblewrap arguments of a test batch, with and without network |
| `test_run_tests.py::test_a_unit_edits_a_fixture_it_copied_from_an_open_tree_whose_source_refuses_every_write` | Under real bubblewrap, a fixture copied from an open tree is editable, while a new file, a rewrite and `chmod` in the source fail with `EROFS` |
| `test_run_static.py::test_the_step_runs_with_the_grader_and_base_trees_bound_read_only` | The exact bubblewrap arguments of a gate step: the root bind, the grader bind, the base bind, `--unshare-net`, `--die-with-parent` |
| `test_run_static.py::test_a_step_cannot_write_into_the_grader_or_base_tree` | Under real bubblewrap, a step's writes through `$RUNNER_TEMP/grader` and `$RUNNER_TEMP/base` are refused, both trees stay empty and its write into `$GITHUB_WORKSPACE` lands |
| `test_sandbox.py::test_a_unit_cannot_restore_write_bits_or_write_into_a_read_only_tree` | With and without network, `chmod`, a rewrite and a new file under each tree fail with `EROFS` |

In `feature-map.json`, `lab-static-read-only-trees` maps the bubblewrap arguments test of
`test_run_static.py`. `lab-sandbox-read-only-trees` maps the `test_sandbox.py` tests that check
the `--ro-bind` arguments and the `CannotRun` refusal without `bwrap`. The three write refusal tests
above carry no feature entry; the job that runs them unskipped is mapped as
`lab-sandbox-bwrap-pull-request-tier`, below.

### The job under real bubblewrap

The six tests that need real bubblewrap skip in the unit shards of the Tests workflow, which run
on self hosted runners where bubblewrap cannot isolate. Each one first probes
`bwrap --dev-bind / / --unshare-net true` and skips when `bwrap` is missing or the probe fails.
The `lab-sandbox` job of the `Lab sandbox` workflow (`.github/workflows/lab-sandbox.yml`) runs
them on a GitHub hosted runner, where a skip turns the job red:

| Test | Skip reason when bubblewrap cannot isolate |
|---|---|
| `test_sandbox.py::test_loopback_works_and_egress_is_refused_without_network` | `bubblewrap cannot create a network namespace on this runner` |
| `test_sandbox.py::test_a_unit_cannot_restore_write_bits_or_write_into_a_read_only_tree[False]` | `bubblewrap cannot create namespaces on this runner` |
| `test_sandbox.py::test_a_unit_cannot_restore_write_bits_or_write_into_a_read_only_tree[True]` | `bubblewrap cannot create namespaces on this runner` |
| `test_run_static.py::test_a_step_cannot_write_into_the_grader_or_base_tree` | `bubblewrap cannot create namespaces on this runner` |
| `test_run_tests.py::test_a_unit_edits_a_fixture_it_copied_from_an_open_tree_whose_source_refuses_every_write[False]` | `bubblewrap cannot create namespaces on this runner` |
| `test_run_tests.py::test_a_unit_edits_a_fixture_it_copied_from_an_open_tree_whose_source_refuses_every_write[True]` | `bubblewrap cannot create namespaces on this runner` |

The job runs every test of the three files, so the argument and refusal tests that need no real
bubblewrap run there too.

#### When the job runs

| Run | Tests |
|---|---|
| The schedule, once a day at 04:43 UTC | The newest `dev` head |
| A dispatch of the `Lab sandbox` workflow | The branch it is started on |

GitHub starts a schedule from `main`, so a change to the workflow counts once it is released. No
landing and no gate waits for the job. The swarm master hears of a scheduled run that failed, by name
and link; see [Promotion](promotion.md).

#### What the job does

The job runs on `ubuntu-latest` with a 10 minute timeout. It finished in under 40 seconds in the
green delivery run.

| Step | Does | Fails the job when |
|---|---|---|
| Checkout | Checks out `dev` on a schedule and `github.sha` on a dispatch, without persisted credentials | |
| Python and uv | Python 3.12, and uv `0.12.23` pinned by checksum with no cache | |
| `Let bubblewrap create user and network namespaces` | Installs `bubblewrap` with apt only when `bwrap` is not on `PATH`, runs `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`, then probes `bwrap --dev-bind / / --unshare-net true` | The install, the sysctl or the probe exits non zero |
| `Install dependencies` | `uv pip install --system` with `.github/test-requirements.lock` and `.github/test-excludes.txt`, through `.github/scripts/pypi-retry.sh`, which retries a package index outage until 150 seconds of backoff are spent, not counting the attempts, and installs again every package an attempt cut at its time limit wrote | The install still fails after its retries |
| `Run the lab sandbox tests under real bubblewrap` | `python -m pytest` over `tests/ci_lab/test_sandbox.py`, `tests/ci_lab/test_run_static.py` and `tests/ci_lab/test_run_tests.py` with `-n 0 -v -rs --tb=short`, its output copied to `$RUNNER_TEMP/lab-sandbox.log` | A test fails (exit 1), no test is collected (exit 5), or the log contains `SKIPPED` (exit 1) |

The apt install reads only the Ubuntu archive source list, `/etc/apt/sources.list.d/ubuntu.sources`,
or `/etc/apt/sources.list` when that file is absent. It passes `Dir::Etc::sourceparts=-`, so no
other source list on the image is read, and `Acquire::Retries=5`. A failed index refresh does not
stop the step: it prints the warning below and installs from the indexes that loaded. In the green
delivery run the hosted image already carried `bwrap`, so the install did not run.

```text
::warning::apt archive index refresh incomplete; installing bubblewrap from the indexes that loaded
```

`-n 0` runs the tests in one process without xdist workers, and `-rs` prints each skip with its
reason in the short summary. GitHub runs a `shell: bash` step as
`bash --noprofile --norc -eo pipefail`, so the pytest exit code survives the `tee`. A skip ends the
step with:

```text
::error::A lab sandbox test skipped, so bubblewrap did not isolate it on this runner.
```

#### What the gate reads

The Tests workflow's `writer-lock` job calls `writer-lock.yml`, and `Gate — Required` needs
`writer-lock`. It grades the `scenario` job; the lab sandbox tests are no part of it.

The Tests workflow skips its `writer-lock` job when `lab.authoritative` in `delivery.yaml` names
`writer-lock`, and `Gate — Required` then reads the `lab/writer-lock` check run in its place
(`.github/gate-wiring.json`). The list on `dev` names `lint`, `type-gate` and `test-count` and never
`writer-lock`, so Actions runs the job.

#### Runner class

`.github/runner-classes.json` lists `lab-sandbox.yml/lab-sandbox` as `hosted`, and the runner
routing tests keep the job in their `CLASSED` set of jobs that stay on GitHub hosted runners. The runner class check refuses any other `runs-on` for it:

```bash
python -m scripts.ci_runner_classes
```

It prints `Runner classes: <n> workflows, <m> jobs, 0 problems` when every job matches its class.
A `lab-sandbox` job routed to a self hosted runner label prints
`::error::lab-sandbox.yml/lab-sandbox: runs-on must be ubuntu-latest for a hosted job` and exits 1.

#### Change the job

`lab-sandbox.yml` is not a frozen gate file: change it with its guard tests in one landing. A new test
file goes into the run step, the argument check of
`test_the_lab_sandbox_run_fails_on_a_skipped_or_failed_test`, the parts the fresh session check
`lab-sandbox-daily` looks for, and the expected list of files a step reaches in
`tests/test_ci_pull_request_api.py::test_no_script_a_step_runs_calls_the_api`.

#### Change the writer lock workflow

The writer lock jobs run from the graded head, like every Tests job, so a head could otherwise edit or
drop them on itself. `tests/registry/FROZEN_GATES.json` holds
`.github/workflows/writer-lock.yml` with the blobs the base accepts (pull request
[#11870](https://github.com/the-cloud-clockwork/agentihooks/pull/11870), feature
`frozen-writer-lock-workflow`). The protected grader refuses a head that changes the workflow to
any other content:

```text
The head changes the frozen gate file .github/workflows/writer-lock.yml to content tests/registry/FROZEN_GATES.json on the base does not accept; announce its blob there by its own pull request first.
```

Only blobs listed after the base's own blob are accepted; when the base's blob is not listed, every
listed blob is. To roll the file back, announce the earlier bytes again with
`python -m scripts.ci_frozen announce`, which lists them last, then land them.

A change takes two landings on `dev` with a release between them:

1. Write the new workflow to a file and announce its exact bytes with
   `python -m scripts.ci_frozen announce .github/workflows/writer-lock.yml <file>`. It adds the blob to
   `tests/registry/FROZEN_GATES.json` and stores the content under `tests/registry/FROZEN_CANDIDATES`.
2. Land that alone. A release whose head changes the registry and the workflow together is refused with
   `The head changes tests/registry/FROZEN_GATES.json and the frozen gate file .github/workflows/writer-lock.yml together; land the registry by its own pull request first.`
3. After the release, put the announced bytes in place with
   `python -m scripts.ci_frozen land .github/workflows/writer-lock.yml <blob>` and land them with their
   guard tests.

#### Run it by hand

Dispatch the workflow on a branch and read the job:

```bash
gh workflow run lab-sandbox.yml --ref <branch>
gh run list --workflow lab-sandbox.yml --branch <branch> --limit 1 --json databaseId,status,conclusion
gh run view <run id> --json jobs --jq '.jobs[] | select(.name == "lab-sandbox") | {databaseId, conclusion}'
gh run view <run id> --job <job id> --log | grep -E 'PASSED|FAILED|SKIPPED|::error::|::warning::'
```

A green `lab-sandbox` job lists every test of the three files as `PASSED`; the first scheduled run,
[52101586788](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/52101586788), ran 107
with none skipped.

To show the job catches a weakened sandbox, commit the plant on a
`diffcheck/` branch and dispatch on it. With `--ro-bind` changed to `--bind` in
`scripts.ci_lab.sandbox.argv_for`:

```bash
git switch -c diffcheck/<name>
git commit -am "Plant a writable grader tree"
git push origin diffcheck/<name>
gh workflow run lab-sandbox.yml --ref diffcheck/<name>
```

The job is red. `test_a_unit_cannot_restore_write_bits_or_write_into_a_read_only_tree` fails on
both parameters because `chmod`, the rewrite and the new file land in both trees where `EROFS` was
expected, and `test_a_unit_with_read_only_trees_runs_inside_bwrap_with_each_tree_bound_read_only`
fails on both parameters because the arguments no longer carry `--ro-bind`. `run_static.run`
builds its unit through the same `argv_for`, so the job's `test_run_static.py` bind tests,
`test_the_step_runs_with_the_grader_and_base_trees_bound_read_only` and
`test_a_step_cannot_write_into_the_grader_or_base_tree`, see the writable binds as well. Delete the
branch after reading the run with `git push origin --delete diffcheck/<name>`.

#### Guard tests

`tests/test_ci_lab_sandbox_pr.py` holds the job's wiring. Its step tests map to the
`lab-sandbox-bwrap-pull-request-tier` entry of the feature map, its tests of when the job runs to
`lab-sandbox-daily`:

| Test | Proves |
|---|---|
| `test_the_lab_sandbox_tests_run_once_a_day_and_nothing_waits_for_them` | The workflow starts on its schedule and on a dispatch only, with read access to the contents |
| `test_the_daily_run_tests_dev_and_a_dispatch_its_own_commit` | The checkout takes `dev` on a schedule and the run's own commit on a dispatch, on a GitHub hosted runner |
| `test_the_job_fails_unless_bubblewrap_isolates_after_the_userns_restriction_is_lifted` | The prepare step comes before the run step, runs the sysctl and then the probe, and exits with the probe's code |
| `test_the_job_installs_bubblewrap_from_the_ubuntu_archive_when_the_runner_lacks_it` | Without `bwrap` on `PATH`, apt updates and installs from the archive source list only, with retries, before the sysctl |
| `test_the_lab_sandbox_run_fails_on_a_skipped_or_failed_test` | A pass exits 0, a skip and a failure exit 1, an empty collection exits 5, the three files run in order and the log lands in `$RUNNER_TEMP/lab-sandbox.log` |

The prepare step tests run its shell with fake `sudo` and `bwrap` on `PATH`, so they need neither
root nor bubblewrap and run in every unit shard. `tests/test_ci_writer_lock.py` holds the
writer lock workflow's two jobs and the outputs of its `inputs` job.

#### Limitations

- Only the three test files in the run step run. A new real bubblewrap test elsewhere is not
  covered until the run step names its file.
- The unit shards still skip the six real bubblewrap tests. This job is the only
  place they run in CI.
- No push, gate or release starts the job; a change to the sandbox is proven under real bubblewrap
  only by the daily run or when someone dispatches the workflow.

#### Delivery evidence

Pull request [#11849](https://github.com/the-cloud-clockwork/agentihooks/pull/11849) delivered the
job, then part of the writer lock workflow:

- Skipped before:
  [Tests run 43726066026](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/43726066026),
  job `unit-selected (3.12, 1)` on a self hosted runner, skipped all three real bubblewrap cases that
  existed then.
- Red first:
  [Tests run 44211389907](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44211389907)
  on `25a402b959` failed the 14 guard test cases before the job existed.
- Planted fault, writable trees:
  [Writer lock run 44213673884](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44213673884)
  on a `diffcheck/` branch binding the trees with `--bind` was red. The job then ran
  `tests/ci_lab/test_sandbox.py` alone: 4 failed and 15 passed, and `chmod`, the rewrite and the
  new file landed in both trees.
- Planted fault, no namespaces:
  [Writer lock run 44213944663](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44213944663),
  with `user.max_user_namespaces=0` and no probe, skipped the real cases, and the run step failed
  on the skip.
- Required on pull requests:
  [Tests run 44216326032](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44216326032)
  on `65b1dbed5a` carried a plant only the hosted job could catch. `Gate — Required` was red, and
  the only other failing check was `writer-lock / lab-sandbox`.
- Green:
  [Tests run 44217954418](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44217954418)
  on `d74089e45d`. `writer-lock / lab-sandbox` passed 40 tests with none skipped in under 40
  seconds, and `Gate — Required` passed.

### Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| `CannotRun: bwrap is not installed, so a unit with read only trees cannot run` | The worker has no `bwrap` on `PATH`. Every static gate and test unit run needs it | `command -v bwrap` on the worker; install the `bubblewrap` package in the worker image |
| The unit log reads `bwrap: No permissions to create a new namespace` and the gate is red | The host blocks unprivileged user namespaces, as Ubuntu's AppArmor restriction does | `sysctl -n kernel.apparmor_restrict_unprivileged_userns` prints `1`; `bwrap --dev-bind / / --unshare-net true` fails |
| A gate step that passes in Actions fails in the lab with `Read-only file system` | The step writes under `$RUNNER_TEMP/grader`, `$RUNNER_TEMP/base` or a path inside either tree, such as a tool cache | Find the path in the unit's `log.txt`; write outputs to `$RUNNER_TEMP`, the head tree or the private `HOME` instead |
| A test that passes in Actions fails in the lab with `Read-only file system` | The test writes into the checkout, which its sandbox binds read only | Copy the file to `tmp_path` and write there; the copy keeps git's file modes |
| `CannotRun: no free port range` | Every range of the allocator is in use | The allocator holds `(last - first + 1) // width` ranges; run fewer units at once or widen the span |
| The `lab-sandbox` job fails with `A lab sandbox test skipped, so bubblewrap did not isolate it on this runner.` | A real bubblewrap test skipped because the runner could not create namespaces | The skip reason in the job's `-rs` summary, such as `bubblewrap cannot create namespaces on this runner` |
| `lab-sandbox` fails in `Let bubblewrap create user and network namespaces` on the probe, after the sysctl ran | The runner cannot create user or network namespaces even with the AppArmor restriction lifted | The `bwrap` error in the step log; `runs-on` must be `ubuntu-latest` and the job's class `hosted` |
| `lab-sandbox` fails in that step on the `sysctl` line | The runner kernel has no `kernel.apparmor_restrict_unprivileged_userns` setting, or `sudo` is refused | The `sysctl` error in the step log; the job needs a GitHub hosted Ubuntu runner |
| The apt archive warning appears and the `bubblewrap` install fails | The Ubuntu archive index did not load, and no loaded index carries `bubblewrap` | The apt lines above the failure name the source that did not load |
| `lab-sandbox` fails with pytest exit code 5 and `no tests ran` | A file in the run step's list was renamed, moved or emptied | Update the run step and the guard tests as in [Change the job](#change-the-job) |
| The protected grader refuses the pull request with `The head changes the frozen gate file .github/workflows/writer-lock.yml ...` | The head changes the workflow to a blob the base registry does not accept | Announce the blob first, as in [Change the writer lock workflow](#change-the-writer-lock-workflow) |
| `lab-sandbox.yml/lab-sandbox: runs-on must be ubuntu-latest for a hosted job` | The job's `runs-on` was routed to a self hosted runner label | Restore `runs-on: ubuntu-latest`; the self hosted runners have no bubblewrap, so every real case would skip |

## Static plant proofs

Run `python -m scripts.ci_lab grade --plant lint` from a repository checkout to prove
an import sorting fault. Use `--plant gate-script` to prove that a head cannot teach its
own comment grader to accept a new directive. Test and mutation plants are separate proofs.

The command also accepts every JSON plant name in the catalog, including dotted names such as
`lint.lint-check`. A plant keeps its full discovered step in `gate`; grading reads the check of the
job the pull request rules require, the first path segment of the gate, and requires its named
diagnostic. A step of a reusable workflow job, such as `semgrep/gates/rule-exceptions-only-shrink`,
is therefore read from the `semgrep` check, where a pull request grade posts the units of every
job that workflow holds. The JSON result and summary row include `green_run` and
`red_run`, the exact grade identifiers for the two check links. `lint.threshold-pins` is the shorter
alias for the threshold pin plant; its full gate identity is unchanged.

Static execution reads `tests/ci_lab/static_gate_exclusions.json` from the protected
grader revision. Resolved pull requests and hotfixes use their test merge first parent; bare head
grades use the delivered base, and promotion and backfill use the integrated head. Only exact gate name matches are excluded. Each affected
calling job keeps Actions authority. The protected Actions readers apply the same
calling job filter for pull requests and merge groups. A missing catalog preserves existing plans,
and malformed policy refuses expansion. The protected catalog records the reason
for each exclusion.

The command creates a twin, unchanged unless the plant has `twin` edits, and its planted child from `origin/dev`, with fixed
commit identity and dates. It preserves the checkout, HEAD and normal index. `--base`
selects another protected revision; `--repository` overrides the GitHub URL inferred from
`origin`; `--timeout` bounds the whole run in seconds, with a default of 3000. `--plant` takes one or more names.

Each edit names a file of the base and an old text found there exactly once. A path missing in the
base and an empty old text are refused. The one exception is a single edit with an empty old text that
adds a new `test_*.py` module directly under `tests/ci_lab`, as the twin of the `unit.fail-once` plant does.

A plant grade runs only the test modules its head adds or changes, so an unchanged twin gets no `unit` check. Three
optional keys let a pair prove a test fault, as `unit.broken-batch` and `unit.fail-once` do:

| Key | Holds | Effect |
|---|---|---|
| `twin` | Edits in the same form as `edits` | They make up the twin commit, and the plant's own edits apply on top of them. Together they add at most one module |
| `also` | Names of further jobs, such as `test-count` | The plant must turn each of them red beside the job of its `gate`, and no other; the twin must pass each of them |
| `retry` | `true` | The planted test fails its first attempt and passes the retry, which the lab grades green. Both grades must pass, the summary of the plant's `gate` check must name a unit that `passed only on its retry` and the twin's must name none. The plant's `reason` is not looked for, and the `red` link opens the plant's green grade |

A twin without a passing check of every named job is refused.

Every plant without the `twin` key stands on one clean twin of its base: a commit with a fixed message, date and
parent, on the branch `diffcheck/lab-plant-clean-twin-<base>`. It is pushed and graded once for all of them. A later run
on that base makes the same commit and reads the same grade; another base makes another commit, so its grade is never
taken. A plant commit uses `diffcheck/lab-plant-<plant>-<base>`, and so does a twin with edits of its own. No plant pull
request is opened.

A plant is pushed once its twin is green, and one process waits for all of them. A clean twin that is red or gets no
grade stops the run with that reason, and no plant that stands on it is pushed; it stays red for its base, so take
another dev commit. A twin with its own edits holds back its own plant only. Each plant gives its own result, a JSON
row or `<plant>: <reason>` on standard error, and the command fails when one is not proven. Started again on the same
base, the proof reads every grade that has finished since and waits only for the rest. A read that GitHub refuses is
tried again, up to ten times in a row.

The authenticated push receiver must recognize that prefix, resolve both heads against
trusted `dev` and grade them in the pull request class with their merge base as grader.
Proofs runners hold no lab notice secret and make no request to the receiver. An ordinary
promotion grade cannot satisfy this proof: its grade identity and grader differ.

Only checks carrying the exact grade key are read. The twin's required check must pass;
the plant's required check must fail with the jobs the plant names as its only failing ones. Failed
pushes, expired or incomplete grades and other failing gates fail the command. The failing
gate must carry its expected diagnostic in the trusted check output text: Ruff `I001` or
`forbidden comment`. A check title or summary cannot satisfy that requirement. A plant with the `retry` key is the
exception to both: see its row above.

The expected diagnostic is the `reason` of the plant up to its first colon. It must be text the check prints:
a message, a test name or a rule id. `scripts.ci_lab.plant_texts` reads those from the scripts, inline Python
and rule files the workflow step runs, and `tests/ci_lab/test_plant_expected_text.py` compares every plant with
them, so a check that rewords its message turns that test red until the plant follows.
The test reads source only: that the text reaches the log is shown by the plant's own proof.

Dispatch any plants of the catalog by name with
`gh workflow run proofs.yml --ref dev -f proof=lab-plants -f base=<dev commit> -f plants="lint.format-check lint.lint-check"`.
Names are separated by spaces, and with no `plants` the proof grades `lint` and `gate-script`. The job `lab-plants-plan`
checks every name against `tests/ci_lab/plants` first: an unknown one is refused by name, the run is red and no plant
branch is pushed. The proof runs only when
dispatched from `dev`; on any other branch it is skipped and grades nothing. One job grades every named plant. It
mints an App token that writes contents and workflow files and reads checks. The base must be a dev commit whose own
static gates pass, since its twin carries that commit's tree.

When `GITHUB_STEP_SUMMARY` is set, the command also appends one row per plant: green and red GitHub check links, which
remain usable outside the cluster, or `not proven` with the reason.

These plants were graded on the deployed lab, `lint` and `gate-script` on 24 December 2026 and the two `unit` plants on
26 December 2026, each from the dev commit its row names:

| Plant | Gate | Named reason | Dev commit | Proofs run | Green twin | Red plant |
|---|---|---|---|---|---|---|
| `lint` | lint | `I001`: import block is unsorted | `59e0ff766ea497001c27ccc0f7a0a47fb3d64af2` | [51523478891](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51523478891) | [green](https://github.com/the-cloud-clockwork/agentihooks/runs/159220000309) | [red](https://github.com/the-cloud-clockwork/agentihooks/runs/159225673708) |
| `gate-script` | lint | `forbidden comment`: the base grader refuses the head's invented directive | `6f6588ada7b81f9b1900ca1a5c6eb47a155990ec` | [51534431615](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51534431615) | [green](https://github.com/the-cloud-clockwork/agentihooks/runs/159269520576) | [red](https://github.com/the-cloud-clockwork/agentihooks/runs/159279464582) |
| `unit.broken-batch` | unit, test-count | `no worker finished collecting`: the planted file kills its worker at import | `affb5d511f7b46da9f885981ce04cc613893ce40` | [51920882691](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51920882691) | [green](https://github.com/the-cloud-clockwork/agentihooks/runs/160469307236) | [red](https://github.com/the-cloud-clockwork/agentihooks/runs/160498251063) |
| `unit.fail-once` | unit | None: its green check names a test that `passed only on its retry`, the twin's names none | `8be09ab304d9ee2126dbd21b9bc89f2e04f5dec9` | [51929699904](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51929699904) | [green](https://github.com/the-cloud-clockwork/agentihooks/runs/160558521362) | [green, retry named](https://github.com/the-cloud-clockwork/agentihooks/runs/160564777425) |

The Proofs runs of `lint` and `gate-script` show as failed, because the job of the plant not listed beside the run
exceeded the 1500 seconds the workflow then allowed each grade: `gate-script` in the first run, `lint` in the second.
The run of `unit.broken-batch` shows as failed too: it also read a `unit.fail-once` grade from a scheduler older than the
retry line, and refused it with `plant grade names no retry`. Grades are final for their base, so `unit.fail-once` was
graded again from a newer dev commit once the scheduler ran a newer image.

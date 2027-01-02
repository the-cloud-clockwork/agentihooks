"""Lab queue state in the lab's records: pending, leased and done jobs, globally and per head."""

import json
import time
from bisect import bisect_right
from collections.abc import Callable, Iterator, Mapping, Sequence, Set
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from itertools import batched, islice
from threading import Lock
from typing import Any

from scripts.ci_lab import queue_steps
from scripts.ci_lab import requirements as resources
from scripts.ci_lab.joined_writes import Joined
from scripts.ci_lab.lease_order import Turns
from scripts.ci_lab.outcomes import LOST
from scripts.ci_lab.pass_times import part, step
from scripts.ci_lab.queue_steps import BAND, FRONT, GATE, LAG, LEAD, PULL_REQUEST, RANKS, Change
from scripts.ci_lab.turn_times import Holds
from scripts.ci_lab.units import Unit

__all__ = [
    "BAND",
    "FRONT",
    "GATE",
    "LAG",
    "LEAD",
    "PAGE",
    "PREFIX",
    "RANKS",
    "RETENTION_MS",
    "UNRANKED",
    "Job",
    "Places",
    "Queue",
    "Requirement",
]

PREFIX = "agentihooks-ci:queue:"
UNRANKED = RANKS
PAGE = 64
BATCH = 500
STEP = 400
CHECKED = 200
RETENTION_MS = 6 * 60 * 60 * 1000
TAKEN_S = 60.0


@dataclass(frozen=True)
class Requirement:
    slots: int = 1
    capabilities: frozenset[str] = frozenset()
    memory_bytes: int = 0
    gate: bool = False


def charged(units: Sequence[Unit], gate: bool = False) -> dict[str, Requirement]:
    """What each unit takes of a worker, and whether a release gate waits for it."""
    return {
        unit.key: Requirement(memory_bytes=resources.memory_for(unit.kind, unit.members), gate=gate) for unit in units
    }


DEFAULT = Requirement()


@dataclass(frozen=True)
class Job:
    id: str
    head: str
    unit: Unit
    requirement: Requirement
    state: str
    attempts: int
    worker: str
    outcome: str
    base: str = ""
    grader: str = ""
    leased_ms: int = 0
    rank: int = UNRANKED
    graded_commit: str = ""
    lease_history: tuple[dict[str, int | str], ...] = ()
    crash: str = ""
    lag: int = 0
    enqueued_ms: int | None = None

    def reaped(self, state: str) -> list[str]:
        """Return the lines that name this job's reap and, when its worker recorded one, its crash reason."""
        crash = [f"crash of {self.id}: {json.dumps(self.crash)}"] if self.crash else []
        return [f"reaped {self.id} {state}", *crash]


type Kept = dict[str, tuple[float, Job]]


@dataclass(frozen=True)
class Places:
    """The jobs that were pending at one read, and those among the ones looked at then that have no record."""

    pending: frozenset[str]
    gone: frozenset[str]


def _lag(unit: Unit, rank: int, gate: bool) -> int:
    """How far behind its enqueue number a unit leases inside its class, below zero for ahead: only the pull request
    class moves units, the ones of a release gate ahead of all, a type check LEAD places ahead, so it passes no unit
    enqueued longer ago than that, and a mutation unit behind all."""
    if rank != PULL_REQUEST:
        return 0
    if gate:
        return -GATE
    if unit.kind in {"stats", "mutant"}:
        return LAG
    return -LEAD if resources.solo(unit.kind, unit.members) else 0


def _key(*parts: str) -> str:
    return PREFIX + ":".join(parts)


def _job(job: str) -> str:
    return _key("job", job)


def _head(head: str, state: str) -> str:
    return _key("head", head, state)


def _parts(heads: Set[str]) -> list[tuple[str, str]]:
    """The reads ahead of jobs of these heads: the waiting order, and the head's waiting set when there is one head. A
    read names every job of its pipeline, so with more heads it would ask each set for the jobs of the others."""
    waiting = [("smismember", _head(head, "pending")) for head in heads]
    return [("zmscore", _key("pending")), *(waiting if len(heads) == 1 else ())]


def _decode(job: str, record: Mapping[str, str]) -> Job | None:
    """Return the job a record holds, or None when the record is gone."""
    if not record:
        return None
    members = tuple(json.loads(record["members"]))
    return Job(
        id=job,
        head=record["head"],
        unit=Unit(
            kind=record["kind"],
            key=record["key"],
            members=members,
            manifest_digest=record.get("manifest_digest", ""),
        ),
        requirement=Requirement(
            slots=int(record["slots"]),
            capabilities=frozenset(json.loads(record["capabilities"])),
            memory_bytes=max(int(record.get("memory_bytes", 0)), resources.memory_for(record["kind"], members)),
        ),
        state=record["state"],
        attempts=int(record["attempts"]),
        worker=record["worker"],
        outcome=record["outcome"],
        base=record["base"],
        grader=record["grader"],
        leased_ms=int(record.get("leased_ms", 0)),
        rank=int(record.get("rank", UNRANKED)),
        graded_commit=record.get("graded_commit", ""),
        lease_history=tuple(json.loads(record.get("lease_history", "[]"))),
        crash=record.get("crash", ""),
        lag=int(record.get("lag", 0)),
        enqueued_ms=int(record["enqueued_ms"]) if "enqueued_ms" in record else None,
    )


def _unread(order: Sequence[tuple[str, float]], read: Kept) -> list[tuple[str, float]]:
    return [(job, score) for job, score in order if (held := read.get(job)) is None or held[0] != score]


def _same(record: Job | None) -> Job | None:
    return record


class Queue:
    """Job records and their state sets; every transition is one step on the records, so a crash never strands a job."""

    def __init__(self, client: Any, observed_wait: Callable[[int, str, float], None] | None = None) -> None:
        self.client = client
        self.observed_wait = observed_wait
        self.turn, self.offering = Lock(), Lock()
        self.joined = Joined(Holds(lambda: client.exists(_key("seq"))))
        self._taken: dict[str, float] = {}
        self._claiming: set[str] = set()
        self._read: tuple[int, Kept] = 0, {}
        self._slot_read: tuple[Kept, dict[str, tuple[float, int]]] = self._read[1], {}
        self._reading = Lock()
        self._checked = ""
        self.turns = Turns()
        self._enqueue = Change(client, queue_steps.enqueue, self.turn, self.joined)
        self._drop = Change(client, queue_steps.drop, self.turn, self.joined)
        self._retire = Change(client, queue_steps.retire, self.turn, self.joined)
        self._claim = Change(client, queue_steps.claim, self.turn, self.joined)
        self._extend = Change(client, queue_steps.extend, self.turn, self.joined)
        self._crash = Change(client, queue_steps.crash, self.turn, self.joined)
        self._finish = Change(client, queue_steps.finish, self.turn, self.joined)
        self._reap = Change(client, queue_steps.reap, self.turn, self.joined)
        self._retry = Change(client, queue_steps.retry, self.turn, self.joined)
        self._offered: dict[str, str] = {}
        self._prune = Change(client, queue_steps.prune, self.offering)
        self._tally = Change(client, queue_steps.tally)
        self._demote = Change(client, queue_steps.demote, self.turn, self.joined)
        self._defer = Change(client, queue_steps.defer, self.turn, self.joined)

    def enqueue(
        self,
        units: Sequence[Unit],
        head: str,
        requirements: Mapping[str, Requirement],
        base: str = "",
        grader: str = "",
        rank: int = UNRANKED,
        graded_commit: str = "",
    ) -> list[str]:
        """Add each unit of the head as a pending job, with the base and grader revision its grade reads, unless that
        job is already known. The pending order is the rank first, the most urgent class lowest, then the order of
        enqueue; a job with no rank sorts after every ranked one, as every job enqueued before ranks existed does. A
        known job still pending in a class that leases later moves to this one and keeps its place by enqueue order. A
        known job that ended without a verdict, lost, crashed, unable to run or missing its manifest, is replaced in the same step by a
        fresh pending job that has used none of its attempts and holds no expiry, so a grade that needs the unit runs
        it again. A queue class job that Queue.demote marked sorts after every unmarked one of its class. In the pull
        request class a stats or mutant job takes that lag, a type check a lead of LEAD places and a job whose
        requirement names a release gate the lead GATE, atomically on enqueue, replacement or rerank; a pending job of the class
        asked for again with a greater lead moves to it."""
        named: dict[str, Unit] = {}
        for unit in units:
            named.setdefault(f"{head}:{unit.kind}:{unit.key}", unit)

        def one(job: str, pipe: Any) -> None:
            unit = named[job]
            need = requirements.get(unit.key, DEFAULT)
            record = {
                "base": base,
                "grader": grader,
                "kind": unit.kind,
                "key": unit.key,
                "members": json.dumps(unit.members),
                "manifest_digest": unit.manifest_digest,
                "slots": need.slots,
                "memory_bytes": max(need.memory_bytes, resources.memory_for(unit.kind, unit.members)),
                "capabilities": json.dumps(sorted(need.capabilities)),
                "state": "pending",
                "attempts": 0,
                "worker": "",
                "outcome": "",
                "rank": rank,
                "graded_commit": graded_commit,
                "enqueued_ms": int(time.time() * 1000),
            }
            lag = _lag(unit, rank, need.gate)
            if lag:
                record["lag"] = lag
            fields = [item for pair in record.items() for item in pair]
            keys = [_job(job), _key("pending"), _key("seq"), _head(head, "pending"), _head(head, "done")]
            self._enqueue(keys=keys, args=[job, head, rank, lag, *fields], client=pipe)

        return self._in_steps("enqueue", [*named], one, transaction=False, ahead=_parts({head}))

    def supersede(self, head: str) -> list[str]:
        """Remove the head's pending jobs; its leased jobs run to completion."""
        mine = self.members(head, "pending")
        return self._dropped(head, [job for job in self.pending() if job in mine])

    def drop(self, head: str) -> list[str]:
        """Remove the head's pending jobs and return them by name; its leased jobs run to completion. The jobs are
        read from the head's own pending set, so the whole pending order is never read, and a crash part way leaves the
        rest there for the next call."""
        return self._dropped(head, sorted(self.members(head, "pending")))

    def _dropped(self, head: str, jobs: Sequence[str]) -> list[str]:
        keys = [_key("pending"), _head(head, "pending")]

        def one(job: str, pipe: Any) -> None:
            self._drop(keys=[_job(job), *keys], args=[job], client=pipe)

        return self._in_steps("drop", jobs, one, ahead=_parts({head}))

    def retire(self, jobs: Sequence[str]) -> list[str]:
        def one(job: str, pipe: Any) -> None:
            keys = [_job(job), _key("pending"), _head(job.partition(":")[0], "pending")]
            self._retire(keys=keys, args=[job], client=pipe)

        heads = {job.partition(":")[0] for job in jobs}
        return self._in_steps("retire", sorted(set(jobs)), one, ahead=_parts(heads))

    def retain(self, jobs: Sequence[str]) -> None:
        self._in_steps("retain", jobs, lambda job, pipe: pipe.hdel(_job(job), "retired"))

    def _in_steps(
        self,
        name: str,
        jobs: Sequence[str],
        stage: Callable[[str, Any], object],
        transaction: bool = True,
        ahead: Sequence[tuple[str, str]] = (),
    ) -> list[str]:
        """Stage a change of each job, STEP calls a pipeline, each holding the turn under the name; return the jobs
        whose change answered yes. One transaction may change 1,000 records on NATS, and dropping STEP jobs of a head
        changes at most 914. Enqueuing them may change more, so it opens none and each job stands for itself. ahead
        lists reads, a command and its key each, sent first with the pipeline's jobs as members: the store then reads
        the parts of that key together, where each change would ask for its own. A lone job has one part either way."""
        changed: list[str] = []
        for some in batched(jobs, STEP - len(ahead)):
            pipe = self.client.pipeline(transaction=transaction)
            reads = ahead if len(some) > 1 else ()
            for command, key in reads:
                getattr(pipe, command)(key, some)
            for job in some:
                stage(job, pipe)
            with ExitStack() as held:
                with part("queue turn"):
                    held.enter_context(self.joined.holds.taken(self.turn, name))
                with part("queue write"):
                    answers = pipe.execute()[len(reads) :]
            changed += [job for job, answer in zip(some, answers) if answer]
        return changed

    def demote(self, head: str, within: int = queue_steps.QUEUE) -> list[str]:
        """Mark every job of the head ranked in the class within, the queue class unless another is named, with LAG,
        half a class band, and move its pending ones that far back now, so they lease after every unmarked job of
        that class and still before the next class, in enqueue order among themselves; a leased or finished job
        carries the mark into a requeue or a retry. A job already marked or ranked in another class is left as it is,
        so a repeat moves nothing. The head's pending, leased and done sets are read in one pipeline and the jobs
        marked in another, neither opening a transaction; return the jobs marked now."""
        pipe = self.client.pipeline(transaction=False)
        for state in ("pending", "leased", "done"):
            pipe.smembers(_head(head, state))
        jobs = sorted(set[str]().union(*pipe.execute()))
        pipe = self.client.pipeline(transaction=False)
        for job in jobs:
            self._demote(keys=[_job(job), _key("pending")], args=[job, within], client=pipe)
        with self.joined.holds.taken(self.turn, "demote"):
            answers = pipe.execute()
        return [job for job, marked in zip(jobs, answers) if marked]

    def defer(self, wanted: Mapping[str, int]) -> list[str]:
        """Move every stats and mutant job of the hotfix and pull request classes behind dev and return the jobs moved:
        into the class wanted names, of a merge group or dev push grade that needs the job too, else into the backfill
        class. Each keeps its place by enqueue order, and a leased one takes the class into a requeue. They waited from
        before a scheduler that enqueues them there."""
        known = [*self._keep(*self._order()).values(), *filter(None, self.jobs(self.leased()))]
        ahead = [job.id for job in known if job.rank <= PULL_REQUEST and job.unit.kind in {"stats", "mutant"}]

        def one(job: str, pipe: Any) -> None:
            later = wanted.get(job, queue_steps.BACKFILL)
            self._defer(keys=[_job(job), _key("pending")], args=[job, later], client=pipe)

        return self._in_steps("defer", ahead, one, transaction=False)

    def pending(self) -> list[str]:
        return list(self.client.zrange(_key("pending"), 0, -1))

    def waiting(self) -> Iterator[tuple[str, Callable[[], Job | None]]]:
        """Yield the pending jobs in lease order (Turns), each with the call that reads its record. The order is taken
        once and the jobs a page at a time, PAGE first and then BATCH, which the store answers as fast, those any walk
        read at the same score from memory, and a job claimed since is left out."""
        began = time.monotonic()
        order, read = self._order()
        ordered, size = self.turns.ordered(order), PAGE
        while page := list(islice(ordered, size)):
            kept, size = self._keep(page, read), BATCH
            for job, _ in page:
                if self._taken.get(job, 0.0) < began:
                    yield job, partial(_same, kept.get(job))

    def pending_slots(self) -> dict[str, int]:
        order, read = self._order()
        with self._reading:
            if self._slot_read[0] is not read:
                self._slot_read = read, {}
            slots = self._slot_read[1]
            for gone in set(slots).difference(job for job, _ in order):
                slots.pop(gone, None)
            for page in batched(order, BATCH):
                for job, score in page:
                    if (held := read.get(job)) is not None and held[0] == score:
                        slots[job] = score, held[1].requirement.slots
                unread = [(job, score) for job, score in page if (kept := slots.get(job)) is None or kept[0] != score]
                if unread:
                    pipe = self.client.pipeline(transaction=False)
                    for job, _ in unread:
                        pipe.hget(_job(job), "slots")
                    for (job, score), value in zip(unread, pipe.execute()):
                        if value is not None:
                            slots[job] = score, int(value)
            return {job: kept[1] for job, score in order if (kept := slots.get(job)) is not None and kept[0] == score}

    @step("records")
    def _keep(self, order: Sequence[tuple[str, float]], read: Kept) -> dict[str, Job]:
        """The jobs of order whose record exists. One that read does not hold at its score is read and added, BATCH at
        a time and by one thread at a time, so threads that need the same jobs read them once."""
        found: dict[str, Job] = {}
        for some in batched(order, BATCH):
            if _unread(some, read):
                with self._reading:
                    unread = _unread(some, read)
                    for (job, score), record in zip(unread, self.jobs([job for job, _ in unread])):
                        if record is not None:
                            read[job] = (score, record)
            for job, score in some:
                if (held := read.get(job)) is not None and held[0] == score:
                    found[job] = held[1]
        return found

    @step("order")
    def _order(self) -> tuple[list[tuple[str, float]], Kept]:
        """The pending jobs with their scores, and the jobs every reader of the queue keeps, each with the score it was
        read at. What a Job holds of a pending record changes only together with its score. A lost connection drops all
        that was kept; what a walk from before it keeps names the old count of cuts, so the next walk drops that too."""
        if self.client.cuts() != self._read[0]:
            with self._reading:
                if (cuts := self.client.cuts()) != self._read[0]:
                    self.client.forget()
                    self._read = cuts, {}
        read = self._read[1]
        order = self.client.zrange(_key("pending"), 0, -1, withscores=True)
        for gone in set(read).difference(job for job, _ in order):
            read.pop(gone, None)
        return order, read

    def members(self, head: str, state: str) -> set[str]:
        return set(self.client.smembers(_head(head, state)))

    def job(self, job: str) -> Job | None:
        return _decode(job, self.client.hgetall(_job(job)))

    def jobs(self, jobs: Sequence[str]) -> Iterator[Job | None]:
        """Yield, in order, what job returns for each id, reading the records with HGETALL in pipelines of at most
        BATCH ids that open no transaction, each batch read only once the one before it was taken."""
        for batch in batched(jobs, BATCH):
            pipe = self.client.pipeline(transaction=False)
            for job in batch:
                pipe.hgetall(_job(job))
            yield from map(_decode, batch, pipe.execute())

    def slots(self, jobs: Sequence[str]) -> dict[str, tuple[int, int]]:
        """Return the slots and lease start of each job whose record still exists, read with HMGET in one pipeline that
        opens no transaction and builds no job; a job never leased starts at 0."""
        pipe = self.client.pipeline(transaction=False)
        for job in jobs:
            pipe.hmget(_job(job), "slots", "leased_ms")
        return {
            job: (int(slots), int(leased or 0))
            for job, (slots, leased) in zip(jobs, pipe.execute())
            if slots is not None
        }

    def states(self, jobs: Sequence[str]) -> list[str | None]:
        """Return each job's state in order, None for a job whose record is gone, read with HGET in one pipeline that
        opens no transaction and builds no job."""
        pipe = self.client.pipeline(transaction=False)
        for job in jobs:
            pipe.hget(_job(job), "state")
        return pipe.execute()

    def places(self) -> Places:
        """Return where the pending jobs stand now. A record lost while its job stays pending or leased changes neither,
        so each call also reads the state of the next CHECKED of those jobs by name, all of them when there are no
        more, and names the ones with no record."""
        with part("pending names"):
            pending = frozenset(self.pending())
        with part("leased names"):
            names = sorted(pending.union(self.leased()))
        looked = names[bisect_right(names, self._checked) :][:CHECKED] or names[:CHECKED]
        self._checked = looked[-1] if looked else ""
        with part("checked records"):
            states = self.states(looked) if looked else []
        return Places(pending, frozenset(job for job, state in zip(looked, states) if state is None))

    def stand(self, waiting: Sequence[str], started: Sequence[str], places: Places) -> bool:
        """Whether every waiting job is still pending and every started one pending or leased, told from the places its
        caller read before and the jobs leased now. A job's place changes in the same step as its state, so a job in
        neither finished, was lost or is gone, or moved since the places were read."""
        if not waiting and not started:
            return True
        if not places.gone.isdisjoint((*waiting, *started)):
            return False
        leased = set(self.leased())
        return all(job in places.pending and job not in leased for job in waiting) and all(
            job in leased or job in places.pending for job in started
        )

    def held(self, jobs: Mapping[str, str]) -> dict[str, str]:
        """Return the entries whose job still has a record, whatever its state, all read at once."""
        states = self.states([*jobs.values()]) if jobs else []
        return {ref: job for (ref, job), state in zip(jobs.items(), states) if state is not None}

    def token(self, job: str) -> str:
        return str(self.client.hget(_job(job), "token") or "")

    @step("claim")
    def claim(
        self,
        job: Job,
        worker: str,
        token: str,
        expires_ms: int,
        leased_ms: int,
        memory_bytes: int = resources.UNBOUNDED,
    ) -> bool:
        """Lease the job to the worker; False when it is no longer pending, does not fit the worker's memory or another
        thread is claiming it now, which asks the store nothing."""
        if job.id in self._claiming:
            return False
        keys = [_job(job.id), _key("pending"), _key("leased"), _head(job.head, "pending"), _head(job.head, "leased")]
        args = [
            job.id,
            worker,
            token,
            expires_ms,
            leased_ms,
            memory_bytes,
            job.requirement.memory_bytes,
            _job(""),
            max(resources.MEMORY.values()),
            job.requirement.slots,
        ]
        self._claiming.add(job.id)
        try:
            won = bool(self._claim(keys=keys, args=args, ahead=self._held()))
            if won:
                self.turns.took(job.rank, job.lag)
                if (
                    self.observed_wait is not None
                    and job.enqueued_ms is not None
                    and job.attempts == 0
                    and leased_ms >= job.enqueued_ms
                ):
                    self.observed_wait(job.rank, job.unit.kind, (leased_ms - job.enqueued_ms) / 1000)
                now = time.monotonic()
                self._taken = {name: at for name, at in self._taken.items() if at > now - TAKEN_S} | {job.id: now}
        finally:
            self._claiming.discard(job.id)
        return won

    def _held(self) -> list[str]:
        """The records of every leased job, which a claim adds up."""
        return [_job(job) for job in self.leased()]

    @step("tally")
    def tally(self, job: Job) -> bool:
        """Mark the job's finished attempt counted; True only for the first caller of that attempt. It never waits for
        the queue's turn: it changes only the job's own record, and runs again when another write changed that first."""
        return bool(self._tally(keys=[_job(job.id)], args=[job.attempts]))

    def extend(self, job: str, token: str, expires_ms: int, heartbeat_ms: int = 0) -> bool:
        return bool(self._extend(keys=[_job(job), _key("leased")], args=[job, token, expires_ms, heartbeat_ms]))

    def crash(self, job: str, token: str, reason: str) -> bool:
        """Keep the reason on the record of a lease the token holds; the reap moves it into that attempt's lease
        history."""
        return bool(self._crash(keys=[_job(job), _key("leased")], args=[job, token, reason]))

    def finish(self, job: Job, token: str, outcome: str, retention_ms: int = RETENTION_MS) -> bool:
        """Record the outcome of a lease the token holds, its record and its head's done set expiring retention_ms
        later; only one of finishing and reaping wins it."""
        keys = [_job(job.id), _key("leased"), _head(job.head, "leased"), _head(job.head, "done")]
        return bool(self._finish(keys=keys, args=[job.id, token, outcome, retention_ms]))

    def expired(self, now_ms: int) -> list[str]:
        return list(self.client.zrangebyscore(_key("leased"), 0, now_ms))

    def leased(self) -> list[str]:
        """Return every leased job, soonest expiry first."""
        return list(self.client.zrange(_key("leased"), 0, -1))

    def holds(self, worker: str) -> bool:
        """Whether the worker holds a live lease on any job."""
        return any(self.client.hget(_job(job), "worker") == worker for job in self.leased())

    @step("offer")
    def offer(self, worker: str, free_slots: int, at_ms: int) -> None:
        """Record the free slots a worker offered on its latest lease poll and when. Offers stand in a record no other
        write of the queue reads or changes, so they take turns among themselves alone, and the first of those that
        wait at the same time stores them all; one whose write failed leaves them to the next."""
        self._offered[worker] = f"{free_slots} {at_ms}"
        with self.offering:
            some = dict(self._offered.popitem() for _ in range(len(self._offered)))
            try:
                if some:
                    self.client.hset(_key("offers"), mapping=some)
            except Exception:
                for name, offered in some.items():
                    self._offered.setdefault(name, offered)
                raise

    def offers(self, since_ms: int) -> dict[str, tuple[int, int]]:
        """Return each worker's latest offered free slots and the millisecond it offered them, for offers made at or
        after since_ms."""
        offered: dict[str, tuple[int, int]] = {}
        for worker, raw in self.client.hgetall(_key("offers")).items():
            free_slots, at_ms = map(int, raw.split())
            if at_ms >= since_ms:
                offered[worker] = (free_slots, at_ms)
        return offered

    def prune(self, since_ms: int) -> int:
        """Forget every offer made before since_ms and return how many; one script reads and deletes, so an offer a
        worker renews meanwhile stays."""
        return int(self._prune(keys=[_key("offers")], args=[since_ms]))

    def reap(
        self, job: Job, now_ms: int, requeues: int, retention_ms: int = RETENTION_MS, rank: int | None = None
    ) -> str:
        """Requeue an expired lease at the front of its class, FRONT ahead of every job that was not reaped but behind
        those of a release gate, while attempts remain, its record kept with no expiry, else mark it lost, its record and its head's done set
        expiring retention_ms later; empty when it no longer expired. A requeued job whose attempt posted no crash
        reason, as one killed for memory does not, takes the largest charge of any kind. One given a rank other than its
        own moves to that class in the same step, with the lag of the class in place of its own."""
        keys = [
            _job(job.id),
            _key("leased"),
            _key("pending"),
            _key("seq"),
            _head(job.head, "leased"),
            _head(job.head, "pending"),
            _head(job.head, "done"),
        ]
        full = max(resources.MEMORY.values())
        lag = 0 if rank is None else _lag(job.unit, rank, False)
        return str(self._reap(keys=keys, args=[job.id, now_ms, requeues, LOST, retention_ms, full, rank, lag]))

    def retry(self, job: Job, rank: int | None = None) -> bool:
        """Move a finished job back to pending with one more attempt, its record kept with no expiry and the finished
        attempt's lease times, worker and outcome appended to its lease history in the same script; False when it is
        not finished. One given a rank other than its own moves to that class, as in reap."""
        keys = [_job(job.id), _key("pending"), _key("seq"), _head(job.head, "done"), _head(job.head, "pending")]
        lag = 0 if rank is None else _lag(job.unit, rank, False)
        return bool(self._retry(keys=keys, args=[job.id, rank, lag]))

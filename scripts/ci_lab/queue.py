"""Lab queue state in Redis: pending, leased and done jobs, globally and per head."""

import json
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import batched
from threading import Lock
from typing import Any

from scripts.ci_lab import queue_steps
from scripts.ci_lab import requirements as resources
from scripts.ci_lab.outcomes import LOST, UNSERVED, UNSTORED
from scripts.ci_lab.queue_steps import BAND, FRONT, LAG, QUEUE, RANKS, Change, in_turn, on_records
from scripts.ci_lab.units import Unit

__all__ = ["BAND", "FRONT", "LAG", "PAGE", "PREFIX", "RANKS", "RETENTION_MS", "UNRANKED", "Job", "Queue", "Requirement"]

PREFIX = "agentihooks-ci:queue:"
UNRANKED = RANKS
PAGE = 64
BATCH = 500
STEP = 400
RETENTION_MS = 6 * 60 * 60 * 1000
TAKEN_S = 60.0


@dataclass(frozen=True)
class Requirement:
    slots: int = 1
    capabilities: frozenset[str] = frozenset()
    memory_bytes: int = 0


def charged(units: Sequence[Unit]) -> dict[str, Requirement]:
    return {unit.key: Requirement(memory_bytes=resources.memory_for(unit.kind, unit.members)) for unit in units}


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

    def reaped(self, state: str) -> list[str]:
        """Return the lines that name this job's reap and, when its worker recorded one, its crash reason."""
        crash = [f"crash of {self.id}: {json.dumps(self.crash)}"] if self.crash else []
        return [f"reaped {self.id} {state}", *crash]


SCORE = f"""
local function rank_of(job) return tonumber(redis.call('HGET', job, 'rank') or {RANKS}) end
local function lag_of(job) return tonumber(redis.call('HGET', job, 'lag') or 0) end
local function score(counter, rank) return counter - ({RANKS} - rank) * {BAND} end
"""

RESTARTED = ", ".join(f"{outcome} = true" for outcome in sorted(UNSTORED))

PULL_REQUEST = 1

ENQUEUE = (
    SCORE
    + f"""
local ungraded = {{{RESTARTED}}}
local rank = tonumber(ARGV[3])
local lag = tonumber(ARGV[4])
if redis.call('HSETNX', KEYS[1], 'head', ARGV[2]) == 0 then
  local ended = redis.call('HGET', KEYS[1], 'outcome')
  if not ungraded[ended] or (ended == '{UNSERVED}' and redis.call('HGET', KEYS[1], 'retired') == '1') then
    local placed = redis.call('ZSCORE', KEYS[2], ARGV[1])
    local held = rank_of(KEYS[1])
    if placed and rank < held then
      redis.call('HSET', KEYS[1], 'rank', rank)
      redis.call('ZADD', KEYS[2], score(tonumber(placed) - lag_of(KEYS[1]), rank) - score(0, held) + lag, ARGV[1])
      if lag == 0 then redis.call('HDEL', KEYS[1], 'lag')
      else redis.call('HSET', KEYS[1], 'lag', lag) end
    end
    return 0
  end
  redis.call('DEL', KEYS[1])
  redis.call('SREM', KEYS[5], ARGV[1])
  redis.call('HSET', KEYS[1], 'head', ARGV[2])
end
for index = 5, #ARGV, 2 do redis.call('HSET', KEYS[1], ARGV[index], ARGV[index + 1]) end
redis.call('ZADD', KEYS[2], score(redis.call('INCR', KEYS[3]), rank) + lag, ARGV[1])
redis.call('SADD', KEYS[4], ARGV[1])
return 1
"""
)

DROP = """
if redis.call('ZREM', KEYS[2], ARGV[1]) == 0 then return 0 end
redis.call('DEL', KEYS[1])
redis.call('SREM', KEYS[3], ARGV[1])
return 1
"""

RETIRE = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
redis.call('HSET', KEYS[1], 'retired', '1')
if redis.call('HGET', KEYS[1], 'state') ~= 'pending' then return 0 end
if redis.call('ZREM', KEYS[2], ARGV[1]) == 0 then return 0 end
redis.call('SREM', KEYS[3], ARGV[1])
redis.call('DEL', KEYS[1])
return 1
"""

CLAIM = """
local used = 0
for _, job in ipairs(redis.call('ZRANGE', KEYS[3], 0, -1)) do
  local key = ARGV[8] .. job
  if redis.call('HGET', key, 'worker') == ARGV[2] then
    used = used + tonumber(redis.call('HGET', key, 'memory_bytes') or ARGV[9])
  end
end
if used + tonumber(ARGV[7]) > tonumber(ARGV[6]) then return 0 end
if redis.call('ZREM', KEYS[2], ARGV[1]) == 0 then return 0 end
redis.call('HSET', KEYS[1], 'memory_bytes', ARGV[7])
redis.call('HSET', KEYS[1], 'state', 'leased', 'worker', ARGV[2], 'token', ARGV[3], 'leased_ms', ARGV[5], 'heartbeat_ms', 0, 'expires_ms', ARGV[4])
redis.call('ZADD', KEYS[3], ARGV[4], ARGV[1])
redis.call('SMOVE', KEYS[4], KEYS[5], ARGV[1])
return 1
"""

TALLY = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
return redis.call('HSETNX', KEYS[1], 'tallied:' .. ARGV[1], 1)
"""

EXTEND = """
if ARGV[2] == '' or redis.call('HGET', KEYS[1], 'token') ~= ARGV[2] then return 0 end
if not redis.call('ZSCORE', KEYS[2], ARGV[1]) then return 0 end
redis.call('ZADD', KEYS[2], ARGV[3], ARGV[1])
redis.call('HSET', KEYS[1], 'heartbeat_ms', ARGV[4], 'expires_ms', ARGV[3])
return 1
"""

CRASHED = """
if ARGV[2] == '' or redis.call('HGET', KEYS[1], 'token') ~= ARGV[2] then return 0 end
if not redis.call('ZSCORE', KEYS[2], ARGV[1]) then return 0 end
redis.call('HSET', KEYS[1], 'crash', ARGV[3])
return 1
"""

FINISH = """
if ARGV[2] == '' or redis.call('HGET', KEYS[1], 'token') ~= ARGV[2] then return 0 end
if redis.call('ZREM', KEYS[2], ARGV[1]) == 0 then return 0 end
redis.call('HSET', KEYS[1], 'state', 'done', 'outcome', ARGV[3], 'token', '')
redis.call('SMOVE', KEYS[3], KEYS[4], ARGV[1])
redis.call('PEXPIRE', KEYS[1], ARGV[4])
redis.call('PEXPIRE', KEYS[4], ARGV[4])
return 1
"""

REAP = (
    SCORE
    + f"local front = {FRONT}"
    + """
local expires = redis.call('ZSCORE', KEYS[2], ARGV[1])
if not expires or tonumber(expires) > tonumber(ARGV[2]) then return '' end
local history = cjson.decode(redis.call('HGET', KEYS[1], 'lease_history') or '[]')
table.insert(history, {
  leased_ms = tonumber(redis.call('HGET', KEYS[1], 'leased_ms') or 0),
  heartbeat_ms = tonumber(redis.call('HGET', KEYS[1], 'heartbeat_ms') or 0),
  expires_ms = tonumber(expires), reaped_ms = tonumber(ARGV[2]),
  worker = redis.call('HGET', KEYS[1], 'worker') or '',
  crash = redis.call('HGET', KEYS[1], 'crash') or nil
})
redis.call('HDEL', KEYS[1], 'crash')
redis.call('HSET', KEYS[1], 'lease_history', cjson.encode(history), 'expires_ms', expires)
local attempts = tonumber(redis.call('HGET', KEYS[1], 'attempts') or 0)
redis.call('ZREM', KEYS[2], ARGV[1])
if attempts < tonumber(ARGV[3]) and redis.call('HGET', KEYS[1], 'retired') ~= '1' then
  redis.call('HINCRBY', KEYS[1], 'attempts', 1)
  redis.call('HSET', KEYS[1], 'state', 'pending', 'worker', '', 'token', '')
  local placed = score(redis.call('INCR', KEYS[4]), rank_of(KEYS[1])) + lag_of(KEYS[1]) - front
  redis.call('ZADD', KEYS[3], placed, ARGV[1])
  redis.call('SMOVE', KEYS[5], KEYS[6], ARGV[1])
  redis.call('PERSIST', KEYS[1])
  return 'pending'
end
redis.call('HSET', KEYS[1], 'state', 'lost', 'outcome', ARGV[4], 'token', '')
redis.call('SMOVE', KEYS[5], KEYS[7], ARGV[1])
redis.call('PEXPIRE', KEYS[1], ARGV[5])
redis.call('PEXPIRE', KEYS[7], ARGV[5])
return 'lost'
"""
)

RETRY = (
    SCORE
    + """
if redis.call('HGET', KEYS[1], 'state') ~= 'done' or redis.call('HGET', KEYS[1], 'retired') == '1' then return 0 end
local history = cjson.decode(redis.call('HGET', KEYS[1], 'lease_history') or '[]')
table.insert(history, {
  leased_ms = tonumber(redis.call('HGET', KEYS[1], 'leased_ms') or 0),
  heartbeat_ms = tonumber(redis.call('HGET', KEYS[1], 'heartbeat_ms') or 0),
  expires_ms = tonumber(redis.call('HGET', KEYS[1], 'expires_ms') or 0),
  outcome = redis.call('HGET', KEYS[1], 'outcome') or '',
  worker = redis.call('HGET', KEYS[1], 'worker') or ''
})
redis.call('HSET', KEYS[1], 'lease_history', cjson.encode(history))
redis.call('HINCRBY', KEYS[1], 'attempts', 1)
redis.call('HSET', KEYS[1], 'state', 'pending', 'worker', '', 'outcome', '')
redis.call('ZADD', KEYS[2], score(redis.call('INCR', KEYS[3]), rank_of(KEYS[1])) + lag_of(KEYS[1]), ARGV[1])
redis.call('SMOVE', KEYS[4], KEYS[5], ARGV[1])
redis.call('PERSIST', KEYS[1])
return 1
"""
)

DEMOTE = (
    SCORE
    + f"""
if rank_of(KEYS[1]) ~= {QUEUE} or redis.call('HEXISTS', KEYS[1], 'lag') == 1 then return 0 end
redis.call('HSET', KEYS[1], 'lag', {LAG})
local placed = redis.call('ZSCORE', KEYS[2], ARGV[1])
if placed then redis.call('ZADD', KEYS[2], tonumber(placed) + {LAG}, ARGV[1]) end
return 1
"""
)

DRAIN = """
local state = redis.call('HGET', KEYS[1], 'state')
redis.call('SREM', KEYS[2], ARGV[1])
if state ~= 'done' and state ~= 'lost' then return 0 end
redis.call('PEXPIRE', KEYS[1], ARGV[2])
redis.call('PEXPIRE', KEYS[3], ARGV[2])
return 1
"""

PRUNE = """
local fields = redis.call('HGETALL', KEYS[1])
local dropped = 0
for index = 1, #fields, 2 do
  if tonumber(string.match(fields[index + 1], '(%-?%d+)$')) < tonumber(ARGV[1]) then
    redis.call('HDEL', KEYS[1], fields[index])
    dropped = dropped + 1
  end
end
return dropped
"""


def _key(*parts: str) -> str:
    return PREFIX + ":".join(parts)


def _job(job: str) -> str:
    return _key("job", job)


def _head(head: str, state: str) -> str:
    return _key("head", head, state)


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
    )


def _same(record: Job | None) -> Job | None:
    return record


class Queue:
    """Job records and their state sets; every transition is one Lua script, so a crash never strands a job."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self.turn = Lock()
        self._taken: dict[str, float] = {}
        self._read: tuple[int, dict[str, tuple[float, Job]]] = 0, {}
        self._enqueue = Change(client, ENQUEUE, queue_steps.enqueue, self.turn)
        self._drop = Change(client, DROP, queue_steps.drop, self.turn)
        self._retire = Change(client, RETIRE, queue_steps.retire, self.turn)
        self._claim = Change(client, CLAIM, queue_steps.claim, self.turn)
        self._extend = Change(client, EXTEND, queue_steps.extend, self.turn)
        self._crash = Change(client, CRASHED, queue_steps.crash, self.turn)
        self._finish = Change(client, FINISH, queue_steps.finish, self.turn)
        self._reap = Change(client, REAP, queue_steps.reap, self.turn)
        self._retry = Change(client, RETRY, queue_steps.retry, self.turn)
        self._prune = Change(client, PRUNE, queue_steps.prune, self.turn)
        self._tally = Change(client, TALLY, queue_steps.tally)
        self._drain = client.register_script(DRAIN)
        self._demote = Change(client, DEMOTE, queue_steps.demote, self.turn)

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
        known job still pending under a less urgent rank moves to this one and keeps its place by enqueue order. A
        known job that ended without a verdict, lost, crashed, unable to run or missing its manifest, is replaced in the same step by a
        fresh pending job that has used none of its attempts and holds no expiry, so a grade that needs the unit runs
        it again. A queue class job that Queue.demote marked sorts after every unmarked one of its class. A pull
        request stats or mutant job takes that lag atomically on enqueue, replacement or rerank."""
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
            }
            lag = LAG if rank == PULL_REQUEST and unit.kind in {"stats", "mutant"} else 0
            if lag:
                record["lag"] = lag
            fields = [item for pair in record.items() for item in pair]
            keys = [_job(job), _key("pending"), _key("seq"), _head(head, "pending"), _head(head, "done")]
            self._enqueue(keys=keys, args=[job, head, rank, lag, *fields], client=pipe)

        return self._in_steps([*named], one, transaction=False)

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
        return self._in_steps(jobs, lambda job, pipe: self._drop(keys=[_job(job), *keys], args=[job], client=pipe))

    def retire(self, jobs: Sequence[str]) -> list[str]:
        def one(job: str, pipe: Any) -> None:
            keys = [_job(job), _key("pending"), _head(job.partition(":")[0], "pending")]
            self._retire(keys=keys, args=[job], client=pipe)

        return self._in_steps(sorted(set(jobs)), one)

    def retain(self, jobs: Sequence[str]) -> None:
        self._in_steps(jobs, lambda job, pipe: pipe.hdel(_job(job), "retired"))

    def _in_steps(
        self, jobs: Sequence[str], stage: Callable[[str, Any], object], transaction: bool = True
    ) -> list[str]:
        """Stage a change of each job, STEP jobs a pipeline; return the jobs whose change answered yes. One
        transaction may change 1,000 records on NATS, and dropping STEP jobs of a head changes at most 914. Enqueuing
        them may change more, so it opens none and each job stands for itself."""
        changed: list[str] = []
        for some in batched(jobs, STEP):
            pipe = self.client.pipeline(transaction=transaction)
            for job in some:
                stage(job, pipe)
            with in_turn(self.client, self.turn):
                answers = pipe.execute()
            changed += [job for job, answer in zip(some, answers) if answer]
        return changed

    def demote(self, head: str) -> list[str]:
        """Mark every job of the head ranked in the queue class with LAG, half a class band, and move its pending
        ones that far back now, so they lease after every unmarked queue class job and still before the next class,
        in enqueue order among themselves; a leased or finished job carries the mark into a requeue or a retry. A job
        already marked or ranked in another class is left as it is, so a repeat moves nothing. The head's pending,
        leased and done sets are read in one pipeline and the jobs marked in another, neither opening a transaction;
        return the jobs marked now."""
        pipe = self.client.pipeline(transaction=False)
        for state in ("pending", "leased", "done"):
            pipe.smembers(_head(head, state))
        jobs = sorted(set[str]().union(*pipe.execute()))
        pipe = self.client.pipeline(transaction=False)
        for job in jobs:
            self._demote(keys=[_job(job), _key("pending")], args=[job], client=pipe)
        with in_turn(self.client, self.turn):
            answers = pipe.execute()
        return [job for job, marked in zip(jobs, answers) if marked]

    def pending(self) -> list[str]:
        return list(self.client.zrange(_key("pending"), 0, -1))

    def ordered(self, page: int = PAGE) -> Iterator[str]:
        """Yield the pending jobs in lease order, read page jobs at a time from the score after the last job read, so
        a job that leaves the pending set between two pages shifts none of the rest."""
        after = "-inf"
        while True:
            rows = self.client.zrangebyscore(_key("pending"), after, "+inf", start=0, num=page, withscores=True)
            for job, _ in rows:
                yield job
            if len(rows) < page:
                return
            after = f"({rows[-1][1]}"

    def waiting(self) -> Iterator[tuple[str, Callable[[], Job | None]]]:
        """Yield the pending jobs in lease order, each with the call that reads its record. On records the order is
        taken once and the jobs a page at a time, those read by an earlier walk at the same score from memory, and a job
        claimed since is left out."""
        if not on_records(self.client):
            for job in self.ordered():
                yield job, partial(self.job, job)
            return
        began = time.monotonic()
        order, read = self._order()
        for page in batched(order, PAGE):
            self._keep(page, read)
            for job, _ in page:
                if self._taken.get(job, 0.0) < began:
                    yield job, partial(_same, read[job][1] if job in read else None)

    def pending_slots(self) -> dict[str, int]:
        """The slots of each pending job whose record still exists, in lease order. On records they come from the kept
        jobs, and only a job with a new score is read."""
        if not on_records(self.client):
            return {job: slots for job, (slots, _) in self.slots(self.pending()).items()}
        order, read = self._order()
        self._keep(order, read)
        return {job: read[job][1].requirement.slots for job, _ in order if job in read}

    def _keep(self, order: Sequence[tuple[str, float]], read: dict[str, tuple[float, Job]]) -> None:
        """Read the jobs of order that read does not hold yet and add them to it, each with its score."""
        unread = [(job, score) for job, score in order if job not in read]
        for (job, score), record in zip(unread, list(self.jobs([job for job, _ in unread]))):
            if record is not None:
                read[job] = (score, record)

    def _order(self) -> tuple[list[tuple[str, float]], dict[str, tuple[float, Job]]]:
        """The pending jobs with their scores, and those of them read before at the score they have now. What a Job
        holds of a pending record changes only together with its score. A lost connection drops all that was kept; what a
        walk from before it keeps names the old count of cuts, so the next walk drops that too."""
        cuts = self.client.cuts()
        since, before = self._read
        if cuts != since:
            self.client.forget()
            before = {}
        order = self.client.zrange(_key("pending"), 0, -1, withscores=True)
        read = {job: before[job] for job, score in order if job in before and before[job][0] == score}
        self._read = cuts, read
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

    def held(self, jobs: Mapping[str, str]) -> dict[str, str]:
        """Return the entries whose job still has a record, whatever its state, all read at once."""
        states = self.states([*jobs.values()]) if jobs else []
        return {ref: job for (ref, job), state in zip(jobs.items(), states) if state is not None}

    def token(self, job: str) -> str:
        return str(self.client.hget(_job(job), "token") or "")

    def claim(
        self,
        job: Job,
        worker: str,
        token: str,
        expires_ms: int,
        leased_ms: int,
        memory_bytes: int = resources.UNBOUNDED,
    ) -> bool:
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
        ]
        if not on_records(self.client):
            return bool(self._claim(keys=keys, args=args))
        won = bool(self._claim(keys=keys, args=args, ahead=self._held()))
        if won:
            now = time.monotonic()
            self._taken = {name: at for name, at in self._taken.items() if at > now - TAKEN_S} | {job.id: now}
        return won

    def _held(self) -> list[str]:
        """The records of every leased job, which a claim adds up."""
        return [_job(job) for job in self.leased()]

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

    def offer(self, worker: str, free_slots: int, at_ms: int) -> None:
        """Record the free slots a worker offered on its latest lease poll and when."""
        with in_turn(self.client, self.turn):
            self.client.hset(_key("offers"), worker, f"{free_slots} {at_ms}")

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

    def reap(self, job: Job, now_ms: int, requeues: int, retention_ms: int = RETENTION_MS) -> str:
        """Requeue an expired lease at the front of its class, FRONT ahead of every job that was not reaped, while
        attempts remain, its record kept with no expiry, else mark it lost, its record and its head's done set
        expiring retention_ms later; empty when it no longer expired."""
        keys = [
            _job(job.id),
            _key("leased"),
            _key("pending"),
            _key("seq"),
            _head(job.head, "leased"),
            _head(job.head, "pending"),
            _head(job.head, "done"),
        ]
        return str(self._reap(keys=keys, args=[job.id, now_ms, requeues, LOST, retention_ms]))

    def retry(self, job: Job) -> bool:
        """Move a finished job back to pending with one more attempt, its record kept with no expiry and the finished
        attempt's lease times, worker and outcome appended to its lease history in the same script; False when it is
        not finished."""
        keys = [_job(job.id), _key("pending"), _key("seq"), _head(job.head, "done"), _head(job.head, "pending")]
        return bool(self._retry(keys=keys, args=[job.id]))

    def undrained(self) -> list[str]:
        """Return the jobs the old global done set still names; no transition adds to it any more."""
        return list(self.client.smembers(_key("done")))

    def drain(self, jobs: Sequence[str], retention_ms: int = RETENTION_MS) -> int:
        """Remove each job from the old global done set, its record and its head's done set expiring retention_ms later
        when the record is done or lost, and return how many expire; the heads are read in one pipeline and the
        scripts run in another, neither opening a transaction."""
        pipe = self.client.pipeline(transaction=False)
        for job in jobs:
            pipe.hget(_job(job), "head")
        heads = pipe.execute()
        pipe = self.client.pipeline(transaction=False)
        for job, head in zip(jobs, heads):
            keys = [_job(job), _key("done"), _head(head or "", "done")]
            self._drain(keys=keys, args=[job, retention_ms], client=pipe)
        return sum(pipe.execute())

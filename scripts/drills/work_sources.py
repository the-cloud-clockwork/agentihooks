import asyncio
import hashlib
import json
import sys
import time
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import batched
from typing import Any, cast

from nats.errors import TimeoutError as BusTimeout
from nats.js.errors import APIError, NotFoundError

from scripts.drills.work_backups import change_bound, milliseconds
from scripts.events import nats_batch, nats_names, nats_payload
from scripts.events.config import SCOPED_STATE_BUCKETS
from scripts.events.nats_scope import discover_swarms
from scripts.events.nats_state import IMPORT_PENDING, REVISION, REVISION_BASE
from scripts.events.resource_names import legacy_stream_name
from scripts.events.subjects import stream_name, subject
from scripts.hive import presence
from scripts.inbox.store import CLOSED, ROW_BATCH
from scripts.inbox.store import PREFIX as INBOX
from scripts.swarm import naming
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import PREFIX

Record = dict[str, Any]
TIMESTAMPS: ContextVar[bool] = ContextVar("drill_timestamps", default=False)
FIELDS = (
    "task_generation",
    "hive",
    "state",
    "owner",
    "name",
    "generation",
    "execution",
    "claim_key",
    "claim_revision",
    "task",
    "attempt",
    "expires_ms",
    "heartbeat_ms",
)
LIST_S = 30
OVERLAP = 1_000
ROUNDS = 3
RATE = 8 << 20
SPAN = 4_096


class Unreadable(RuntimeError):
    pass


@contextmanager
def timed(step: str) -> Generator[None, None, None]:
    """Says on stderr that step starts and, once it ended or failed, its wall and processor seconds."""
    begun, worked = time.perf_counter(), time.process_time()
    print(f"{step}: started", file=sys.stderr, flush=True)
    try:
        yield
    finally:
        wall, processor = time.perf_counter() - begun, time.process_time() - worked
        print(f"{step}: {wall:.1f} s, {processor:.1f} s of processor", file=sys.stderr, flush=True)


async def read_step[T](step: str, operation: Callable[..., Awaitable[T]], *args: Any) -> T:
    with timed(step):
        attempt = 1
        while True:
            try:
                return await operation(*args)
            except BusTimeout:
                if attempt == 3:
                    raise
                attempt += 1
                print(f"{step}: timeout; retry {attempt}/3", file=sys.stderr, flush=True)


@contextmanager
def reading(source: str) -> Generator[None, None, None]:
    """Any failure inside raised as one that names the source; the innermost name wins."""
    try:
        with timed(source):
            yield
    except Unreadable:
        raise
    except (Exception, SystemExit) as error:
        raise Unreadable(f"the {source} could not be read: {type(error).__name__}: {error}") from error


def work(kind: str, swarm: str, key: str, fields: Record) -> Record:
    return {
        "id": json.dumps([swarm, kind, key], separators=(",", ":")),
        "kind": kind,
        "swarm": swarm,
        "key": key,
        **fields,
    }


def observed(fields: Record, changed: Any) -> Record:
    return {**fields, "changed_ms": milliseconds(changed)} if TIMESTAMPS.get() else fields


def event_summary(raw: Record) -> Record:
    return observed(
        {name: raw[name] for name in ("id", "type", "swarm", "key", "version", "author")}
        | {
            "cause": raw.get("cause"),
            "data": {name: raw["data"][name] for name in FIELDS if name in raw["data"]},
        },
        raw.get("changed_ms", raw.get("time")),
    )


async def inventory(js: Any) -> dict[str, Any]:
    offset = 0
    result: dict[str, Any] = {}
    while True:
        page = await js.streams_info_iterator(offset=offset)
        for info in page:
            result[info.config.name] = info
        offset += len(page.streams)
        if offset >= page.total:
            return result
        if not page.streams:
            raise RuntimeError("NATS stream inventory did not advance")


async def messages(js: Any, info: Any) -> list[Any]:
    async def read(sequence: int) -> Any:
        try:
            return await js.get_msg(info.config.name, sequence)
        except NotFoundError:
            return None

    result: list[Any] = []
    end = info.state.last_seq + 1
    for begin in range(max(1, info.state.first_seq), end, nats_batch.READERS):
        page = range(begin, min(begin + nats_batch.READERS, end))
        result.extend(row for row in await asyncio.gather(*map(read, page)) if row is not None)
    if len(result) != info.state.messages:
        raise RuntimeError(f"NATS stream changed during capture: {info.config.name}")
    return result


async def listed(js: Any, stream: str, wanted: str) -> tuple[dict[str, int], int]:
    """The messages each subject under wanted holds, and the last sequence of the stream when its first page was read.
    Pages overlap, because a subject that goes meanwhile moves the ones after it forward."""
    found: dict[str, int] = {}
    begin, last = 0, 0
    while True:
        asked = json.dumps({"subjects_filter": wanted, "offset": begin}).encode()
        answer = await js._nc.request(f"{js._prefix}.STREAM.INFO.{stream}", asked, timeout=LIST_S)
        page: Record = json.loads(answer.data)
        if error := page.get("error"):
            raise APIError.from_error(error)
        last = last or page["state"]["last_seq"]
        subjects: dict[str, int] = page["state"].get("subjects") or {}
        found |= subjects
        end = begin + len(subjects)
        if not subjects or end >= page["total"]:
            return found, last
        begin = max(end - OVERLAP, begin + 1)


async def readable(js: Any, stream: str, names: list[str]) -> dict[str, nats_batch.Last]:
    """The last message of each of names that holds one, in their order. More than READERS come through one consumer,
    because the servers of a cluster make consumers one after the other for everybody. They send RATE bytes a second,
    since the hub's login may not confirm on these streams what a consumer sends."""
    with timed(f"state transfer of {stream}"):
        if len(names) > nats_batch.READERS:
            result = await nats_batch.last_per_subject(js, stream, names, rate=RATE)
        else:
            found = zip(names, await nats_batch.one_by_one(js, stream, names), strict=True)
            result = {name: last for name, last in found if last is not None}
        return {name: result[name] for name in names if name in result}


async def latest(js: Any, stream: str) -> dict[str, nats_batch.Last]:
    """The last message of every listed key. A delete takes a key's name out of the stream, so a key that reads empty
    is read again and then looked up in a new listing: gone, it ended during the read; still listed after every round,
    it is lost."""
    with timed(f"state listing of {stream}"):
        subjects = list((await listed(js, stream, ">"))[0])
    result = await readable(js, stream, subjects)
    unread: list[str] = [name for name in subjects if name not in result and "._chunks." not in name]
    for _ in range(ROUNDS):
        if not unread:
            break
        result.update(await readable(js, stream, unread))
        with timed(f"state listing of {stream}"):
            standing = (await listed(js, stream, ">"))[0]
        unread = [name for name in unread if name not in result and name in standing]
    if unread:
        raise RuntimeError(f"NATS stream lost {len(unread)} listed keys during capture: {stream}")
    return result


async def filtered(js: Any, stream: str, wanted: str) -> list[Any]:
    subjects, last = await listed(js, stream, wanted)
    gate = asyncio.Semaphore(nats_batch.READERS)

    async def read(begin: int) -> list[Any]:
        rows: list[Any] = []
        end = min(begin + SPAN, last + 1)
        async with gate:
            while begin < end:
                try:
                    message = await js.get_msg(stream, begin, subject=wanted, next=True)
                except NotFoundError:
                    break
                if message.seq >= end:
                    break
                rows.append(message)
                begin = message.seq + 1
        return rows

    pages = await asyncio.gather(*(read(begin) for begin in range(1, last + 1, SPAN)))
    result = [row for page in pages for row in page]
    if len(result) != sum(subjects.values()):
        raise RuntimeError(f"NATS stream changed during capture: {stream}")
    return result


async def bucket(js: Any, info: Any, swarm: str, name: str) -> dict[str, Record]:
    metadata: Record = info.config.metadata or {}
    if metadata.get(IMPORT_PENDING):
        raise RuntimeError("scoped state migration is incomplete")
    prefix = subject(swarm, "state", name) + "."
    held = await latest(js, info.config.name)
    stamps: list[int | None] = []

    async def chunk(key: str) -> bytes:
        found = held.get(prefix + key) or (await nats_batch.one_by_one(js, info.config.name, [prefix + key]))[0]
        if found is None:
            raise ValueError(f"state page {key!r} is missing")
        stamps.append(getattr(found, "changed_ms", None))
        return found.data

    result: dict[str, Any] = {}
    with timed(f"state decode of {name} of {swarm}"):
        for address, message in held.items():
            if not address.startswith(prefix):
                raise ValueError(f"unexpected state subject in {info.config.name}")
            key = address[len(prefix) :]
            headers = message.headers
            if key.startswith("_chunks.") or headers.get("KV-Operation") in {"DEL", "PURGE"}:
                continue
            stamps[:] = [getattr(message, "changed_ms", None)]
            value = await nats_payload.decode(chunk, message.data)
            changed = max(cast(list[int], stamps)) if all(stamp is not None for stamp in stamps) else None
            result[key] = observed(
                {
                    "revision": int(headers.get(REVISION, int(metadata.get(REVISION_BASE, 0)) + message.seq)),
                    "value": value,
                },
                changed,
            )
    return result


async def bus_sources(js: Any, redis: Any, swarms: list[str] | None) -> Record:
    infos = await read_step("stream inventory", inventory, js)
    if swarms is None:
        with reading("swarm index"):
            indexed = set(redis.smembers(f"{PREFIX}:index"))
        swarms_found = set(await read_step("swarm discovery", discover_swarms, js)) | indexed
    else:
        swarms_found = set(swarms)
    names = sorted(swarms_found)
    if not names:
        raise ValueError("no scoped swarms found")
    result: Record = {
        "swarms": names,
        "captured_ms": presence.now_ms(),
        "all_swarms": swarms is None,
        "streams": {},
        "buckets": {},
        "events": [],
        "dead": {},
    }
    for name, info in sorted(infos.items()):
        result["streams"][name] = {
            "messages": info.state.messages,
            "first_seq": info.state.first_seq,
            "last_seq": info.state.last_seq,
        }
    for swarm in names:
        result["buckets"][swarm] = {}
        for name in SCOPED_STATE_BUCKETS:
            stream = await read_step(
                f"state stream {name} of {swarm}",
                nats_names.read_stream,
                js,
                stream_name(swarm, f"STATE_{name}"),
                legacy_stream_name(swarm, f"STATE_{name}"),
            )
            result["buckets"][swarm][name] = await read_step(
                f"state {name} of {swarm}", bucket, js, infos[stream], swarm, name
            )
        for family in ("EVENTS", "DEAD"):
            stream = await read_step(
                f"{family.lower()} stream of {swarm}",
                nats_names.read_stream,
                js,
                stream_name(swarm, family),
                legacy_stream_name(swarm, family),
            )
            found = (
                await read_step(f"dead letters of {swarm}", messages, js, infos[stream])
                if family == "DEAD"
                else await read_step(
                    f"execution events of {swarm}", filtered, js, stream, subject(swarm, "events", "execution") + ".>"
                )
            )
            rows = [
                observed(json.loads(message.data), milliseconds(getattr(message, "time", None))) for message in found
            ]
            if family == "DEAD":
                letters = sorted({row["id"] for row in rows if row["type"] == "dead_lettered"})
                result["dead"][stream] = {**result["streams"][stream], "count": len(letters), "ids": letters}
                if TIMESTAMPS.get():
                    result["dead"][stream]["changed_ms"] = {
                        row["id"]: row.get("changed_ms") for row in rows if row["type"] == "dead_lettered"
                    }
            else:
                result["events"].extend(event_summary(row) for row in rows if row["type"].startswith("execution."))
    return result


def publication_work(sources: Record) -> list[Record]:
    events = {(row["swarm"], hashlib.sha256(row["id"].encode()).hexdigest()): row for row in sources["events"]}
    result: list[Record] = []
    for swarm, buckets in sources["buckets"].items():
        for key, entry in buckets["hive-executions"].items():
            fields: Record = observed({"state": "sent", "revision": entry["revision"]}, entry.get("changed_ms"))
            if event := events.get((swarm, key)):
                fields.update(event["data"], execution=event["key"], generation=event["version"], event=event["id"])
            result.append(work("hive-executions", swarm, key, fields))
    return result


def execution_work(starts: list[Record]) -> list[Record]:
    indexed = {(row["swarm"], row["key"], row["version"]): row for row in starts}
    return [
        work(
            "execution",
            swarm,
            json.dumps([key, generation]),
            observed(
                {**row["data"], "state": "started", "execution": key, "generation": generation}, row.get("changed_ms")
            ),
        )
        for (swarm, key, generation), row in indexed.items()
    ]


def settle_exited(records: list[Record], events: list[Record]) -> None:
    exited = {(row["swarm"], row["key"], row["version"]): row for row in events if row["type"] == "execution.exited"}
    for row in records:
        event = exited.get((row["swarm"], row.get("execution"), row.get("generation")))
        if event is not None:
            if TIMESTAMPS.get() and row.get("state") != "settled":
                row["prior_state"] = row.get("state")
                row["changed_ms"] = change_bound(row.get("changed_ms"), event.get("changed_ms"))
            row["state"] = "settled"


def state_work(sources: Record) -> tuple[list[Record], list[Record], Record]:
    records: list[Record] = []
    starts: dict[str, Record] = {}
    summaries: Record = {}
    for swarm, buckets in sources["buckets"].items():
        summaries[swarm] = {}
        for name, entries in buckets.items():
            summaries[swarm][name] = {}
            for key, entry in entries.items():
                fields, start = state_fields(name, entry["value"])
                fields = observed(fields, entry.get("changed_ms"))
                if start is not None and TIMESTAMPS.get():
                    start = observed(start, entry.get("changed_ms"))
                summaries[swarm][name][key] = {"revision": entry["revision"], **fields}
                if start:
                    starts[start["id"]] = start
                if name in {"execution-starts", "spoke-work", "spoke-pending"}:
                    records.append(work(name, swarm, key, {"revision": entry["revision"], **fields}))
        for row in summaries[swarm][presence.BUCKET].values():
            row["lost"] = row.get("expires_ms", 0) <= sources["captured_ms"]
    for row in sources["events"]:
        if row["type"] == "execution.started":
            starts[row["id"]] = row
    ordered = sorted(starts.values(), key=lambda row: row["id"])
    records.extend(publication_work(sources))
    records.extend(execution_work(ordered))
    settle_exited(records, sources["events"])
    return records, ordered, summaries


def state_fields(name: str, value: bytes) -> tuple[Record, Record | None]:
    if name == "hive-executions":
        return {"state": value.decode()}, None
    raw = json.loads(value)
    if name == "execution-starts":
        if raw is None:
            return {"state": "reserved"}, None
        summary = event_summary(raw)
        return {
            **summary["data"],
            "state": "started",
            "execution": summary["key"],
            "generation": summary["version"],
            "owner": summary["data"].get("hive", ""),
        }, summary
    if not raw:
        return {"state": "settled"}, None
    fields = {key: raw[key] for key in FIELDS if key in raw}
    start: Record | None = None
    if "event" in raw:
        event = event_summary(raw["event"])
        fields.update({key: value for key, value in event["data"].items() if key not in {"state", "owner"}})
        fields.update(
            {"event": event["id"], "task": event["data"].get("task", event["key"]), "generation": event["version"]}
        )
        if event["type"].startswith("execution."):
            fields.update(execution=event["key"], owner=event["data"].get("hive", ""))
        if event["type"] == "execution.started":
            start = event
    return fields, start


def task_fields(task: Record, claim: Record | None) -> tuple[Record, bool]:
    state = "done" if task.get("done") else task.get("state", "claimed")
    fields = {"state": state, "owner": task.get("claimed_by", ""), "generation": task.get("claim_generation", 0)}
    if claim is None or state == "done":
        return fields, False
    if not task or claim["generation"] > fields["generation"]:
        return {**fields, **claim}, True
    if claim["owner"] != fields["owner"]:
        fields["former"] = claim
    return fields, False


def redis_tasks(redis: Any, swarm: str, tasks: list[Record]) -> tuple[list[Record], Record]:
    prefix = f"{PREFIX}:{swarm}:claim:"
    claims: dict[str, Record] = {}
    held = (key for key in redis.scan_iter(match=prefix + "*") if ":" not in key[len(prefix) :])
    for some in batched(held, ROW_BATCH):
        with redis.pipeline(transaction=False) as pipe:
            for key in some:
                pipe.get(key)
                pipe.get(key + ":generation")
            answers = pipe.execute()
        for key, owner, generation in zip(some, answers[::2], answers[1::2], strict=True):
            if owner:
                claims[key[len(prefix) :]] = {"owner": owner, "generation": int(generation or 0)}
    indexed = {task["id"]: task for task in tasks}
    result: list[Any] = []
    for key in sorted(indexed.keys() | claims.keys()):
        task = indexed.get(key, {})
        fields, claimed = task_fields(task, claims.get(key))
        if TIMESTAMPS.get():
            changes = (
                [milliseconds(task.get("changed_ms", task.get("updated_at", task.get("updated_ms"))))] if task else []
            )
            if claimed:
                changes.extend((redis.changed_ms(prefix + key), redis.changed_ms(prefix + key + ":generation")))
            fields["changed_ms"] = change_bound(*changes)
        result.append(work("task", swarm, key, fields))
    reclaims = {
        name: {
            key: value
            for key, value in json.loads(raw).items()
            if key in {"task", "action", "reason", "generation", "continue_from"}
        }
        for name, raw in redis.hgetall(f"{PREFIX}:{swarm}:reclaims").items()
    }
    if TIMESTAMPS.get():
        changed = redis.changed_ms(f"{PREFIX}:{swarm}:reclaims")
        for reclaim in reclaims.values():
            reclaim["changed_ms"] = changed
    return result, reclaims


def inbox_items(redis: Any, hives: set[str]) -> list[dict[str, str]]:
    heads = [f"{INBOX}:item:", *(f"{ROOT}:hive:{hive}:inbox:item:" for hive in hives)]
    keys = sorted(key for head in heads for key in redis.scan_iter(match=head + "*"))
    rows: list[dict[str, str]] = []
    for begin in range(0, len(keys), ROW_BATCH):
        with redis.pipeline(transaction=False) as pipe:
            for key in keys[begin : begin + ROW_BATCH]:
                pipe.hgetall(key)
            for key, row in zip(keys[begin : begin + ROW_BATCH], pipe.execute(), strict=True):
                if row:
                    rows.append(observed(row, redis.changed_ms(key)) if TIMESTAMPS.get() else row)
    return rows


def inbox_work(redis: Any, sources: Record) -> list[Record]:
    found: dict[str, Record] = {}
    members = {swarm: set(redis.hgetall(f"{PREFIX}:{swarm}:agents")) for swarm in sources["swarms"]}
    codes = {redis.hget(f"{PREFIX}:{swarm}:config", "code"): swarm for swarm in sources["swarms"]}
    for swarm, buckets in sources["buckets"].items():
        for entry in buckets["inbox"].values():
            raw = json.loads(entry["value"])
            if raw.get("type") != "inbox.sent":
                continue
            found[raw["id"]] = work(
                "inbox",
                swarm,
                raw["id"],
                observed({"state": "pending", "owner": raw["key"], "source": "nats"}, entry.get("changed_ms")),
            )
    hives = {hive for buckets in sources["buckets"].values() for hive in buckets["hive-presence"]}
    for raw in inbox_items(redis, hives):
        address = raw["address"]
        swarm = next(
            (name for name in sources["swarms"] if address.endswith("@" + name) or address in members[name]), ""
        )
        if not swarm and (agent := cast(Any, naming).parse(address)):
            swarm = codes.get(agent.code, "")
        swarm = swarm or found.get(raw["id"], {}).get("swarm", "")
        if not swarm and not sources["all_swarms"]:
            continue
        state = "settled" if raw["state"] in CLOSED else raw["state"]
        found[raw["id"]] = work(
            "inbox",
            swarm,
            raw["id"],
            observed({"state": state, "owner": address, "source": "redis"}, raw.get("changed_ms")),
        )
    return sorted(found.values(), key=lambda row: row["id"])

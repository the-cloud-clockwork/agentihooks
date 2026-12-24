import hashlib
import json
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, cast

from nats.js.errors import NotFoundError

from scripts.events import nats_names, nats_payload
from scripts.events.config import SCOPED_STATE_BUCKETS
from scripts.events.nats_scope import discover_swarms
from scripts.events.nats_state import IMPORT_PENDING, REVISION, REVISION_BASE
from scripts.events.resource_names import legacy_stream_name
from scripts.events.subjects import stream_name, subject
from scripts.hive import presence
from scripts.inbox.store import CLOSED
from scripts.swarm.store import PREFIX

Record = dict[str, Any]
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


class Unreadable(RuntimeError):
    pass


@contextmanager
def reading(source: str) -> Generator[None, None, None]:
    """Any failure inside raised as one that names the source; the innermost name wins."""
    try:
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


def event_summary(raw: Record) -> Record:
    return {name: raw[name] for name in ("id", "type", "swarm", "key", "version", "author")} | {
        "cause": raw.get("cause"),
        "data": {name: raw["data"][name] for name in FIELDS if name in raw["data"]},
    }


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
    result: list[Any] = []
    for sequence in range(max(1, info.state.first_seq), info.state.last_seq + 1):
        try:
            result.append(await js.get_msg(info.config.name, sequence))
        except NotFoundError:
            continue
    if len(result) != info.state.messages:
        raise RuntimeError(f"NATS stream changed during capture: {info.config.name}")
    return result


async def bucket(js: Any, info: Any, swarm: str, name: str) -> dict[str, Record]:
    metadata: Record = info.config.metadata or {}
    if metadata.get(IMPORT_PENDING):
        raise RuntimeError("scoped state migration is incomplete")
    prefix = subject(swarm, "state", name) + "."
    latest = {message.subject: message for message in await messages(js, info)}

    async def chunk(key: str) -> bytes:
        return latest[prefix + key].data

    result: dict[str, Any] = {}
    for address, message in latest.items():
        if not address.startswith(prefix):
            raise ValueError(f"unexpected state subject in {info.config.name}")
        key = address[len(prefix) :]
        headers: Record = message.headers or {}
        if key.startswith("_chunks.") or headers.get("KV-Operation") in {"DEL", "PURGE"}:
            continue
        value = await nats_payload.decode(chunk, message.data)
        result[key] = {
            "revision": int(headers.get(REVISION, int(metadata.get(REVISION_BASE, 0)) + message.seq)),
            "value": value,
        }
    return result


async def bus_sources(js: Any, redis: Any, swarms: list[str] | None) -> Record:
    infos = await inventory(js)
    if swarms is None:
        with reading("swarm index"):
            indexed = set(redis.smembers(f"{PREFIX}:index"))
        swarms_found = set(await discover_swarms(js)) | indexed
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
            stream = await cast(Any, nats_names).existing_stream(
                js, stream_name(swarm, f"STATE_{name}"), legacy_stream_name(swarm, f"STATE_{name}")
            )
            result["buckets"][swarm][name] = await bucket(js, infos[stream], swarm, name)
        for family in ("EVENTS", "DEAD"):
            stream = await cast(Any, nats_names).existing_stream(
                js, stream_name(swarm, family), legacy_stream_name(swarm, family)
            )
            rows = [json.loads(message.data) for message in await messages(js, infos[stream])]
            if family == "DEAD":
                letters = sorted({row["id"] for row in rows if row["type"] == "dead_lettered"})
                result["dead"][stream] = {**result["streams"][stream], "count": len(letters), "ids": letters}
            else:
                result["events"].extend(event_summary(row) for row in rows if row["type"].startswith("execution."))
    return result


def publication_work(sources: Record) -> list[Record]:
    events = {(row["swarm"], hashlib.sha256(row["id"].encode()).hexdigest()): row for row in sources["events"]}
    result: list[Record] = []
    for swarm, buckets in sources["buckets"].items():
        for key, entry in buckets["hive-executions"].items():
            fields: Record = {"state": "sent", "revision": entry["revision"]}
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
            {**row["data"], "state": "started", "execution": key, "generation": generation},
        )
        for (swarm, key, generation), row in indexed.items()
    ]


def settle_exited(records: list[Record], events: list[Record]) -> None:
    exited = {(row["swarm"], row["key"], row["version"]) for row in events if row["type"] == "execution.exited"}
    for row in records:
        if (row["swarm"], row.get("execution"), row.get("generation")) in exited:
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


def redis_tasks(redis: Any, swarm: str, tasks: list[Record]) -> tuple[list[Record], Record]:
    prefix = f"{PREFIX}:{swarm}:claim:"
    claims: dict[str, Record] = {}
    for key in redis.scan_iter(match=prefix + "*"):
        if key.endswith(":generation"):
            continue
        if owner := redis.get(key):
            claims[key[len(prefix) :]] = {"owner": owner, "generation": int(redis.get(key + ":generation") or 0)}
    indexed = {task["id"]: task for task in tasks}
    result: list[Any] = []
    for key in sorted(indexed.keys() | claims.keys()):
        task = indexed.get(key, {})
        state = "done" if task.get("done") else task.get("state", "claimed")
        fields = {"state": state, "owner": task.get("claimed_by", ""), "generation": task.get("claim_generation", 0)}
        if state != "done":
            fields.update(claims.get(key, {}))
        result.append(work("task", swarm, key, fields))
    reclaims = {
        name: {
            key: value
            for key, value in json.loads(raw).items()
            if key in {"task", "action", "reason", "generation", "continue_from"}
        }
        for name, raw in redis.hgetall(f"{PREFIX}:{swarm}:reclaims").items()
    }
    return result, reclaims


def inbox_work(redis: Any, sources: Record) -> list[Record]:
    found: dict[str, Record] = {}
    members = {swarm: set(redis.hgetall(f"{PREFIX}:{swarm}:agents")) for swarm in sources["swarms"]}
    for swarm, buckets in sources["buckets"].items():
        for entry in buckets["inbox"].values():
            raw = json.loads(entry["value"])
            if raw.get("type") != "inbox.sent":
                continue
            found[raw["id"]] = work(
                "inbox", swarm, raw["id"], {"state": "pending", "owner": raw["key"], "source": "nats"}
            )
    for key in sorted(redis.scan_iter(match="*:inbox:item:*")):
        raw = redis.hgetall(key)
        if not raw:
            raise RuntimeError("inbox item expired during snapshot")
        address = raw["address"]
        swarm = next(
            (name for name in sources["swarms"] if address.endswith("@" + name) or address in members[name]), ""
        )
        swarm = swarm or found.get(raw["id"], {}).get("swarm", "")
        if not swarm and not sources["all_swarms"]:
            continue
        state = "settled" if raw["state"] in CLOSED else raw["state"]
        found[raw["id"]] = work("inbox", swarm, raw["id"], {"state": state, "owner": address, "source": "redis"})
    return sorted(found.values(), key=lambda row: row["id"])

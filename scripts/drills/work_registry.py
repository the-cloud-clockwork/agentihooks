import json
from collections.abc import Awaitable, Callable
from typing import Any, cast

from nats.js.errors import KeyNotFoundError

from scripts.drills.work_sources import FIELDS, Record, work
from scripts.events import nats_payload, state
from scripts.events.redis_state import RedisStateStore
from scripts.swarm import fencing
from scripts.swarm.store import PREFIX
from scripts.tick.adapters.records_redis import RedisRecords


def legacy_registry(redis: Any, swarm: str) -> Record:
    return {
        section: {key: json.loads(raw) for key, raw in redis.hgetall(f"{PREFIX}:{swarm}:{part}").items()}
        for section, part in fencing.HASHES.items()
        if section in {"executions", "archive"}
    }


async def archived_registry(document: Record, read: Callable[[str], Awaitable[Record | None]]) -> Record:
    rows = dict(document.get("archive", {}))
    seen = set(rows)
    references: set[str] = set()
    reference = document.get("archive_ref", "")
    while reference:
        if reference in references:
            raise ValueError("cyclic execution archive reference")
        references.add(reference)
        chunk = await read(reference)
        if chunk is None:
            raise ValueError("referenced execution archive is unavailable")
        rows.update({key: row for key, row in chunk["rows"].items() if key not in seen})
        seen.update(chunk["rows"])
        seen.update(chunk["removed"])
        reference = chunk["parent"]
    return {**rows, **document.get("executions", {})}


def registry_work(swarm: str, rows: Record) -> list[Record]:
    result: list[Record] = []
    for key, raw in sorted(rows.items()):
        execution = raw.get("execution_id") or key
        fields = {name: raw[name] for name in FIELDS if name in raw}
        fields["execution"] = execution
        if fields["state"] in {"ended", "finished"}:
            fields["state"] = "settled"
        result.append(work("live-execution", swarm, json.dumps([execution, fields["generation"]]), fields))
    return result


async def registry_sources(js: Any, redis: Any, swarms: list[str]) -> dict[str, list[Record]]:
    backend = state.backend()
    kv = await js.key_value(fencing.BUCKET) if backend == "bus" else None
    states = RedisStateStore(redis, fencing.BUCKET)

    async def chunk(key: str) -> bytes:
        entry = await cast(Any, kv).get(key)
        return cast(bytes, entry.value)

    async def read(key: str) -> Record | None:
        if kv is None:
            entry = states.get(key)
            return json.loads(entry.value) if entry is not None else None
        try:
            raw = await chunk(key)
        except KeyNotFoundError:
            return None
        return json.loads(await nats_payload.decode(chunk, raw))

    result: dict[str, list[Record]] = {}
    port = RedisRecords(redis)
    for swarm in swarms:
        if backend == "redis" and port.layout(swarm) == fencing.RECORDS:
            sections = port.sections(swarm, ("executions", "archive"))
            document = {section: {key: row.value for key, row in rows.items()} for section, rows in sections.items()}
        else:
            document = await read(swarm)
            if document is None:
                document = legacy_registry(redis, swarm)
        result[swarm] = registry_work(swarm, await archived_registry(document, read))
    return result

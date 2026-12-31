import argparse
import asyncio
import importlib
import json
import sys
from pathlib import Path
from time import time_ns
from typing import Any, cast

import nats

from scripts.drills.work_backups import RecordsSet, milliseconds, select_set, set_interval
from scripts.drills.work_compare import compare_snapshots, summary
from scripts.drills.work_registry import registry_sources
from scripts.drills.work_sources import (
    TIMESTAMPS,
    bus_sources,
    inbox_work,
    read_step,
    reading,
    redis_tasks,
    settle_exited,
    state_work,
    timed,
)
from scripts.events import nats as nats_bus
from scripts.events.config import BusConfig
from scripts.swarm import store
from scripts.swarm_ledger import ledger

SNAPSHOT_S = 300


def task_rows(swarm: str) -> list[dict[str, Any]]:
    if not TIMESTAMPS.get():
        return cast(list[dict[str, Any]], ledger.resource(swarm, "tasks", collection=True))
    data = cast(
        dict[str, Any],
        cast(Any, ledger).retried(
            lambda: ledger.client(swarm).request(swarm, "export", {"since": 0, "parts": ["tasks", "_meta"]}),
            ledger.REMOTE_READ_ATTEMPTS,
        )["data"],
    )
    meta = data.get("_meta", {})
    changes: dict[str, int] = {}
    entries = (
        *((path, stamp.get("at")) for path, stamp in meta.get("stamps", {}).items()),
        *((event.get("target", ""), event.get("at")) for event in meta.get("events", [])),
    )
    for path, at in entries:
        parts = path.split("/", 2)
        changed = milliseconds(at)
        if len(parts) >= 2 and parts[0] == "tasks" and changed is not None:
            changes[parts[1]] = max(changes.get(parts[1], 0), changed)
    return [{**row, "changed_ms": changes.get(row["id"])} for row in data["tasks"]]


async def snapshot(
    js: Any,
    redis: Any,
    *,
    swarms: list[str] | None = None,
    tasks: dict[str, list[dict[str, Any]]] | None = None,
    backup: RecordsSet | None = None,
) -> dict[str, Any]:
    if backup is not None:
        return await mixed_snapshot(js, backup, swarms=swarms, tasks=tasks)
    observations = {}
    async with asyncio.timeout(SNAPSHOT_S):
        began = time_ns() // 1_000_000
        with reading("NATS streams and state"):
            sources = await bus_sources(js, redis, swarms)
            records, starts, buckets = state_work(sources)
        observations["bus"] = {"started_ms": began, "ended_ms": time_ns() // 1_000_000}
        with reading("inbox items and agents"):
            records.extend(inbox_work(redis, sources))
        with reading("execution registry"):
            registry = await read_step("registry records", registry_sources, js, redis, sources["swarms"])
        reclaims = {}
        for swarm in sources["swarms"]:
            began = time_ns() // 1_000_000
            with reading(f"ledger tasks of {swarm}"):
                rows = tasks[swarm] if tasks is not None else task_rows(swarm)
            observations[f"ledger:{swarm}"] = {"started_ms": began, "ended_ms": time_ns() // 1_000_000}
            with reading(f"claims and reclaims of {swarm}"):
                claims, reclaimed = redis_tasks(redis, swarm, rows)
            records.extend(claims)
            claims_by_owner: dict[tuple[str | None, str | None], dict[str, Any]] = {}
            for claim in claims:
                task = claim["key"]
                claims_by_owner.setdefault((task, claim.get("owner")), claim)
                if former := claim.get("former"):
                    claims_by_owner.setdefault((task, former["owner"]), former)
            for row in registry[swarm]:
                claim = claims_by_owner.get((row.get("task"), row.get("name")))
                if claim is not None:
                    row["task_generation"] = claim["generation"]
            records.extend(registry[swarm])
            reclaims[swarm] = reclaimed
        settle_exited(records, sources["events"])
        return {
            **({"observations": observations} if TIMESTAMPS.get() else {}),
            "version": 1,
            "captured_ms": sources["captured_ms"],
            "swarms": sources["swarms"],
            "streams": sources["streams"],
            "buckets": buckets,
            "starts": starts,
            "events": sources["events"],
            "dead": sources["dead"],
            "reclaims": reclaims,
            "registry": registry,
            "work": sorted(records, key=lambda row: row["id"]),
        }


async def mixed_snapshot(
    js: Any, backup: RecordsSet, *, swarms: list[str] | None, tasks: dict[str, list[dict[str, Any]]] | None
) -> dict[str, Any]:
    token = TIMESTAMPS.set(True)
    try:
        result = await snapshot(js, backup, swarms=swarms, tasks=tasks)
        result["observations"]["records"] = backup.interval
        return result
    finally:
        TIMESTAMPS.reset(token)


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    return compare_snapshots(before, after)


async def capture_live(swarms: list[str] | None) -> dict[str, Any]:
    importlib.import_module("hooks.config")

    config = BusConfig.from_environ()
    with reading("swarm store"):
        client = cast(Any, store).redis_client()
    with reading("NATS bus"):
        nc = await cast(Any, nats).connect(
            config.url or nats_bus.DEFAULT_URL,
            **cast(Any, nats_bus).auth_options(config.credentials),
            **nats_bus.connect_options(config),
        )
    try:
        return await snapshot(nc.jetstream(), client, swarms=swarms)
    finally:
        await nc.close()


async def capture_backup(path: Path, swarms: list[str] | None, index: Path) -> dict[str, Any]:
    importlib.import_module("hooks.config")
    config = BusConfig.from_environ()
    with reading("records set"):
        print(f"records set {path.name} ended_ms {set_interval(path)['ended_ms']}", file=sys.stderr, flush=True)
        backup = RecordsSet(path, index=index)
    try:
        with reading("NATS bus"):
            nc = await cast(Any, nats).connect(
                config.url or nats_bus.DEFAULT_URL,
                **cast(Any, nats_bus).auth_options(config.credentials),
                **nats_bus.connect_options(config),
            )
        try:
            return await snapshot(nc.jetstream(), backup, swarms=swarms, backup=backup)
        finally:
            await nc.close()
    finally:
        backup.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read only live swarm work ledger")
    sub = parser.add_subparsers(dest="command", required=True)
    capture = sub.add_parser("snapshot")
    capture.add_argument("--out", type=Path, required=True)
    capture.add_argument("--swarm", action="append")
    capture.add_argument("--records-set", type=Path)
    capture.add_argument("--sets", type=Path)
    capture.add_argument("--before-ms", type=int)
    capture.add_argument("--after-ms", type=int)
    capture.add_argument("--index", type=Path)
    diff = sub.add_parser("compare")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.add_argument("--summary", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "snapshot":
        path = args.records_set
        if args.sets:
            if path is not None:
                parser.error("--records-set and --sets are mutually exclusive")
            path = select_set(args.sets, before_ms=args.before_ms, after_ms=args.after_ms)
        elif args.before_ms is not None or args.after_ms is not None:
            parser.error("set boundaries require --sets")
        if path is not None and args.index is None:
            parser.error("mixed capture requires --index on a writable cluster disk")
        result = asyncio.run(
            capture_backup(path, args.swarm, args.index) if path is not None else capture_live(args.swarm)
        )
        with timed("snapshot file"), args.out.open("x") as output:
            output.write(json.dumps(result, sort_keys=True, indent=2) + "\n")
        return 0
    result = compare(json.loads(args.before.read_text()), json.loads(args.after.read_text()))
    report = summary(result) if args.summary else result
    print(json.dumps(report, sort_keys=True, indent=2))
    if result.get("unproven"):
        return 2
    return int(any(result[key] for key in ("lost", "duplicates", "dead_grew")))


if __name__ == "__main__":
    sys.exit(main())

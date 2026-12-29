import argparse
import asyncio
import importlib
import json
import sys
from pathlib import Path
from typing import Any, cast

import nats

from scripts.drills.work_compare import compare_snapshots
from scripts.drills.work_registry import registry_sources
from scripts.drills.work_sources import (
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


async def snapshot(
    js: Any, redis: Any, *, swarms: list[str] | None = None, tasks: dict[str, list[dict[str, Any]]] | None = None
) -> dict[str, Any]:
    async with asyncio.timeout(SNAPSHOT_S):
        with reading("NATS streams and state"):
            sources = await bus_sources(js, redis, swarms)
            records, starts, buckets = state_work(sources)
        with reading("inbox items and agents"):
            records.extend(inbox_work(redis, sources))
        with reading("execution registry"):
            registry = await read_step("registry records", registry_sources, js, redis, sources["swarms"])
        reclaims = {}
        for swarm in sources["swarms"]:
            with reading(f"ledger tasks of {swarm}"):
                rows = (
                    tasks[swarm]
                    if tasks is not None
                    else cast(list[dict[str, Any]], ledger.resource(swarm, "tasks", collection=True))
                )
            with reading(f"claims and reclaims of {swarm}"):
                claims, reclaimed = redis_tasks(redis, swarm, rows)
            records.extend(claims)
            for row in registry[swarm]:
                claim = next(
                    (
                        claim
                        for claim in claims
                        if claim["key"] == row.get("task") and claim.get("owner") == row.get("name")
                    ),
                    None,
                )
                if claim is not None:
                    row["task_generation"] = claim["generation"]
            records.extend(registry[swarm])
            reclaims[swarm] = reclaimed
        settle_exited(records, sources["events"])
        return {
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read only live swarm work ledger")
    sub = parser.add_subparsers(dest="command", required=True)
    capture = sub.add_parser("snapshot")
    capture.add_argument("--out", type=Path, required=True)
    capture.add_argument("--swarm", action="append")
    diff = sub.add_parser("compare")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    args = parser.parse_args(argv)
    if args.command == "snapshot":
        result = asyncio.run(capture_live(args.swarm))
        with timed("snapshot file"), args.out.open("x") as output:
            output.write(json.dumps(result, sort_keys=True, indent=2) + "\n")
        return 0
    result = compare(json.loads(args.before.read_text()), json.loads(args.after.read_text()))
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(any(result[key] for key in ("lost", "duplicates", "dead_grew")))


if __name__ == "__main__":
    sys.exit(main())

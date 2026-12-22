"""For the master only: gives streams of the swarm's NATS more copies, one stream at a time, each until it is current.

Runs in a hub pod, whose login may update streams:
  kubectl -n agentihooks-swarm exec -i HUB_POD -- python - [--apply] [--copies 3] [--smallest N] [NAME ...] < raise_copies.py
Without --apply it only prints what it would do. --smallest N takes the N smallest streams that have fewer copies.
It changes nothing of a stream but the number of copies. The same command with --copies 1 NAME is the way back."""

import argparse
import asyncio
import json
import os
import time
from dataclasses import replace

from scripts import operator_env

operator_env.fill(os.environ)

from scripts.events import nats
from scripts.events.config import BusConfig

LONGEST_S = 600


async def ask(nc, subject, body=b""):
    answer = json.loads((await nc.request(f"$JS.API.{subject}", body, timeout=15)).data)
    if "error" in answer:
        raise SystemExit(f"{subject}: {answer['error']}")
    return answer


async def every(nc):
    found = []
    while True:
        page = await ask(nc, "STREAM.LIST", json.dumps({"offset": len(found)}).encode())
        found += page["streams"]
        if not page["streams"] or len(found) >= page["total"]:
            return found


def current(info, copies):
    cluster = info.get("cluster") or {}
    others = cluster.get("replicas") or []
    good = all(one.get("current") and not one.get("offline") and not one.get("lag") for one in others)
    return bool(cluster.get("leader")) and len(others) == copies - 1 and good


async def change(nc, name, copies):
    config = (await ask(nc, f"STREAM.INFO.{name}"))["config"]
    began = time.monotonic()
    await ask(nc, f"STREAM.UPDATE.{name}", json.dumps({**config, "num_replicas": copies}).encode())
    while not current(info := await ask(nc, f"STREAM.INFO.{name}"), copies):
        if time.monotonic() - began > LONGEST_S:
            raise SystemExit(f"{name}: not current after {LONGEST_S} s: {info.get('cluster')}")
        await asyncio.sleep(0.5)
    others = [one["name"] for one in info["cluster"].get("replicas") or []]
    print(
        f"{name}: {copies} copies, leader {info['cluster']['leader']}, others {others}, {time.monotonic() - began:.1f} s",
        flush=True,
    )


async def main(nc, args):
    held = {one["config"]["name"]: one for one in await every(nc)}
    if missing := [name for name in args.names if name not in held]:
        raise SystemExit(f"no such stream: {missing}")
    wrong = sorted(
        (one["state"]["bytes"], name) for name, one in held.items() if one["config"]["num_replicas"] < args.copies
    )
    chosen = args.names or [name for _, name in wrong[: args.smallest]]
    size = sum(held[name]["state"]["bytes"] for name in chosen)
    print(
        f"{len(held)} streams, {len(wrong)} with fewer than {args.copies} copies; chosen {len(chosen)}, {size / 1048576:.1f} MiB"
    )
    for name in chosen:
        if args.apply:
            await change(nc, name, args.copies)
        else:
            print(f"would change {name}: {held[name]['config']['num_replicas']} to {args.copies}")


parser = argparse.ArgumentParser()
parser.add_argument("names", nargs="*")
parser.add_argument("--apply", action="store_true")
parser.add_argument("--copies", type=int, default=3, choices=[1, 3])
parser.add_argument("--smallest", type=int, default=0)
args = parser.parse_args()
bus = nats.open_bus(replace(BusConfig.from_environ(os.environ), provision=False))
try:
    asyncio.run_coroutine_threadsafe(main(bus._nc, args), bus._loop._loop).result()
finally:
    bus.close()

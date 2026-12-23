import hashlib
import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any

import redis

from scripts.events.redis_state import RedisStateStore
from scripts.hive import registry
from scripts.inbox.store import InboxStore
from scripts.packaging.failover_evidence import CRONS
from scripts.scheduler import lease
from scripts.scheduler.core import Scheduler
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import master_move
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2.masters import MasterSeats


class AbsentRuntime:
    def live_names(self) -> set[str]:
        return set()


def context() -> tuple[Any, RedisStore, Scheduler, SwarmConfig]:
    client = redis.Redis.from_url(os.environ["FAILOVER_REDIS"], decode_responses=True)
    config = SwarmConfig("proof-failover", "/repo", 0, 0, max_plan=0, scratch=True, master_move_grace=1)
    state = RedisStateStore(client, "failover")
    return client, RedisStore(client), Scheduler(state, namespace="proof:failover"), config


def beat(client: Any) -> None:
    host = socket.gethostname()
    registry.update(client, host, ["ui=yes"])
    registry.beat(
        client,
        host,
        {
            "heartbeat_at": int(time.time() * 1000),
            "repos": ["/repo"],
            "slots": [{"harness": "claude", "account": "fixture", "kind": "subscription"}],
            "master_logins": [{"harness": "claude", "account": "fixture", "slot": 1, "week_left": 80.0}],
        },
    )


def occupants(store: RedisStore, config: SwarmConfig) -> list[dict[str, Any]]:
    rows = []
    for seat in ("master", "master-2"):
        address = f"{seat}@{config.slug}"
        name = store.next_name(config.slug, "master")
        record = AgentRecord(
            name,
            "master",
            seat,
            seat=address,
            hive=socket.gethostname(),
            harness="claude",
            route_kind="master-login",
            account="fixture",
            state="working",
        )
        agent = store.start_execution(config.slug, record)
        generation = store.seats.occupy(address, name, int(time.time() * 1000))
        rows.append({"seat": seat, "name": name, "execution": agent.execution_id, "generation": generation})
    return rows


def seed(client: Any, store: RedisStore, scheduler: Scheduler, config: SwarmConfig) -> dict[str, Any]:
    store.create(config)
    MasterSeats(client).set_count(config.slug, 2)
    masters = occupants(store, config)
    client.set("proof:predecessors", json.dumps(masters))
    for duty in CRONS:
        path = str(Path(__file__).resolve())
        if os.environ.get("FAILOVER_FAULT") == "local-path" and duty == CRONS[0]:
            path = "/workstation/payload.py"
        payload = json.dumps({"duty": duty, "path": path})
        entry = scheduler.cron(
            owner="failover-observer", payload=payload, expression="* * * * *", now=time.time() - 120
        )
        entry.timeout.connect(InboxSlot(f"master@{config.slug}"))
        entry.start(now=time.time() - 120)
    held = lease.acquire(scheduler.state, scheduler.name("entries"))
    client.set("proof:old-lease", json.dumps({"name": held.name, "token": held.token}))
    return {"masters": masters, "lease": held.token, "lease_seconds": lease.LEASE_SECONDS}


def recover(client: Any, store: RedisStore, scheduler: Scheduler, config: SwarmConfig) -> dict[str, Any]:
    moved = master_move.fail_over(config.slug, config, store, AbsentRuntime(), int(time.time() * 1000))
    if len(moved) != 2:
        raise RuntimeError(f"expected both seats to move, got {moved}")
    masters = occupants(store, config)
    inbox = InboxStore(client)
    for master in masters:
        master["probe"] = inbox.send(
            "failover-observer", f"{master['seat']}@{config.slug}", json.dumps({"probe": master["seat"]})
        ).id
    old = json.loads(client.get("proof:old-lease"))
    deadline = time.monotonic() + lease.LEASE_SECONDS + 5
    while True:
        try:
            held = lease.acquire(scheduler.state, scheduler.name("entries"))
            break
        except lease.Busy:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)
    try:
        if os.environ.get("FAILOVER_FAULT") == "stale-lease":
            lease.verify_lease(scheduler.state, lease.Lease(old["name"], old["token"]))
        next_due = min(entry["due"] for entry in scheduler.records())
        if next_due > time.time():
            time.sleep(next_due - time.time() + 0.1)
        lease.verify_lease(scheduler.state, held)
        fired = scheduler.change(lambda document: scheduler._claim(document, time.time()), lease=held)
        occurrences = {}
        for entry_id, entry in scheduler.document()["entries"].items():
            if entry["state"] == "pending":
                occurrences[json.loads(entry["payload"])["duty"]] = entry["pending"]["id"]
                scheduler._deliver(entry_id, time.time(), held)
        lease.verify_lease(scheduler.state, held)
        token = json.loads(scheduler.state.get(held.name).value)["lease"]["token"]
    finally:
        lease.release(scheduler.state, held)
    return {
        "moved": moved,
        "masters": masters,
        "fired": fired,
        "occurrences": occurrences,
        "holder": socket.gethostname(),
        "dispatch_token": held.token,
        "current_token": token,
    }


def receive(client: Any, config: SwarmConfig) -> list[dict[str, Any]]:
    inbox = InboxStore(client)
    address = f"master@{config.slug}"
    receipts = []
    for item in inbox.inbox(address):
        if item.sender != "failover-observer":
            continue
        payload = json.loads(item.text)
        if "probe" in payload:
            continue
        content = Path(payload["path"]).read_bytes()
        if os.environ.get("FAILOVER_FAULT") == "missing-receipt" and payload["duty"] == "progress-email":
            continue
        inbox.read(item.id, address)
        answer = inbox.reply(item.id, address, f"payload received by {socket.gethostname()}", fyi=True)
        receipts.append(
            {
                "duty": payload["duty"],
                "receipt": answer.id,
                "delivery": item.id,
                "payload_sha256": hashlib.sha256(content).hexdigest(),
                "path": payload["path"],
            }
        )
    if len(receipts) != len(CRONS):
        raise RuntimeError(f"missing payload receipt: observed {len(receipts)} of {len(CRONS)}")
    return receipts


def seat_replies(client: Any, config: SwarmConfig) -> list[dict[str, str]]:
    replies = []
    inbox = InboxStore(client)
    for seat in ("master", "master-2"):
        address = f"{seat}@{config.slug}"
        for item in inbox.inbox(address):
            if item.sender == "failover-observer" and "probe" in json.loads(item.text):
                answer = inbox.reply(item.id, address, f"fixture seat {seat} on {socket.gethostname()}", fyi=True)
                replies.append({"seat": seat, "receipt": answer.id, "probe": item.id})
    return replies


def returning(client: Any, store: RedisStore, scheduler: Scheduler, config: SwarmConfig) -> dict[str, Any]:
    predecessors = json.loads(client.get("proof:predecessors"))
    if not all(master_move.superseded(store, config.slug, row["name"]) for row in predecessors):
        raise RuntimeError("returning predecessor was not fenced")
    old = json.loads(client.get("proof:old-lease"))
    try:
        lease.verify_lease(scheduler.state, lease.Lease(old["name"], old["token"]))
    except lease.LostLock:
        return {"fenced": predecessors, "stale_lease": "refused"}
    raise RuntimeError("stale lease was accepted")


def main() -> None:
    action = sys.argv[1]
    client, store, scheduler, config = context()
    beat(client)
    if action == "seed":
        result = seed(client, store, scheduler, config)
    elif action == "recover":
        result = recover(client, store, scheduler, config)
    elif action == "receive":
        result = {"receipts": receive(client, config), "replies": seat_replies(client, config)}
    elif action == "drain":
        registry.update(client, "workstation", ["draining=yes"])
        orders = master_move.drain_orders(config.slug, config, store, int(time.time() * 1000))
        if len(orders) != 2:
            raise RuntimeError(f"missing drain orders: {orders}")
        result = {"orders": orders}
    elif action == "return":
        result = returning(client, store, scheduler, config)
    elif action == "heartbeat":
        while True:
            beat(client)
            time.sleep(0.2)
    else:
        raise ValueError(action)
    print(json.dumps({"host": socket.gethostname(), "at": time.time(), **result}, sort_keys=True))


if __name__ == "__main__":
    main()

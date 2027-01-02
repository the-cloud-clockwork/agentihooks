import hashlib
import json
import os
import signal
import socket
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from scripts.events.bus import StateStore
from scripts.events.redis_state import RedisStateStore
from scripts.hive import registry
from scripts.inbox.store import CLOSED, InboxStore
from scripts.packaging.failover_evidence import crons
from scripts.scheduler import lease
from scripts.scheduler.core import Scheduler
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import master_move
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, redis_client
from scripts.swarm_v2 import front_door
from scripts.swarm_v2.masters import MasterSeats


def shorten_lease() -> None:
    lease.LEASE_SECONDS = 30


def live_names() -> set[str]:
    return set()


def wait_until_due(state: StateStore, held: lease.Lease, due: float) -> float:
    planned, slept = max(0.0, due - time.time()), 0.0
    while (left := due - time.time()) > 0:
        start = time.monotonic()
        time.sleep(min(left + 0.1, lease.RENEW_SECONDS))
        slept += time.monotonic() - start
        lease.renew(state, held)
    return min(planned, slept)


def dispatch_scheduler(scheduler: Scheduler, stale: lease.Lease | None = None) -> dict[str, Any]:
    records = cast(Callable[[], list[dict[str, Any]]], scheduler.records)
    change = cast(Callable[..., int], scheduler.change)
    claim = cast(Callable[[dict[str, Any], float], int], getattr(scheduler, "_claim"))
    deliver = cast(Callable[[str, float, lease.Lease], None], getattr(scheduler, "_deliver"))
    document = cast(Callable[[], dict[str, Any]], scheduler.document)
    with lease.held(scheduler.state, scheduler.name("entries"), lease.LEASE_SECONDS + 5, scheduler.holder) as held:
        if stale is not None:
            lease.verify_lease(scheduler.state, stale)
        next_due = min(float(entry["due"]) for entry in records())
        due_wait = wait_until_due(scheduler.state, held, next_due)
        lease.verify_lease(scheduler.state, held)
        now = time.time()

        def claim_due(entry: dict[str, Any]) -> int:
            return claim(entry, now)

        fired = change(claim_due, lease=held)
        occurrences: dict[str, str] = {}
        with lease.renewed(scheduler.state, held):
            for entry_id, entry in document()["entries"].items():
                if entry["state"] == "pending":
                    occurrences[json.loads(entry["payload"])["duty"]] = entry["pending"]["id"]
                    deliver(entry_id, now, held)
        lease.verify_lease(scheduler.state, held)
        current = scheduler.state.get(held.name)
        if current is None:
            raise RuntimeError("dispatch lease disappeared")
        stored = json.loads(current.value)
    named = lease.held_by(stored, time.time())
    return {
        "fired": fired,
        "due_wait": due_wait,
        "occurrences": occurrences,
        "dispatch_token": held.token,
        "current_token": stored["lease"]["token"],
        "holder": named["machine"],
        "seat": named["seat"],
    }


def context() -> tuple[Any, RedisStore, Scheduler, SwarmConfig]:
    client = redis_client()
    config = SwarmConfig("proof-failover", "/repo", 0, 0, max_plan=0, scratch=True, master_move_grace=1)
    state = RedisStateStore(client, "failover")
    scheduler = Scheduler(state, namespace="proof:failover", seat=front_door.seat(config.slug))
    return client, RedisStore(client), scheduler, config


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
    rows: list[dict[str, Any]] = []
    for seat in ("master", "master-2"):
        address = f"{seat}@{config.slug}"
        name = cast(Callable[[str, str], str], store.next_name)(config.slug, "master")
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
        previous = store.execution_registry.occupants(config.slug).get(address)
        agent = store.start_execution(config.slug, record, previous.execution_id if previous else "")
        generation = store.seats.occupy(address, name, int(time.time() * 1000))
        rows.append({"seat": seat, "name": name, "execution": agent.execution_id, "generation": generation})
    return rows


def seed(client: Any, store: RedisStore, scheduler: Scheduler, config: SwarmConfig) -> dict[str, Any]:
    store.create(config)
    MasterSeats(client).set_count(config.slug, 2)
    masters = occupants(store, config)
    client.set("proof:predecessors", json.dumps(masters))
    for duty in crons():
        path = str(Path(__file__).resolve())
        if os.environ.get("FAILOVER_FAULT") == "local-path" and duty == crons()[0]:
            path = "/workstation/payload.py"
        payload = json.dumps({"duty": duty, "path": path})
        entry = scheduler.cron(
            owner="failover-observer", payload=payload, expression="* * * * *", now=time.time() - 120
        )
        cast(Callable[[InboxSlot], str], entry.timeout.connect)(InboxSlot(f"master@{config.slug}"))
        entry.start(now=time.time() - 120)
    return {"masters": masters, "lease_seconds": lease.LEASE_SECONDS}


def hold(client: Any, scheduler: Scheduler) -> None:
    def terminate(signum: int, frame: Any) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    held = lease.acquire(scheduler.state, scheduler.name("entries"), holder=scheduler.holder)
    client.set("proof:old-lease", json.dumps({"name": held.name, "token": held.token, "pid": os.getpid()}))
    deadline = time.monotonic() + 600
    try:
        while time.monotonic() < deadline:
            time.sleep(1)
            lease.renew(scheduler.state, held)
    finally:
        lease.release(scheduler.state, held)


def dispatch(
    client: Any, store: RedisStore, scheduler: Scheduler, config: SwarmConfig, masters: list[dict[str, Any]]
) -> dict[str, Any]:
    inbox = InboxStore(client, keep_seat=True)
    for master in masters:
        master["probe"] = inbox.send(
            "failover-observer", f"{master['seat']}@{config.slug}", json.dumps({"probe": master["seat"]})
        ).id
    stale = None
    if os.environ.get("FAILOVER_FAULT") == "stale-lease":
        old = json.loads(client.get("proof:old-lease"))
        stale = lease.Lease(old["name"], old["token"])
    return {"masters": masters, **dispatch_scheduler(scheduler, stale)}


def graceful(client: Any, store: RedisStore, config: SwarmConfig) -> dict[str, Any]:
    from scripts.handoff import transfers
    from scripts.hive import handoff_order

    inbox = InboxStore(client)
    receipts: list[dict[str, Any]] = []
    for agent in cast(Callable[[str], list[AgentRecord]], store.agents)(config.slug):
        if agent.state != "working":
            continue
        orders = [item for item in inbox.inbox(agent.seat) if handoff_order.is_drain_order(item)]
        if len(orders) != 1:
            raise RuntimeError(f"missing drain receipt for {agent.seat}")
        text = f"Drill handoff from {agent.name} on reachable workstation"
        cast(Callable[..., None], store.put_handoff)(config.slug, agent.task, text, seat=agent.seat)
        transfer = cast(Callable[..., dict[str, Any]], transfers.record)(
            store, config.slug, agent, "recycle", text, int(time.time() * 1000)
        )
        cast(Callable[[str, AgentRecord], None], store.put_agent)(config.slug, replace(agent, state="finished"))
        inbox.settle(orders[0].id, handoff_order.SENDER, "done", "fixture completed orderly drain")
        receipts.append({"seat": agent.task, "receipt": transfer["id"], "order": orders[0].id})
    if len(receipts) != 2:
        raise RuntimeError("both seats must finish draining")
    return {"receipts": receipts, "host_reachable": True}


def recover(client: Any, store: RedisStore, scheduler: Scheduler, config: SwarmConfig) -> dict[str, Any]:
    moved = master_move.fail_over(config.slug, config, store, sys.modules[__name__], int(time.time() * 1000))
    if len(moved) != 2:
        raise RuntimeError(f"expected both seats to move, got {moved}")
    return {"moved": moved, **dispatch(client, store, scheduler, config, occupants(store, config))}


def receive(client: Any, config: SwarmConfig) -> list[dict[str, Any]]:
    inbox = InboxStore(client)
    receipts: list[dict[str, Any]] = []
    items = [item for seat in ("master", "master-2") for item in inbox.inbox(f"{seat}@{config.slug}")]
    for item in items:
        address = item.address
        if item.sender != "failover-observer" or item.state in CLOSED:
            continue
        payload = json.loads(item.text)
        if "probe" in payload:
            continue
        content = Path(payload["path"]).read_bytes()
        if os.environ.get("FAILOVER_FAULT") == "missing-receipt" and payload["duty"] == "progress-email":
            continue
        cast(Callable[[str, str], object], inbox.read)(item.id, address)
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
    if len(receipts) != len(crons()):
        raise RuntimeError(f"missing payload receipt: observed {len(receipts)} of {len(crons())}")
    return receipts


def seat_replies(client: Any, config: SwarmConfig) -> list[dict[str, str]]:
    replies: list[dict[str, str]] = []
    inbox = InboxStore(client)
    for seat in ("master", "master-2"):
        address = f"{seat}@{config.slug}"
        for item in inbox.inbox(address):
            if item.sender == "failover-observer" and item.state not in CLOSED and "probe" in json.loads(item.text):
                answer = inbox.reply(item.id, address, f"fixture seat {seat} on {socket.gethostname()}", fyi=True)
                replies.append({"seat": seat, "receipt": answer.id, "probe": item.id})
    return replies


def returning(client: Any, store: RedisStore, scheduler: Scheduler, config: SwarmConfig) -> dict[str, Any]:
    predecessors = json.loads(client.get("proof:predecessors"))
    if not all(master_move.superseded(store, config.slug, row["name"]) for row in predecessors):
        raise RuntimeError("returning predecessor was not fenced")
    old = json.loads(client.get("proof:old-lease"))
    with lease.held(scheduler.state, scheduler.name("entries"), lease.LEASE_SECONDS + 5) as successor:
        lease.verify_lease(scheduler.state, successor)
        try:
            lease.verify_lease(scheduler.state, lease.Lease(old["name"], old["token"]))
        except lease.LostLock:
            return {"fenced": predecessors, "stale_lease": "refused"}
    raise RuntimeError("stale lease was accepted")


def drain(client: Any, store: RedisStore, config: SwarmConfig) -> dict[str, Any]:
    registry.update(client, "workstation", ["draining=yes"])
    orders = master_move.drain_orders(config.slug, config, store, int(time.time() * 1000))
    if len(orders) != 2:
        raise RuntimeError(f"missing drain orders: {orders}")
    return {"orders": orders}


def current(store: RedisStore, config: SwarmConfig) -> list[dict[str, Any]]:
    return [
        {"seat": agent.task, "name": agent.name, "execution": agent.execution_id, "generation": agent.generation}
        for agent in store.execution_registry.occupants(config.slug).values()
    ]


def main() -> None:
    from .patience import late_answers
    from .services import services

    shorten_lease()
    action = sys.argv[1]
    with late_answers() as answers:
        client, store, scheduler, config = context()
        beat(client)
        commands: dict[str, Callable[[], dict[str, Any]]] = {
            "seed": lambda: seed(client, store, scheduler, config),
            "recover": lambda: recover(client, store, scheduler, config),
            "resume": lambda: dispatch(client, store, scheduler, config, occupants(store, config)),
            "dispatch": lambda: dispatch(client, store, scheduler, config, current(store, config)),
            "receive": lambda: {"receipts": receive(client, config), "replies": seat_replies(client, config)},
            "drain": lambda: drain(client, store, config),
            "graceful": lambda: graceful(client, store, config),
            "return": lambda: returning(client, store, scheduler, config),
            "services": services,
            "ready": lambda: {"holder": json.loads(client.get("proof:old-lease") or "null")},
        }
        if action == "heartbeat":
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                beat(client)
                time.sleep(0.2)
        if action == "hold":
            hold(client, scheduler)
            return
        result = {**commands[action](), "slowest_answer": round(answers.slowest, 1)}
    print(json.dumps({"host": socket.gethostname(), "at": time.time(), **result}, sort_keys=True))


if __name__ == "__main__":
    main()

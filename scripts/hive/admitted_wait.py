import hashlib
import json
from typing import Any, Protocol, TypeGuard

from scripts.events.bus import Bus
from scripts.events.envelope import Envelope
from scripts.hive import presence
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import AgentRecord
from scripts.swarm_v2.runtime.base import Outcome, Status
from scripts.tick.steps.claims import SpawnError

CAPACITY = "account_capacity"
STATE = "account_wait"
IDENTITY = ("execution_id", "execution_generation", "claim_generation", "seat", "controller_epoch")


class CapacityRefusal(SpawnError):
    failure_class = CAPACITY

    def __init__(self, message: str, pane_id: str = "", *, harness: str = "", account: str = "") -> None:
        super().__init__(message, "unavailable", pane_id, harness=harness)
        self.account = account


class Waiting(Exception):
    pass


class _Request(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def task(self) -> dict[str, Any]: ...


def _metadata(value: Any) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict)


def capacity(outcome: Outcome) -> bool:
    value = outcome.value
    return outcome.status is Status.UNAVAILABLE and _metadata(value) and value.get("failure_class") == CAPACITY


def pending_key(slug: str, lane: str, hive: str) -> str:
    return hashlib.sha256(json.dumps([slug, lane, hive]).encode()).hexdigest()


def identity(name: str, task: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "task": task["id"], **{key: task.get(key) for key in IDENTITY}}


def same(request: _Request, record: dict[str, Any]) -> bool:
    expected = identity(request.name, request.task)
    return expected == {key: record.get(key) for key in expected}


def record(request: _Request, event: Envelope, hive: str, now: int, delay_ms: int) -> dict[str, Any]:
    return {
        **identity(request.name, request.task),
        "owner": hive,
        "state": STATE,
        "offer_generation": event.version,
        "retry_at": now + delay_ms,
        "attempt_at": now,
    }


def read(bus: Bus, slug: str, agent: AgentRecord) -> dict[str, Any] | None:
    scoped = bus.for_swarm(slug)
    pending = scoped.state("spoke-pending").get(pending_key(slug, agent.lane, agent.hive))
    saved: dict[str, Any] = json.loads(pending.value) if pending else {}
    if not saved:
        return None
    event = Envelope(**saved["event"])
    key = hashlib.sha256(json.dumps([slug, event.key, event.version]).encode()).hexdigest()
    entry = scoped.state("spoke-work").get(key)
    work: dict[str, Any] = json.loads(entry.value) if entry else {}
    if work.get("state") not in (STATE, "launching") or "retry_at" not in work:
        return None
    if (event.swarm, event.key, event.version, work.get("name"), work.get("owner")) != (
        slug,
        agent.task,
        work.get("offer_generation"),
        agent.name,
        agent.hive,
    ):
        return None
    return work


def owned(
    store: Any, bus: Bus, slug: str, agent: AgentRecord, ledger: Any = None, now: int | None = None
) -> dict[str, Any] | None:
    work = read(bus, slug, agent)
    if work is None:
        return None
    if presence.lost(bus.for_swarm(slug), agent.hive, presence.now_ms() if now is None else now):
        return None
    held = store.redis.get(store.key(slug, "spoke-admission", agent.task, str(work["offer_generation"])))
    admitted: dict[str, Any] = json.loads(held) if held else {}
    if not admitted or admitted["hive"] != agent.hive:
        return None
    if identity(admitted["name"], admitted["task"]) != {
        key: work.get(key) for key in identity(agent.name, admitted["task"])
    }:
        return None
    occupant = store.execution_occupants(slug).get(work["seat"])
    if occupant is None or occupant.state != "starting" or occupant.launched_at:
        return None
    if (occupant.name, occupant.execution_id, occupant.generation, occupant.hive) != (
        agent.name,
        work["execution_id"],
        work["execution_generation"],
        agent.hive,
    ) or store.claimant(slug, agent.task) != agent.name:
        return None
    source: Any = ledger if ledger is not None else LedgerClient(service=True)
    row = source.task(slug, agent.task)
    if work["claim_generation"] != work["offer_generation"] + 1:
        return None
    if not row or (row.get("state"), row.get("claimed_by"), row.get("claim_generation")) not in (
        ("claimed", agent.name, work["claim_generation"]),
        ("pr", agent.name, work["claim_generation"]),
    ):
        return None
    if work.get("controller_epoch") is not None:
        from scripts.swarm import lease

        owner = lease.current(store, slug)
        if owner is None or owner.epoch != work["controller_epoch"]:
            return None
    return work


def admission_status(store: Any, slug: str, admitted: dict[str, Any], ledger: Any) -> bool | None:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    task = admitted["task"]
    generation = task.get("offer_generation", task["claim_generation"] - 1)
    key = hashlib.sha256(json.dumps([slug, task["id"], generation]).encode()).hexdigest()
    bus = open_bus(BusConfig.from_environ())
    try:
        entry = bus.for_swarm(slug).state("spoke-work").get(key)
        work: dict[str, Any] = json.loads(entry.value) if entry else {}
        if "retry_at" not in work or work.get("name") != admitted["name"]:
            return None
        occupant = store.execution_occupants(slug).get(task["seat"])
        return occupant is not None and owned(store, bus, slug, occupant, ledger) is not None
    finally:
        bus.close()

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from importlib import import_module
from pathlib import Path
from types import FunctionType
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    from scripts.events.bus import StateStore
    from scripts.swarm.store import RedisStore

LOCAL = "local"
HIVE = "hive"
PLACEMENTS = (LOCAL, HIVE)


class Slot(Protocol):
    def record(self) -> dict: ...

    def deliver(self, event: dict, delivery_id: str, state: "StateStore") -> None:
        """Commit effects idempotently under delivery_id; retries reuse that identity."""
        ...


@dataclass(frozen=True)
class CallableSlot:
    reference: str

    @classmethod
    def from_callback(cls, callback: Callable) -> "CallableSlot":
        if (
            not isinstance(callback, FunctionType)
            or callback.__module__ == "__main__"
            or not callback.__qualname__.isidentifier()
        ):
            raise ValueError("a slot must be an importable module function")
        return cls(f"{callback.__module__}:{callback.__qualname__}")

    def record(self) -> dict:
        return {"kind": "callable", **asdict(self)}

    def deliver(self, event: dict, delivery_id: str, state: "StateStore") -> None:
        module, name = self.reference.split(":")
        getattr(import_module(module), name)(event, delivery_id, state)


def _legacy(state: "StateStore"):
    from scripts.events.redis_state import RedisStateStore

    return state.redis if isinstance(state, RedisStateStore) else None


def _inbox(state: "StateStore"):
    from scripts.inbox import store

    redis = _legacy(state)
    return store.connect() if redis is None else store.InboxStore(redis)


def swarm_store(state: "StateStore") -> "RedisStore":
    from scripts.swarm import store

    redis = _legacy(state)
    return store.connect() if redis is None else store.RedisStore(redis)


@dataclass(frozen=True)
class InboxSlot:
    address: str

    def record(self) -> dict:
        return {"kind": "inbox", **asdict(self)}

    def deliver(self, event: dict[str, Any], delivery_id: str, state: "StateStore") -> None:
        from scripts.inbox.store import DuplicateItem, InboxStore

        try:
            inbox = _inbox(state)
            if event.get("kind") == "cron":
                inbox = InboxStore(
                    inbox.redis,
                    persist=inbox.persist,
                    world=inbox.world,
                    scheduler_cron=True,
                )
            inbox.send(event["owner"], self.address, event["payload"], item_id=delivery_id)
        except DuplicateItem:
            pass


@dataclass(frozen=True)
class BroadcastSlot:
    channel: str | None = None

    def record(self) -> dict:
        return {"kind": "broadcast", **asdict(self)}

    def deliver(self, event: dict, delivery_id: str, state: "StateStore") -> None:
        from hooks.context.broadcast import create_broadcast

        create_broadcast(event["payload"], source=event["owner"], channel=self.channel, delivery_id=delivery_id)


@dataclass(frozen=True)
class SwarmSlot:
    slug: str

    def record(self) -> dict:
        return {"kind": "swarm", **asdict(self)}

    def deliver(self, event: dict, delivery_id: str, state: "StateStore") -> None:
        from scripts.inbox.outbox import stable_id
        from scripts.inbox.store import DuplicateItem
        from scripts.swarm.delivery import recipients

        inbox = _inbox(state)
        for agent in recipients(swarm_store(state), self.slug, "all", event["owner"]):
            try:
                inbox.send(
                    event["owner"],
                    agent.name,
                    event["payload"],
                    task=agent.task,
                    item_id=stable_id(delivery_id, agent.name),
                )
            except DuplicateItem:
                pass


@dataclass(frozen=True)
class WorkflowSlot:
    name: str
    case: str
    project: str
    placement: str = LOCAL
    needs: tuple[str, ...] = ()

    def record(self) -> dict[str, object]:
        return {
            "kind": "workflow",
            "name": self.name,
            "case": self.case,
            "project": self.project,
            "placement": self.placement,
            "needs": list(self.needs),
        }

    def deliver(self, event: dict[str, object], delivery_id: str, state: "StateStore") -> None:
        if self.placement == HIVE:
            from scripts.hive import run_collect, run_placement
            from scripts.scheduler.core import Scheduler

            owner = str(event["owner"])
            redis = cast("object", swarm_store(state).redis)  # pragma: no mutate
            run = run_placement.Run(
                delivery_id, self.name, Path(self.case).read_text(), self.project, owner, self.needs
            )
            placed = run_placement.dispatch(run, redis)
            if isinstance(placed, str):
                run_collect.remember(redis, Scheduler().key(run_collect.SENT), placed, delivery_id, owner)
            return
        from scripts.workflows import scheduled

        scheduled.start(self.name, self.case, self.project, delivery_id, str(event["owner"]))


KINDS = {
    "inbox": InboxSlot,
    "broadcast": BroadcastSlot,
    "swarm": SwarmSlot,
    "workflow": WorkflowSlot,
    "callable": CallableSlot,
}


def restore(record: dict[str, Any]) -> Slot:
    fields = dict(record)
    kind = fields.pop("kind")
    if kind == "workflow":
        fields.setdefault("project", "")
        fields["needs"] = tuple(fields.get("needs", ()))
    return KINDS[kind](**fields)


def first_delivery(state: "StateStore", event: dict[str, Any], delivery_id: str) -> bool:
    """Whether this delivery may start its effect. The mark is kept in the schedule's own pending row, which goes in the
    write that ends the delivery, so a delivery that can still repeat always finds its mark. A mark an earlier release
    kept under its own key counts too."""
    from scripts.scheduler.core import Scheduler

    earlier = hashlib.sha256(json.dumps([event["owner"], delivery_id]).encode()).hexdigest()
    if state.get(f"delivered.{earlier}") is not None:
        return False

    def start(document: dict[str, Any]) -> bool:
        pending = document["entries"].get(event["id"], {}).get("pending")
        if pending is None or delivery_id.partition(":")[0] != pending["id"]:
            return False
        started: list[str] = pending.get("started", [])
        if delivery_id in started:
            return False
        pending["started"] = [*started, delivery_id]
        return True

    return Scheduler(state, namespace=event["document"]).change(start)

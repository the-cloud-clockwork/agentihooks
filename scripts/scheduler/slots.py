import hashlib
import json
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from importlib import import_module
from pathlib import Path
from types import FunctionType
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    from scripts.events.bus import StateStore
    from scripts.swarm.store import RedisStore

_log = logging.getLogger(__name__)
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
        from scripts.inbox.exits import replace_cron
        from scripts.inbox.store import DuplicateItem, InboxStore

        inbox, cron = _inbox(state), event.get("kind") == "cron"
        if cron:
            inbox = InboxStore(inbox.redis, persist=inbox.persist, world=inbox.world, scheduler_cron=True)
        try:
            sent = inbox.send(event["owner"], self.address, event["payload"], item_id=delivery_id)
        except DuplicateItem:
            return
        if cron:
            replace_cron(inbox, sent)


@dataclass(frozen=True)
class QuickSlot:
    """A quick swarm seat, which reads its room and no inbox; ``socket`` is the herdr server its pane is on."""

    folder: str
    seat: str
    socket: str = ""

    def record(self) -> dict[str, Any]:
        return {"kind": "quick", **asdict(self)}

    def deliver(self, event: dict[str, Any], delivery_id: str, state: "StateStore") -> None:
        """Post the text to the seat's room once and wake its idle pane; a stopped quick swarm gets nothing."""
        from scripts.quick import registry, room, root_cron, tick
        from scripts.quick.layout import MASTER

        folder = Path(self.folder)
        swarm = registry.load(folder)
        seat = swarm.seat(self.seat) if swarm else None
        if seat is None or not first_delivery(state, event["owner"], delivery_id):
            return
        text = event["payload"]
        if self.seat == MASTER and root_cron.fires(text):
            root_cron.keep_durable(folder, float(event["fired_at"]))
            root_cron.keep_fired(folder, float(event["fired_at"]))
            text = f"{text}\n{root_cron.following(folder, float(event['fired_at']))}"
        room.post(folder, event["owner"], self.seat, text, int(event["fired_at"]), fired=True)
        environ = {**os.environ, "HERDR_SOCKET_PATH": self.socket} if self.socket else dict(os.environ)
        if tick.tell(folder, seat, tick.LiveHerdr(environ)) == "skipped-unknown":
            _log.warning("herdr does not answer for %s of %s: its line waits in the room", self.seat, self.folder)


@dataclass(frozen=True)
class BroadcastSlot:
    channel: str | None = None

    def record(self) -> dict:
        return {"kind": "broadcast", **asdict(self)}

    def deliver(self, event: dict[str, Any], delivery_id: str, state: "StateStore") -> None:
        """One item to every live session that listens, the schedule's owner too; nobody listening is no failure."""
        from scripts.inbox import channel_send
        from scripts.inbox.store import InboxError

        notice = channel_send.Notice(event["payload"], channel=self.channel or "", delivery=delivery_id)
        reached = channel_send.send(notice, event["owner"], _inbox(state), to_sender=True)
        if reached.failed:
            raise InboxError(reached.fault(notice.channel))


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
    "quick": QuickSlot,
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


DELIVERING: ContextVar[Callable[[str], bool] | None] = ContextVar("scheduler_delivering", default=None)


@contextmanager
def delivering(mark: Callable[[str], bool]) -> Iterator[None]:
    """Lets first_delivery put its mark where the scheduler that runs the delivery keeps it."""
    token = DELIVERING.set(mark)
    try:
        yield
    finally:
        DELIVERING.reset(token)


def first_delivery(state: "StateStore", owner: str, delivery_id: str) -> bool:
    """Whether the delivery has not run yet, marking it. The scheduler that delivers it keeps the mark in the
    schedule's pending row; a mark an older release stored under a key of its own still counts."""
    from scripts.events.bus import StateConflict

    key = "delivered." + hashlib.sha256(json.dumps([owner, delivery_id]).encode()).hexdigest()
    mark = DELIVERING.get()
    if mark is not None:
        held = state.get(key)
        return mark(delivery_id) if held is None or held.value != delivery_id.encode() else False
    try:
        state.create(key, delivery_id.encode())
    except StateConflict:
        entry = state.get(key)
        if entry is not None and entry.value == delivery_id.encode():
            return False
        raise
    return True

import json
import logging
import os
import random
import socket
import time
import uuid
from dataclasses import asdict, dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Callable, TypeVar

from hooks._redis import redis_key
from scripts.events.bus import StateConflict
from scripts.events.state import WRITE_DEADLINE
from scripts.scheduler.history_reap import HistoryReaper
from scripts.scheduler.lease import Holder, Lease, check, dispatch_lock, verify_lease
from scripts.scheduler.model import FINISHED, Schedule, next_due
from scripts.scheduler.slots import CallableSlot, Slot, delivering, restore
from scripts.scheduler.wake_reap import WakeReaper

if TYPE_CHECKING:
    from collections.abc import Mapping

    from scripts.events.bus import StateStore

_log = logging.getLogger(__name__)
BUCKET = "scheduler"
WRITE_TRIES = 64
CHANGE_SECONDS = 30
PROCESS_OWNER = "process"
ABANDONED_S = 3600
LEFT_S = 60
OPEN = ("ready", "active", "pending")
STANDING = ("cron", "interval")
ABANDONED = ("ready", *FINISHED)
T = TypeVar("T")
Replace = bool | Callable[[dict[str, Any]], bool]


def abandoned(entry: dict[str, Any], now: float) -> bool:
    """Finished schedules and abandoned process timers whose due time passed at least an hour ago."""
    due = entry.get("due")
    state = entry.get("state")
    expired = state in (ABANDONED if entry.get("owner") == PROCESS_OWNER else FINISHED)
    return expired and due is not None and now - due >= ABANDONED_S


def left_ready(entry: dict[str, Any], now: float) -> bool:
    """A connected cron or interval whose start was lost: still ready LEFT_S after it was due, longer than its maker's
    writes take. A process timer is ready on purpose."""
    return (
        entry.get("state") == "ready"
        and entry.get("kind") in STANDING
        and entry.get("owner") != PROCESS_OWNER
        and now - entry["due"] >= LEFT_S
        and any(slot["signal"] == entry["signal"] for slot in entry["slots"])
    )


def _job(entry: dict[str, Any]) -> list[Any]:
    """What a schedule runs and when; equal for two records of one standing timer."""
    slots = [{key: value for key, value in slot.items() if key != "id"} for slot in entry["slots"]]
    return [*(entry.get(key) for key in ("kind", "owner", "payload", "delay", "expression", "timezone")), slots]


def begin(entry: dict[str, Any], now: float) -> None:
    if entry["state"] != "ready":
        raise ValueError("only a ready schedule can be started")
    entry["started_at"] = now
    if entry["kind"] == "cron":
        entry["due"] = next_due(entry["expression"], entry["timezone"], now)
    elif entry["delay"] is not None:
        entry["due"] = now + entry["delay"]
    entry["state"] = "active"


def end(entry: dict[str, Any]) -> None:
    entry["state"] = "cancelled"
    entry.pop("pending", None)


def connection(signal: str, slot: Slot | Callable[..., None]) -> dict[str, Any]:
    made = CallableSlot.from_callback(slot) if callable(slot) else slot
    return {"id": uuid.uuid4().hex, "signal": signal, **made.record()}


@dataclass(frozen=True)
class Signal:
    scheduler: "Scheduler"
    entry_id: str
    name: str

    def connect(self, slot: Slot | Callable) -> str:
        made = connection(self.name, slot)
        self.scheduler.update(self.entry_id, lambda entry: entry["slots"].append(made))
        return made["id"]


def bucket(environ: "Mapping[str, str] | None" = None) -> str:
    from scripts.swarm_ledger import ledger_link

    env = os.environ if environ is None else environ
    member = "" if ledger_link.local_mode(env) else env.get("AGENTIHOOKS_HIVE_ID")
    return f"{BUCKET}-{member}" if member else BUCKET


@dataclass(frozen=True)
class Entry:
    scheduler: "Scheduler"
    id: str

    @property
    def record(self) -> dict:
        entry = self.scheduler.document()["entries"].get(self.id)
        if entry is None:
            raise KeyError(self.id)
        return entry

    @property
    def state(self) -> str:
        return self.record["state"]

    def start(self, *, now: float | None = None) -> None:
        now = time.time() if now is None else now

        self.scheduler.update(self.id, lambda entry: begin(entry, now))

    @property
    def timeout(self) -> Signal:
        return Signal(self.scheduler, self.id, "timeout")

    def elapsed(self, *, now: float | None = None) -> float:
        now = time.time() if now is None else now
        entry = self.record
        if entry["started_at"] is None:
            return 0
        end = entry.get("stopped_at", entry["due"] if entry["state"] == "fired" else now)
        return max(0, end - entry["started_at"])

    def stop(self, *, now: float | None = None) -> None:
        now = time.time() if now is None else now

        def change(entry):
            entry["state"] = "stopped"
            entry["stopped_at"] = now
            entry.pop("pending", None)

        self.scheduler.update(self.id, change)

    def cancel(self) -> None:
        self.scheduler.update(self.id, end)


class Scheduler:
    def __init__(
        self,
        state: "StateStore | None" = None,
        *,
        machine: str | None = None,
        namespace: str | None = None,
        seat: str = "",
    ) -> None:
        self._state = state
        self.machine = machine or socket.gethostname()
        self.namespace = namespace
        self.seat = seat
        self._wake_reaper: WakeReaper | None = None
        self._history_reaper: HistoryReaper | None = None

    @property
    def holder(self) -> Holder:
        return Holder(self.machine, self.seat)

    @property
    def state(self) -> "StateStore":
        if self._state is None:
            from scripts.events.scheduler_state import open_scheduler_state

            self._state = open_scheduler_state(bucket())
        return self._state

    def key(self, suffix: str, environ: "Mapping[str, str] | None" = None) -> str:
        from scripts.swarm_ledger import ledger_link

        env = os.environ if environ is None else environ
        if self.namespace:
            return f"{self.namespace}:{suffix}"
        if not ledger_link.local_mode(env):
            from scripts.swarm.keyspace import ROOT

            if member := env.get("AGENTIHOOKS_HIVE_ID"):
                return f"{ROOT}:hive:{member}:scheduler:{self.machine}:{suffix}"
            return f"{ROOT}:scheduler:{self.machine}:{suffix}"
        return redis_key("scheduler", f"{self.machine}:{suffix}")

    def name(self, suffix: str, environ: "Mapping[str, str] | None" = None) -> str:
        return self.key(suffix, environ).replace(":", ".")

    def document(self) -> dict:
        return self._read()[0]

    def _read(self) -> tuple[dict[str, Any], int | None]:
        from scripts.events.scheduler_state import read

        stored = read(self.state, self.name("entries"), self.key("entries"))
        document = json.loads(stored.value) if stored is not None and stored.value else {}
        document.setdefault("entries", {})
        document.setdefault("retired", {})
        return document, None if stored is None else stored.revision

    def change(self, change: Callable[[dict], T], *, lease: Lease | None = None) -> T:
        key = self.name("entries")
        deadline = min(WRITE_DEADLINE.get(), time.monotonic() + CHANGE_SECONDS)
        pause = 0.05
        while time.monotonic() < deadline:
            document, revision = self._read()
            if lease is not None:
                check(document, lease)
            before = json.dumps(document, sort_keys=True)
            result = change(document)
            after = json.dumps(document, sort_keys=True)
            if after == before:
                return result
            if time.monotonic() >= deadline:
                break
            token = WRITE_DEADLINE.set(deadline)
            try:
                if revision is None:
                    self.state.create(key, after.encode())
                else:
                    self.state.update(key, after.encode(), revision)
                return result
            except StateConflict:
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(min(remaining, random.uniform(0, pause)))
                    pause = min(2.0, pause * 2)
            finally:
                WRITE_DEADLINE.reset(token)
        raise StateConflict(f"scheduler state {key!r} kept changing")

    def read(self, suffix: str) -> str:
        stored = self.state.get(self.name(suffix))
        return "" if stored is None else stored.value.decode()

    def put(self, suffix: str, value: str) -> None:
        key = self.name(suffix)
        for _ in range(WRITE_TRIES):
            stored = self.state.get(key)
            try:
                if stored is None:
                    self.state.create(key, value.encode())
                else:
                    self.state.update(key, value.encode(), stored.revision)
                return
            except StateConflict:
                continue
        raise StateConflict(f"scheduler state {key!r} kept changing")

    def get(self, entry_id: str) -> Entry:
        entry = Entry(self, entry_id)
        entry.record
        return entry

    def owned(self, owner: str) -> list[Entry]:
        entries = self.document()["entries"]
        return [Entry(self, entry_id) for entry_id, entry in entries.items() if entry["owner"] == owner]

    def records(self) -> list[dict]:
        return list(self.document()["entries"].values())

    def update(self, entry_id: str, change: Callable[[dict], None], *, lease: Lease | None = None) -> None:
        def apply(document):
            entry = document["entries"].get(entry_id)
            if entry is None:
                raise KeyError(entry_id)
            change(entry)

        self.change(apply, lease=lease)

    def timer(
        self,
        *,
        owner: str,
        payload: str,
        delay: float | None = None,
        at: float | None = None,
        now: float | None = None,
        slot: Slot | Callable[..., None] | None = None,
    ) -> Entry:
        now = time.time() if now is None else now
        if (delay is None) == (at is None):
            raise ValueError("a timer needs either delay or at")
        if delay is not None and delay < 0:
            raise ValueError("delay must not be negative")
        due = at if at is not None else now + delay
        return self._new(Schedule("timer", owner, payload, due, delay), now, slot)

    def stopwatch(
        self,
        *,
        owner: str,
        payload: str,
        limit: float,
        now: float | None = None,
        slot: Slot | Callable[..., None] | None = None,
    ) -> Entry:
        now = time.time() if now is None else now
        if limit < 0:
            raise ValueError("limit must not be negative")
        return self._new(Schedule("stopwatch", owner, payload, now + limit, limit), now, slot)

    def interval(
        self,
        *,
        owner: str,
        payload: str,
        every: float,
        now: float | None = None,
        slot: Slot | Callable[..., None] | None = None,
        replace: Replace = False,
    ) -> Entry:
        """A ready interval or, with a slot, one made, connected and started in one write, as cron does."""
        now = time.time() if now is None else now
        if every <= 0:
            raise ValueError("an interval must be positive")
        return self._new(Schedule("interval", owner, payload, now + every, every), now, slot, replace)

    def cron(
        self,
        *,
        owner: str,
        payload: str,
        expression: str,
        timezone: str = "UTC",
        now: float | None = None,
        slot: Slot | Callable[..., None] | None = None,
        replace: Replace = False,
    ) -> Entry:
        """A ready cron or, with a slot, one made, connected and started in one write; replace ends the owner's open
        ones in that write, or those of them the rule it is given picks."""
        now = time.time() if now is None else now
        due = next_due(expression, timezone, now)
        return self._new(Schedule("cron", owner, payload, due, None, expression, timezone), now, slot, replace)

    def _new(
        self, schedule: Schedule, now: float, slot: Slot | Callable[..., None] | None = None, replace: Replace = False
    ) -> Entry:
        if not schedule.owner or not schedule.payload.strip():
            raise ValueError("a schedule needs an owner and payload")
        entry_id = uuid.uuid4().hex
        entry: dict[str, Any] = {
            **asdict(schedule),
            "id": entry_id,
            "state": "ready",
            "started_at": None,
            "signal": "limit_reached" if schedule.kind == "stopwatch" else "timeout",
            "slots": [],
        }
        if slot is not None:
            entry["slots"].append(connection(entry["signal"], slot))
            begin(entry, now)

        def insert(document: dict[str, Any]) -> None:
            for old_id in [key for key, row in document["entries"].items() if abandoned(row, now)]:
                document["entries"].pop(old_id)
                document["retired"].pop(old_id, None)
            if replace:
                for row in document["entries"].values():
                    if row["owner"] != schedule.owner or row["state"] not in OPEN:
                        continue
                    if replace is True or replace(row):
                        end(row)
            document["entries"][entry_id] = entry

        self.change(insert)
        return Entry(self, entry_id)

    @staticmethod
    def _start_left(document: dict[str, Any], now: float) -> list[dict[str, Any]]:
        """Start each standing timer left ready, or end it when an equal one runs already; returns those it changed."""
        rows: list[dict[str, Any]] = list(document["entries"].values())
        found = [row for row in rows if left_ready(row, now)]
        for left in found:
            if any(row["state"] in ("active", "pending") and _job(row) == _job(left) for row in rows):
                end(left)
            else:
                begin(left, now)
        return found

    @staticmethod
    def _claim(document: dict, now: float) -> int:
        fired = 0
        for entry in document["entries"].values():
            if entry["state"] != "active" or entry["due"] > now:
                continue
            entry["pending"] = {
                "id": uuid.uuid4().hex,
                "scheduled_at": entry["due"],
                "fired_at": now,
                "slots": [slot for slot in entry["slots"] if slot["signal"] == entry["signal"]],
                "delivered": [],
            }
            entry["state"] = "pending"
            fired += 1
        return fired

    def _deliver(self, entry_id: str, now: float, lease: Lease) -> None:
        entry = self.get(entry_id).record
        pending = entry.get("pending")
        if pending is None:
            _log.warning("scheduler skipped stale pending entry %s: no pending details", entry_id)

            def mark_stale(current: dict[str, Any]) -> None:
                if current["state"] == "pending":
                    current["state"] = "stale"

            self.update(entry_id, mark_stale, lease=lease)
            return
        event = {
            **entry,
            "scheduled_at": pending["scheduled_at"],
            "fired_at": pending["fired_at"],
        }
        failed = []
        for connection in pending["slots"]:
            if self.get(entry_id).state != "pending":
                return
            verify_lease(self.state, lease)
            if connection["id"] in pending["delivered"]:
                continue
            slot = dict(connection)
            connection_id = slot.pop("id")
            slot.pop("signal")
            delivery_id = f"{pending['id']}:{connection_id}"
            try:
                if delivery_id not in pending.get("started", []):
                    with delivering(partial(self._start, entry_id, pending["id"], lease)):
                        restore(slot).deliver(event, delivery_id, self.state)
            except Exception as exc:
                failed.append(connection_id)
                _log.warning("scheduler slot delivery failed: entry %s slot %s error %r", entry_id, slot, exc)
                continue

            def acknowledge(current):
                if current["state"] == "pending":
                    current["pending"]["delivered"].append(connection_id)

            self.update(entry_id, acknowledge, lease=lease)
        if not failed:
            self.update(entry_id, lambda current: self._finish(current, now), lease=lease)

    def _start(self, entry_id: str, pending_id: str, lease: Lease, delivery_id: str) -> bool:
        """Mark the delivery started in the entry's pending row; False when it is marked or the entry moved on."""

        def mark(document: dict[str, Any]) -> bool:
            entry: dict[str, Any] = document["entries"].get(entry_id, {})
            pending: dict[str, Any] = entry.get("pending", {})
            started: list[str] = pending.get("started", [])
            if entry.get("state") != "pending" or pending["id"] != pending_id or delivery_id in started:
                return False
            pending["started"] = [*started, delivery_id]
            return True

        return self.change(mark, lease=lease)

    @staticmethod
    def _finish(entry: dict, now: float) -> None:
        if entry["state"] != "pending":
            return
        entry["state"] = "fired"
        if entry["kind"] == "cron":
            entry["state"] = "active"
            entry["due"] = next_due(entry["expression"], entry["timezone"], now)
        elif entry["kind"] == "interval":
            entry["state"] = "active"
            entry["due"] = now + entry["delay"]
        entry.pop("pending")

    def retire(self, entry_id: str) -> None:
        self.get(entry_id).cancel()
        self.change(lambda document: document["retired"].__setitem__(entry_id, True))

    def _reap(self, lease: Lease, now: float | None = None) -> None:
        """Drop retired entries, expired results and abandoned process timers."""
        now = time.time() if now is None else now

        def reap(document: dict[str, Any]) -> None:
            for entry_id in document["retired"]:
                document["entries"].pop(entry_id, None)
            document["retired"] = {}
            for entry_id in [key for key, entry in document["entries"].items() if abandoned(entry, now)]:
                document["entries"].pop(entry_id)

        self.change(reap, lease=lease)
        self._reap_wakes(now, lease)

    def _reap_wakes(self, now: float, lease: Lease | None = None) -> None:
        from scripts.events.redis_state import RedisStateStore

        if not isinstance(self.state, RedisStateStore):
            return
        if self._wake_reaper is None:
            self._wake_reaper = WakeReaper(self.state, self.name("entries"), self.key("wake:"), self.holder)
        self._wake_reaper.run(now, lease)

    def _reap_history(self, now: float) -> None:
        from scripts.events.redis_state import RedisStateStore

        if self.namespace or not isinstance(self.state, RedisStateStore):
            return
        if self._history_reaper is None:
            own = self.name("entries")
            siblings = own.removesuffix(f"{self.machine}.entries") if bucket() != BUCKET else ""
            self._history_reaper = HistoryReaper(self.state, own, siblings)
        self._history_reaper.run(now)

    @staticmethod
    def _has_work(document: dict[str, Any], now: float) -> bool:
        """True when an entry is due, pending or left ready, or a retired entry waits to be reaped."""
        if document["retired"]:
            return True
        return any(
            entry["state"] == "pending"
            or (entry["state"] == "active" and entry["due"] <= now)
            or left_ready(entry, now)
            or abandoned(entry, now)
            for entry in document["entries"].values()
        )

    def run_due(self, *, now: float | None = None) -> int:
        """Dispatch due entries under the dispatch lease and maintain orphan wake lists while idle."""
        now = time.time() if now is None else now
        document = self._read()[0]
        if not self._has_work(document, now):
            self._reap_wakes(now)
            self._reap_history(now)
            return 0
        with dispatch_lock(self.state, self.name("entries"), self.holder) as lease:
            found, fired = self.change(
                lambda document: (self._start_left(document, now), self._claim(document, now)), lease=lease
            )
            for left in found:
                _log.warning("scheduler found %s of %s left ready, now %s", left["id"], left["owner"], left["state"])
            for entry_id, entry in self.document()["entries"].items():
                if entry["state"] == "pending":
                    self._deliver(entry_id, now, lease)
            self._reap(lease, now)
        self._reap_history(now)
        return fired

    def collect_runs(self) -> int:
        """Collect the finished hive runs among the run orders this scheduler sent; return how many it collected."""
        from scripts.hive import run_collect
        from scripts.scheduler.slots import swarm_store

        return len(run_collect.poll(swarm_store(self.state).redis, self.key(run_collect.SENT)))

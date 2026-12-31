import hashlib
import os
import sys
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import replace
from threading import get_ident
from time import monotonic
from typing import Any

from scripts.events import deadlines, request_counts
from scripts.events.bus import Bus, StateConflict
from scripts.events.envelope import Envelope
from scripts.events.subjects import subject
from scripts.hive import scope
from scripts.hub import lease
from scripts.hub.inbox_wake_store import WakeRecords
from scripts.hub.registry import Reactor
from scripts.inbox import relay, wake
from scripts.inbox.bus import Message, SeatInbox, SentElsewhere
from scripts.inbox.seats import is_seat
from scripts.inbox.store import (
    CLOSED,
    REDELIVERED,
    REDELIVERER,
    SWEEP_RETRY_MS,
    Gone,
    InboxError,
    InboxStore,
    Item,
    redelivery_ms,
)
from scripts.swarm import outage
from scripts.swarm.delivery import HerdrMessenger
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import RedisStore, connect

PASS_ITEMS = 32
SIDE_BY_SIDE = 8


def _swarm_of(inbox: InboxStore, address: str) -> str:
    return address.partition("@")[2] if is_seat(address) else inbox.names.slug_of(address)


class InboxWake:
    def __init__(
        self,
        bus: Bus,
        store: Any = None,
        ledger: Any = None,
        herdr: Any = None,
        clock: lease.Clock = lease.wall_ms,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.bus = bus
        self.store = store
        self.ledger = ledger or LedgerClient(service=True)
        self.herdr = herdr or HerdrMessenger()
        self.clock = clock
        self.environ = os.environ if environ is None else environ
        self.records = WakeRecords(bus)
        self.state = self.records.state

    def reactor(self) -> Reactor:
        return Reactor(
            "inbox-wake",
            "swarm.*.inbox-wake.requested",
            self.handle,
            singleton=True,
            poll=self.flush,
            background_poll=True,
            side_by_side=SIDE_BY_SIDE,
        )

    def expiry_reactor(self) -> Reactor:
        return Reactor("inbox-wake-expiry", "swarm.*.deadline.expired", self.handle, singleton=True)

    @scope.one_pass()
    def handle(self, event: Envelope) -> None:
        if event.type == "inbox.wake" and event.entity == "inbox-wake":
            began, thread = monotonic(), get_ident()
            waited, calls = self.clock() - event.time, request_counts.CALLS[thread]
            relayed = self._observe(event)
            print(
                f"hub: inbox wake swarm={event.swarm} item={event.key} waited_ms={waited} "
                f"took_ms={(monotonic() - began) * 1000:.0f} bus_calls={request_counts.CALLS[thread] - calls} "
                f"relayed={'yes' if relayed else 'no'}",
                file=sys.stderr,
            )
        elif event.type == "deadline.expired" and event.data.get("kind") == "inbox":
            self._expire(event)

    def _observe(self, event: Envelope) -> str:
        """Relay the woken item when it waits in a hive for an address outside it, whose id is then returned, and
        schedule or end its deadline."""
        self.store = self.store or connect()
        inbox, item = self._mail(event.key)
        relayed = "" if item is None else relay.relay_item(inbox, item)
        if not self._open(event.key):
            self._end_wake(event.swarm, event.key)
            cancelled = deadlines.cancel(event, "inbox")
            self.bus.events.publish(deadlines.subject(cancelled), cancelled)
            return relayed
        key = self._key(event.swarm, event.key)
        entry = self.state.get(key)
        if entry is None:
            request = deadlines.schedule(event, "inbox", event.time)
            self.state.create(key, request.encode())
        else:
            request = Envelope.decode(entry.value)
        self.bus.events.publish(deadlines.subject(request), request)
        return relayed

    def _key(self, swarm: str, item: str) -> str:
        return hashlib.sha256(f"{swarm}\0{item}".encode()).hexdigest()

    @scope.one_pass()
    def flush(self, guard: Callable[[], bool] = lambda: True) -> None:
        self.store = self.store or connect()
        self._clear_alerts(guard)
        for inbox in InboxStore(self.store.redis).worlds():
            key = inbox.key("wake-outbox")
            now = self.clock()
            members = sorted(inbox.redis.smembers(key), key=lambda item_id: self._key(str(now), item_id))
            for item_id in members[:PASS_ITEMS]:
                if not guard():
                    return
                try:
                    item = inbox.get(item_id)
                except InboxError:
                    inbox.redis.srem(key, item_id)
                    continue
                swarm = _swarm_of(inbox, item.address)
                try:
                    if inbox.world and inbox.home(item.address) != inbox.world:
                        relay.relay_item(inbox, item)
                    elif swarm:
                        message = Message(item.id, item.sender, item.text, item.ref, item.fyi, item.task)
                        mail = SeatInbox(self.bus, swarm)
                        if is_seat(item.address):
                            mail.provision(item.address)
                        try:
                            mail.send(item.address, message)
                        except SentElsewhere:
                            self._wake(swarm, item)
                except Exception as exc:
                    print(
                        f"hub: inbox wake swarm={swarm} item={item.id} skipped: {type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )
                    continue
                if item.state in CLOSED:
                    inbox.note_closed(inbox.redis, item.id, item.address)
                inbox.redis.srem(key, item_id)
            if not self._end_names(inbox, now, guard):
                return
        self._end_old(guard)

    def _clear_alerts(self, guard: Callable[[], bool]) -> None:
        slugs = RedisStore(self.store.redis).slugs()
        for inbox in InboxStore(self.store.redis).worlds():
            for slug in slugs:
                if not guard():
                    return
                for action in wake.clear_alerts(inbox, slug, self.ledger, guard=guard, limit=PASS_ITEMS):
                    print(f"hub: inbox wake swarm={slug}: {action}", file=sys.stderr)

    def _end_names(self, inbox: InboxStore, now: int, guard: Callable[[], bool]) -> bool:
        """Remove the send names of the items noted as closed; False once guard refuses. A name stays while its item is
        open in any world, as after a hive member's copy of a relayed item was cancelled."""
        for item_id, address in inbox.closed_names(now, PASS_ITEMS):
            if not guard():
                return False
            swarm = _swarm_of(inbox, address)
            try:
                if swarm and not self._open(item_id):
                    self._end_wake(swarm, item_id)
                    SeatInbox(self.bus, swarm).forget_send(item_id)
            except Exception as exc:
                print(
                    f"hub: inbox wake swarm={swarm} item={item_id} keeps its send name: {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                inbox.put_off_note(item_id, address, now + SWEEP_RETRY_MS)
                continue
            inbox.drop_note(item_id, address)
        return True

    def _end_wake(self, swarm: str, item_id: str) -> None:
        key = self._key(swarm, item_id)
        entry = self.state.get(key)
        if entry is None:
            return
        request = Envelope.decode(entry.value)
        if request.type != "deadline.cancelled":
            source = replace(
                request, id=f"closed-{request.id}", entity="inbox-wake", key=item_id, version=request.version + 1
            )
            request = deadlines.cancel(source, "inbox")
        self.bus.events.publish(deadlines.subject(request), request)
        if not self.records.forget(key, entry.revision):
            raise StateConflict("wake record changed during close")

    def _end_old(self, guard: Callable[[], bool]) -> None:
        if not guard():
            return
        try:
            for entry in self.records.page(PASS_ITEMS):
                if not guard():
                    return
                request = Envelope.decode(entry.value)
                item_id = request.data["key"]
                if not self._open(item_id):
                    self._end_wake(request.swarm, item_id)
        except Exception as exc:
            print(f"hub: inbox wake cleanup keeps its records: {type(exc).__name__}: {exc}", file=sys.stderr)

    def _open(self, item_id: str) -> bool:
        for world in InboxStore(self.store.redis).worlds():
            with suppress(Gone):
                if world.get(item_id).state not in CLOSED:
                    return True
        return False

    def _wake(self, swarm: str, item) -> None:
        request = Envelope(
            id=f"wake-{item.id}-{self._key(swarm, item.address)[:16]}",
            type="inbox.wake",
            swarm=swarm,
            entity="inbox-wake",
            key=item.id,
            version=1,
            time=item.created_at,
            author=item.sender,
            data={"address": item.address},
        )
        self.bus.events.publish(subject(swarm, "inbox-wake", "requested"), request)

    def _mail(self, item_id):
        inbox = InboxStore(self.store.redis)
        for world in inbox.worlds():
            if world.redis.exists(world.key("item", item_id)):
                return world, world.get(item_id)
        return inbox, None

    def _expire(self, event: Envelope) -> None:
        key = self._key(event.swarm, event.data["key"])
        entry = self.state.get(key)
        if entry is None:
            return
        request = Envelope.decode(entry.value)
        self.store = self.store or connect()
        if not self._open(event.data["key"]):
            self._end_wake(event.swarm, event.data["key"])
            return
        if request.cause == event.id:
            self.bus.events.publish(deadlines.subject(request), request)
            return
        if request.type != "deadline.scheduled" or (event.cause, event.version) != (request.id, request.version):
            return
        self.store = self.store or connect()
        inbox, item = self._mail(event.data["key"])
        now, window = self.clock(), wake.window_ms(self.environ)
        if item is not None and item.state == "delivered":
            inbox.requeue(item.id, REDELIVERER, REDELIVERED, now - redelivery_ms(self.environ))
            item = inbox.get(item.id)
        agents = [agent for agent in self.store.agents(event.swarm) if agent.state != "finished"]
        if (
            item is not None
            and item.state == "pending"
            and not item.fyi
            and not outage.shared_open(self.store, event.swarm, now)
        ):
            clock = wake._Clock(now, window, wake.quiet_ms(self.environ))
            for action in wake.wake_item(inbox, event.swarm, agents, self.herdr, self.ledger, item, clock):
                print(f"hub: inbox wake swarm={event.swarm}: {action}", file=sys.stderr)
        inbox, item = self._mail(event.data["key"])
        due = self._due(inbox, event.swarm, agents, item, now, window)
        source = replace(
            request,
            id=event.id,
            entity="inbox-wake",
            key=event.data["key"],
            version=request.version + 1,
        )
        next_request = deadlines.cancel(source, "inbox") if due is None else deadlines.schedule(source, "inbox", due)
        self.state.update(key, next_request.encode(), entry.revision)
        self.bus.events.publish(deadlines.subject(next_request), next_request)

    def _due(
        self, inbox: InboxStore, slug: str, agents: list[Any], item: Item | None, now: int, window: int
    ) -> int | None:
        if item is not None and item.state == "delivered":
            return max(now + window, item.updated_at + redelivery_ms(self.environ))
        if item is None or item.state != "pending" or item.fyi:
            return None
        history = inbox.history(item.id)
        if any(row.get("event") == wake.TO_OPERATOR for row in history):
            return None
        receiver, held = wake._receiver(inbox, item.address)
        since = wake._seat_clock(
            inbox, receiver, held, {agent.name for agent in agents}, wake._swarm_config(inbox, slug)
        )
        records = outage.shared(self.store, slug, now)
        if since is None or any(record["ended_at"] is None for record in records.values()):
            return now + window
        last = wake.last_step(since, history)
        due = last + window + outage.paused_in(records, last, now)
        return due if due > now else now + window

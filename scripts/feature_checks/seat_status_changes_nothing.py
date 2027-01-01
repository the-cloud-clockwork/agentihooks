"""Live check that the installed seat status names a seat's consumer, its positions, its session and its open timers and
changes nothing, asked over a bus and records in memory. A seat without a consumer stays without one."""

import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

SWARM, SESSION, PRIVATE = "probe", "session", "private words"
DUE = 2_000_000_000.0


class _Server:
    """The bus in memory as the message server shows it, which also tells what it holds of a consumer."""

    def __init__(self, bus: Any) -> None:
        self.bus, self.provisioned = bus, False

    def opened(self, config: Any) -> "_Server":
        self.provisioned |= config.provision
        return self

    def close(self) -> None:
        """One bus answers every connection of a read, so it stays open."""

    def state(self, bucket: str) -> Any:
        return self.bus.state(bucket)

    def consumer_info(self, durable: str, swarm: str | None = None) -> Any:
        held = self.bus.events._consumers.get(durable)
        if held is None:
            return None
        taken, acked = self.positions(held)
        return SimpleNamespace(
            name=durable,
            created=SimpleNamespace(isoformat=lambda: str(held.created)),
            delivered=SimpleNamespace(consumer_seq=taken, stream_seq=taken),
            ack_floor=SimpleNamespace(consumer_seq=acked, stream_seq=acked),
        )

    def positions(self, held: Any) -> tuple[int, int]:
        waiting = sum(not message.settled for message in held._pending._messages)
        return held._cursor, held._cursor - waiting

    def holds(self) -> tuple[Any, ...]:
        """Everything a read could have changed."""
        events = self.bus.events
        consumers = {name: self.positions(held) for name, held in events._consumers.items()}
        states = {name: (len(state._history), dict(state._current)) for name, state in self.bus._buckets.items()}
        return len(events.entries), consumers, states, self.provisioned


def _entries(prefix: str, seat: str, other: str) -> bytes:
    """A scheduler document with one open and one ended timer of the seat and an open one of another seat."""
    rows = [("open", "ready", seat), ("ended", "cancelled", seat), ("other", "ready", other)]
    entries = {
        f"{prefix}-{name}": {
            "id": f"{prefix}-{name}",
            "kind": "timer",
            "state": state,
            "payload": PRIVATE,
            "due": DUE,
            "slots": [{"kind": "inbox", "address": address}],
        }
        for name, state, address in rows
    }
    return json.dumps({"entries": entries}).encode()


def _timer(name: str) -> dict[str, Any]:
    return {"id": name, "kind": "timer", "state": "ready", "due": DUE}


def read_only() -> bool:
    """Whether two reads give the seat's own facts and no message text, and leave bus and records as they were."""
    from scripts.events import memory, scheduler_state
    from scripts.events.config import BACKEND_ENV, URL_ENV, BusConfig
    from scripts.inbox import inspection
    from scripts.inbox.bus import Message, SeatInbox, durable_name
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.seats import SeatRegistry, seat_address
    from scripts.scheduler.core import Scheduler, bucket
    from scripts.swarm import fresh_proof, naming, seat_crons
    from scripts.swarm.store import RedisStore

    seat, other, bare = (seat_address(SWARM, naming.seat_label("eng", number)) for number in (1, 2, 3))
    environ = {BACKEND_ENV: "nats", URL_ENV: "nats://probe.invalid", scheduler_state.BACKEND_ENV: "bus"}
    server, records = _Server(memory.open_bus(BusConfig())), cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    client = StoreClient(lambda: records)
    SeatRegistry(client).occupy(seat, SESSION, 1)
    shared = seat_crons.document(RedisStore(client), SWARM)
    shared.state.create(shared.name("entries"), _entries("shared", seat, other))
    host = Scheduler(server.state(bucket(environ)))
    host.state.create(host.name("entries", environ), _entries("host", seat, other))
    mail = SeatInbox(server.bus, SWARM)
    reader = mail.consumer(seat, SESSION)
    for name in ("first", "second"):
        mail.send(seat, Message(name, "sender", PRIVATE))
    reader.confirm(reader.fetch(2, 0)[0])
    before = server.holds(), records._revision
    held = Mock(return_value=records)
    with patch.multiple(inspection, open_bus=server.opened, Answering=held):
        found, again, empty = (inspection.read(address, environ) for address in (seat, seat, bare))
    after = server.holds(), records._revision
    server.bus.close()
    taken, acked = before[0][1][durable_name(SWARM, seat)]
    consumer = cast(dict[str, Any], found["consumer"] or {})
    return (
        before == after
        and found == again
        and consumer.get("name") == durable_name(SWARM, seat)
        and (consumer["delivered"]["stream_seq"], consumer["ack_floor"]["stream_seq"]) == (taken, acked)
        and taken > acked > 0
        and found["session"] == SESSION
        and found["timers"] == [_timer("host-open"), _timer("shared-open")]
        and PRIVATE not in json.dumps(found)
        and (empty["consumer"], empty["timers"]) == (None, [])
    )

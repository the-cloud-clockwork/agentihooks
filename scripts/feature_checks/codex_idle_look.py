from collections.abc import Callable
from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

from scripts.codex_session import protocol
from scripts.events import memory, state
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.hive import scope
from scripts.inbox import bus, codex, record_bell
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.store import InboxStore
from scripts.swarm import fresh_proof, naming

LOOKS = 10
SETTLED = 3


def asks_once() -> bool:
    me = naming.build("engineer", "a1b2c3", 1)
    slug = cast(Any, naming).proof_slug({"AGENTIHOOKS_AGENT_NAME": me, "AGENTIHOOKS_SWARM_TASK": "codexidlelook"})
    seat = f"{naming.seat_label('eng', 1)}@{slug}"
    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    questions: list[int] = []

    def moved(keys: list[str], after: int) -> tuple[bool, int]:
        sent = records.sent
        found = records.many(keys)
        records.sent = sent
        questions.append(after)
        return after == 0 or any(one.revision > after for one in found.values()), records._revision

    records.moved, records.tells_moves = moved, True
    redis: Any = StoreClient(lambda: records)
    transport = Mock()
    transport.require.return_value = SimpleNamespace(active_turn_id="")
    transport.watched.return_value = []

    def publish(send: Callable[[], None]) -> None:
        send()

    transport.publish.side_effect = publish
    connection = Mock(spec=protocol.Connection)
    binding = codex.Binding(connection, "probe-thread", me, "probe-owner", transport)
    timing = codex.Timing(clock=lambda: 0.0, now_ms=records.now_ms)
    feed_bus = cast(Bus, memory.open_bus(BusConfig()))
    submitted: list[str] = []

    def start_turn(connection: protocol.Connection, thread: str, text: str) -> str:
        submitted.append(text)
        return "probe-turn"

    with (
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(scope, "members", return_value=[]),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(redis, "scan_iter", return_value=()),
        patch.object(protocol, "resume_thread"),
        patch.object(protocol, "read_thread", return_value={"turns": []}),
        patch.object(protocol, "start_turn", start_turn),
        patch.object(bus.SeatConsumer, "fetch", return_value=[]) as fetch,
        redirect_stderr(StringIO()),
    ):
        inbox = InboxStore(redis, world="", session_id="probe-thread")
        inbox.seats.occupy(seat, me, 1)
        feed = bus.SeatFeed(lambda: feed_bus, inbox, me, binding.thread_id)
        pump = codex.Pump(inbox, binding, timing, feed=feed)
        try:
            pump.start()
            for _ in range(SETTLED):
                pump.step()
            before = records.sent, len(questions), transport.require.call_count, fetch.call_count
            for _ in range(LOOKS):
                pump.step()
            after = records.sent, len(questions), transport.require.call_count, fetch.call_count
            quiet = after == (before[0], before[1] + LOOKS, before[2], before[3])
            item = inbox.send("operator", me, "after ten idle looks")
            pump.step()
            return (
                quiet
                and len(submitted) == 1
                and submitted[0].endswith("\n\nafter ten idle looks")
                and inbox.get(item.id).state == "delivered"
            )
        finally:
            feed.close()
            connection.close()

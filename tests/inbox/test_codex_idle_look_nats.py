"""What the inbox pump of a Codex agent asks a real message server while nothing waits, and what ends its quiet."""

import os
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events.request_counts import RequestCounts
from scripts.inbox.bus import Message, SeatFeed, SeatInbox
from tests import store_double
from tests.events.nats_server import running
from tests.inbox.records_backend import opened
from tests.inbox.test_codex_pump import ME, SLUG, THREAD
from tests.inbox.test_codex_pump_bus import SEAT, BusRig

pytestmark = [pytest.mark.xdist_group("nats-inbox"), pytest.mark.wall_clock, pytest.mark.integration]
LOOKS = 10
SETTLED = 3


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("codex-look") / "nats") as address:
        yield address


@pytest.fixture
def feed_bus(url: str) -> Iterator[Any]:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    bus = open_bus(BusConfig(backend="nats", url=url))
    yield bus
    bus.close()


@pytest.fixture
def rig(url: str, feed_bus: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A started pump of a seated agent with nothing to do."""
    with opened(url, f"codex-{secrets.token_hex(4)}") as client:

        def kept(server: object) -> Any:
            return client

        monkeypatch.setattr(store_double, "StoreDouble", kept)
        made: Any = BusRig()
        made.store.seats.occupy(SEAT, ME, 1)
        made.feed_for = lambda store: SeatFeed(lambda: feed_bus, store, ME, THREAD)  # pyright: ignore[reportUnknownLambdaType]
        made.pump = made.new_pump()
        made.pump.start()
        for _ in range(SETTLED):
            made.pump.step()
        yield made


@pytest.fixture
def asked(rig: Any, feed_bus: Any) -> Callable[[], int]:
    """How many requests the connections of the pump made since the last call."""
    counts = RequestCounts(Path(os.devnull))
    for bus in (rig.store.redis.store.records.bus, feed_bus):
        counts.attach(bus._nc)
    return lambda: sum(row["requests"] for row in counts.take())


@pytest.mark.feature("codex-idle-look-asks-once")
def test_ten_idle_looks_of_the_pump_ask_ten_questions(rig: Any, asked: Callable[[], int]) -> None:
    asked()
    for _ in range(LOOKS):
        rig.pump.step()
    assert asked() == LOOKS


@pytest.mark.feature("codex-idle-look-asks-once")
@pytest.mark.parametrize("address", [ME, SEAT])
def test_a_write_of_the_operator_is_submitted_at_the_next_look(rig: Any, feed_bus: Any, address: str) -> None:
    item = rig.store.send("operator", address, "hello")
    if address == SEAT:
        SeatInbox(feed_bus, SLUG).send(SEAT, Message(item.id, "operator", "hello"))
    rig.pump.step()
    assert [turn["inputs"][0].endswith("\n\nhello") for turn in rig.server.turns] == [True]
    assert rig.store.get(item.id).state == "delivered"


@pytest.mark.feature("codex-idle-look-asks-once")
def test_the_receipt_of_a_seat_item_is_settled_at_the_look_after_its_confirmation(rig: Any, feed_bus: Any) -> None:
    item = rig.store.send("alice", SEAT, "hello")
    SeatInbox(feed_bus, SLUG).send(SEAT, Message(item.id, "alice", "hello"))
    for _ in range(SETTLED):
        rig.pump.step()
    assert set(rig.pump.feed.held) == {item.id}
    rig.store.confirm_shown(ME, rig.store.get(item.id).updated_at + 1)
    rig.pump.step()
    assert rig.pump.feed.held == {}

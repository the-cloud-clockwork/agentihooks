import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from urllib.request import urlopen

import pytest

from scripts.events import nats
from scripts.events.bus import CallRanOut, calls_within
from scripts.events.config import BusConfig
from scripts.feature_checks import bus_open_failure
from scripts.swarm import fresh_proof
from tests.held_port import held_port

from . import nats_server

FEATURE = "failed-bus-opening-closes-client"
pytestmark = pytest.mark.unit
SETTLED_S = 5
FIRST = ConnectionAbortedError("the setup after the connection failed")


@pytest.fixture
def server(tmp_path: Path) -> Iterator[tuple[str, str]]:
    """Yield the client address and the monitoring address of a running server."""
    watched: list[int] = []

    def command(port: int) -> list[str]:
        watched.append(held_port())
        place = ["-a", "127.0.0.1", "-p", str(port), "-m", str(watched[-1])]
        return [nats_server.binary(), "-js", "-sd", str(tmp_path / "store"), *place]

    with nats_server.on_free_port(command, tmp_path / "server.log") as port:
        yield f"nats://127.0.0.1:{port}", f"http://127.0.0.1:{watched[-1]}/connz"


def _connections(monitoring: str, wanted: int) -> int:
    """The open connections the server counts, read until it counts the wanted number or SETTLED_S passed."""
    stop = time.monotonic() + SETTLED_S
    while True:
        with urlopen(monitoring, timeout=SETTLED_S) as answer:
            count = json.load(answer)["num_connections"]
        if count == wanted or time.monotonic() >= stop:
            return count
        time.sleep(0.05)


def _bus_threads() -> set[threading.Thread]:
    return {thread for thread in threading.enumerate() if thread.name == "agentihooks-nats-bus"}


@pytest.mark.feature("failed-bus-opening-closes-client")
def test_an_opening_that_fails_after_the_connection_leaves_no_connection(
    server: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, monitoring = server
    seen: list[int] = []

    def fail(_client: object) -> None:
        seen.append(_connections(monitoring, 1))
        raise FIRST

    monkeypatch.setattr(nats.request_counts, "attach", fail)
    before = _bus_threads()
    with pytest.raises(ConnectionAbortedError) as caught:
        nats.open_bus(BusConfig(backend="nats", url=url))
    assert caught.value is FIRST
    assert seen == [1]
    assert _connections(monitoring, 0) == 0
    assert _bus_threads() == before


@pytest.mark.feature("failed-bus-opening-closes-client")
def test_an_opening_cut_by_the_deadline_its_calls_share_leaves_no_connection(
    server: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, monitoring = server

    async def silent(*_asked: object) -> str:
        await nats.asyncio.sleep(60)
        return ""

    monkeypatch.setattr(nats, "root_stream", silent)
    with pytest.raises(CallRanOut, match="silent had no end after"), calls_within(2):
        nats.open_bus(BusConfig(backend="nats", url=url))
    assert _connections(monitoring, 0) == 0


@pytest.mark.feature("failed-bus-opening-closes-client")
@pytest.mark.xdist_group("hook-handshake-isolation")
@pytest.mark.parametrize("deadline_s", [2, 6])
def test_an_opening_cut_inside_its_first_handshake_leaves_no_connection(
    server: tuple[str, str], monkeypatch: pytest.MonkeyPatch, deadline_s: float
) -> None:
    url, monitoring = server
    entered: list[int] = []

    async def handshake(client: nats.Client) -> None:
        entered.append(_connections(monitoring, 1))
        await nats.asyncio.sleep(60)

    monkeypatch.setattr(nats.Client, "_process_connect_init", handshake)
    with pytest.raises(CallRanOut, match="_first_connect had no end after") as caught, calls_within(deadline_s):
        nats.open_bus(BusConfig(backend="nats", url=url))
    assert entered == [1]
    remaining = _connections(monitoring, 0)
    assert remaining == 0, f"{remaining} connection remains after {caught.value}"


@pytest.mark.feature("failed-bus-opening-closes-client")
def test_a_bus_that_opens_keeps_its_connection_until_it_is_closed(server: tuple[str, str]) -> None:
    url, monitoring = server
    opened = nats.open_bus(BusConfig(backend="nats", url=url))
    try:
        assert _connections(monitoring, 1) == 1
    finally:
        opened.close()
    assert _connections(monitoring, 0) == 0


async def _never_ends() -> None:
    await nats.asyncio.Event().wait()


@pytest.mark.wall_clock
@pytest.mark.feature("failed-bus-opening-closes-client")
@pytest.mark.parametrize(
    "close", [AsyncMock(side_effect=OSError("close refused")), _never_ends], ids=["close fails", "close never ends"]
)
@pytest.mark.parametrize("stage", ["handshake", "setup"])
def test_the_first_error_is_raised_in_time_when_the_close_fails_or_hangs(
    monkeypatch: pytest.MonkeyPatch, close: object, stage: str
) -> None:
    client = Mock(
        connect=AsyncMock(side_effect=FIRST if stage == "handshake" else None),
        close=Mock(side_effect=close),
        options={},
    )
    client.jetstream.side_effect = FIRST
    monkeypatch.setattr(nats, "Client", Mock(return_value=client))
    before, began = _bus_threads(), time.monotonic()
    with pytest.raises(ConnectionAbortedError) as caught:
        nats.open_bus(BusConfig(backend="nats", url="nats://localhost:4222"))
    assert caught.value is FIRST
    client.close.assert_called_once_with()
    assert time.monotonic() - began < 3 * nats.FAILED_OPEN_CLOSE_S
    assert _bus_threads() == before


@pytest.mark.feature("failed-bus-opening-closes-client")
def test_the_fresh_session_check_passes_and_is_registered() -> None:
    assert fresh_proof.CHECKS[FEATURE] is bus_open_failure.no_connection_left
    assert bus_open_failure.no_connection_left()


@pytest.mark.feature("failed-bus-opening-closes-client")
def test_the_fresh_session_check_fails_once_the_client_stays_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bus_open_failure, "LIMIT_S", 0.3)
    monkeypatch.setattr(nats.Client, "close", AsyncMock())
    assert not bus_open_failure.no_connection_left()

"""What the bus asks again once a message server restarted under it, and what it sends once only."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from typing import Any

import pytest
from nats.errors import TimeoutError as NoAnswer
from nats.js.errors import ServerError

from scripts.events import nats
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.factory import open_bus

from .nats_server import running

pytestmark = pytest.mark.xdist_group("nats-inbox")

INFO = "$JS.API.STREAM.INFO.AGENTIHOOKS-DEAD"


def offline() -> ServerError:
    return ServerError(code=500, err_code=10118, description="stream is offline")


def asking(*answers: Any) -> tuple[Callable[..., Coroutine[Any, Any, dict[str, Any]]], list[str]]:
    """The seam over a server that gives answers in turn, the last one for good, and the subjects it was asked."""
    asks: list[str] = []

    async def ask(subject: str, req: bytes = b"", timeout: float = 5) -> dict[str, Any]:
        answer = answers[min(len(asks), len(answers) - 1)]
        asks.append(subject)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return nats.Refusals().ending(ask), asks


@pytest.mark.feature("pass-survives-server-restart")
def test_a_read_of_a_stream_that_is_offline_once_gets_its_answer() -> None:
    asked, asks = asking(offline(), {"config": {}})
    assert asyncio.run(asked(INFO)) == {"config": {}}
    assert asks == [INFO, INFO]


@pytest.mark.feature("pass-survives-server-restart")
def test_a_stream_that_stays_offline_ends_the_read_with_the_same_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.events.nats_again.AGAIN_S", 0.6)
    away = offline()
    asked, asks = asking(away)
    with pytest.raises(ServerError) as raised:
        asyncio.run(asked(INFO))
    assert raised.value is away
    assert 1 < len(asks) < 6


@pytest.mark.feature("pass-survives-server-restart")
@pytest.mark.parametrize("name", ["STREAM.PURGE.INFO", "STREAM.MSG.DELETE.S", "STREAM.CREATE.S", "CONSUMER.CREATE.S"])
def test_a_request_that_changes_the_server_is_sent_once(name: str) -> None:
    asked, asks = asking(offline(), {})
    with pytest.raises(ServerError):
        asyncio.run(asked(f"$JS.API.{name}"))
    assert len(asks) == 1


@pytest.mark.feature("pass-survives-server-restart")
@pytest.mark.parametrize("error", [NoAnswer(), ServerError(code=500, err_code=10049)], ids=["silent", "other error"])
def test_a_read_that_failed_on_a_connection_that_stands_is_asked_once(error: Exception) -> None:
    asked, asks = asking(error, {})
    with pytest.raises(type(error)):
        asyncio.run(asked(INFO))
    assert len(asks) == 1


@pytest.fixture
def bus(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    with running(tmp_path_factory.mktemp("again") / "nats") as url:
        opened = open_bus(BusConfig(backend="nats", url=url))
        yield opened
        opened.close()


def losing(
    bus: Any, call: Callable[..., Awaitable[Any]], lands: bool
) -> tuple[Callable[..., Awaitable[Any]], list[int]]:
    """call, whose first sending has no answer because the connection falls, after the server took it or before."""
    sent: list[int] = []

    async def lost(*args: Any, **kwargs: Any) -> Any:
        sent.append(len(sent))
        if len(sent) > 1:
            return await call(*args, **kwargs)
        if lands:
            await call(*args, **kwargs)
        await bus._nc._process_op_err(ConnectionResetError("the server restarts"))
        await asyncio.sleep(5)
        raise NoAnswer

    return lost, sent


@pytest.mark.feature("pass-survives-server-restart")
def test_a_state_write_lost_with_its_connection_is_sent_again(bus: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    store = bus.state("again")
    first = store.create("key", b"one")
    lost, sent = losing(bus, store._kv.update, lands=False)
    monkeypatch.setattr(store._kv, "update", lost)
    assert store.update("key", b"two", first) > first
    assert len(sent) == 2
    assert store.get("key").value == b"two"


@pytest.mark.feature("pass-survives-server-restart")
def test_a_state_write_that_landed_before_the_drop_ends_without_an_answer(
    bus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = bus.state("again")
    first = store.create("key", b"one")
    lost, sent = losing(bus, store._kv.update, lands=True)
    monkeypatch.setattr(store._kv, "update", lost)
    with pytest.raises(NoAnswer):
        store.update("key", b"two", first)
    assert len(sent) == 2
    assert store.get("key").revision == first + 1


@pytest.mark.feature("pass-survives-server-restart")
@pytest.mark.parametrize("lands", [True, False])
def test_an_event_lost_with_its_connection_is_stored_once(
    bus: Any, monkeypatch: pytest.MonkeyPatch, lands: bool
) -> None:
    event = Envelope("e1", "task.claimed", "s", "task", "t1", 1, 0, "a", {})
    lost, sent = losing(bus, bus._js.publish, lands)
    monkeypatch.setattr(bus._js, "publish", lost)
    assert bus.events.publish("swarm.s.task.claimed", event)
    assert len(sent) == 2
    assert bus._loop.run(bus._js.stream_info(nats.EVENT_STREAM)).state.messages == 1

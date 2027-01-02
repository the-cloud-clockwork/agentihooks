"""The record store while the message server it asks is stopped and started again."""

import asyncio
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from nats.errors import TimeoutError as BusTimeout

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox.record_store import Answering
from scripts.inbox.records import Step, Write
from scripts.storage.errors import StoreSilent
from tests.events import nats_server
from tests.held_port import held_port

pytestmark = pytest.mark.xdist_group("nats-inbox")


class Server:
    """One message server that keeps its port and its store over a restart."""

    def __init__(self, store: Path) -> None:
        self.store, self.port = store, held_port()
        self.start()

    def start(self) -> None:
        command = [nats_server.binary(), "-js", "-a", "127.0.0.1", "-p", str(self.port), "-sd", str(self.store)]
        self.process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        nats_server.wait_listening(self.port, self.process)

    def freeze(self) -> None:
        self.process.send_signal(signal.SIGSTOP)

    def kill(self) -> None:
        self.process.kill()
        self.process.wait(10)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    found = Server(tmp_path / "nats")
    yield found
    found.kill()


@pytest.fixture
def records(server: Server) -> Iterator[Answering]:
    bus = open_bus(BusConfig(backend="nats", url=f"nats://127.0.0.1:{server.port}"))
    found = Answering(bus, "restart")
    found.provision()
    for key in ("a", "b"):
        found.run(lambda step, key=key: step.put(key, b"1"))
    yield found
    bus.close()


def under_restart[T](records: Answering, server: Server, call: Callable[[], T], returns: bool = True) -> T:
    """What call answers when the server goes away after it was asked, and with returns comes back."""
    sent = records.bus._nc.stats["out_msgs"]
    with ThreadPoolExecutor(1) as pool:
        answer = pool.submit(call)
        stop = time.monotonic() + 5
        while records.bus._nc.stats["out_msgs"] == sent and time.monotonic() < stop:
            time.sleep(0.01)
        time.sleep(0.1)
        server.kill()
        if returns:
            server.start()
        return answer.result(25)


@pytest.mark.feature("pass-survives-server-restart")
def test_a_read_whose_server_restarts_gets_its_answer(records: Answering, server: Server) -> None:
    server.freeze()
    found = under_restart(records, server, lambda: records.many(["a", "b"]))
    assert {key: record.value for key, record in found.items()} == {"a": b"1", "b": b"1"}


@pytest.mark.feature("pass-survives-server-restart")
def test_a_read_of_a_store_that_stays_away_ends_as_silent(
    records: Answering, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.events.nats_again.AGAIN_S", 1.0)
    server.freeze()
    with pytest.raises(StoreSilent, match="nats did not answer"):
        under_restart(records, server, lambda: records.many(["a", "b"]), returns=False)


@pytest.mark.feature("pass-survives-server-restart")
def test_a_step_whose_server_restarts_before_it_took_the_commit_is_stored(records: Answering, server: Server) -> None:
    bodies: list[int] = []

    def body(step: Step) -> None:
        bodies.append(1)
        for key in ("a", "b"):
            step.put(key, b"2")
        server.freeze()

    under_restart(records, server, lambda: records.run(body))
    assert {key: record.value for key, record in records.many(["a", "b"]).items()} == {"a": b"2", "b": b"2"}
    assert len(bodies) == 1


def losing(records: Answering, monkeypatch: pytest.MonkeyPatch, lands: bool) -> list[int]:
    """Cut the connection under the first batch, after the server took it or before; the list counts the batches."""
    batch, sent = records._batch, list[int]()

    async def lost(*args: Any, **kwargs: Any) -> Any:
        sent.append(len(sent))
        if len(sent) > 1:
            return await batch(*args, **kwargs)
        if lands:
            await batch(*args, **kwargs)
        await records.bus._nc._process_op_err(ConnectionResetError("the server restarts"))
        await asyncio.sleep(5)
        raise BusTimeout

    monkeypatch.setattr(records, "_batch", lost)
    return sent


@pytest.mark.feature("pass-survives-server-restart")
def test_a_step_that_landed_before_the_drop_is_told_as_stored_once(
    records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    newest = records.get("b").revision
    sent, bodies = losing(records, monkeypatch, lands=True), list[int]()

    def body(step: Step) -> None:
        bodies.append(1)
        step.put_part("part", b"beside", fresh=True)
        step.put("a", b"2")

    records.run(body)
    assert (len(sent), len(bodies)) == (2, 1)
    assert [records.get(key).revision for key in ("part", "a")] == [newest + 1, newest + 2]


@pytest.mark.feature("pass-survives-server-restart")
def test_a_write_without_a_guard_is_sent_once(records: Answering, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = losing(records, monkeypatch, lands=False)
    with pytest.raises((BusTimeout, StoreSilent)):
        records.load({"a": Write(b"2")})
    assert len(sent) == 1
    assert records.get("a").value == b"1"

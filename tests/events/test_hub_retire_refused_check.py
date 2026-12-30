"""The fresh session check of the retirement answers no on a build whose rounds meet a refused delete, and the retirement
puts off what it cannot finish."""

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events import memory
from scripts.events.bus import BusClosed
from scripts.events.config import BusConfig
from scripts.events.nats_readers import Readers
from scripts.feature_checks import hub_retire_refused as probe
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.fixture
def server() -> Any:
    server = probe.Server()
    server.granted = True
    server.round_ended.set()
    return server


def hub(server: Any, states: dict[str, str], *durables: str) -> Readers:
    positions = memory.open_bus(BusConfig()).state(probe.READER)
    return Readers(asyncio.run, server, positions, lambda swarms: states, durables or (probe.READER,))


def retiring(readers: Readers) -> list[str]:
    opened = readers.select([probe.RUNNING, probe.STOPPED])
    probe.settled()
    return opened


@pytest.mark.feature("hub-retire-refused-beside-rounds")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["hub-retire-refused"] is probe.beside_rounds
    assert probe.beside_rounds() is True


def _inside_the_round(monkeypatch: pytest.MonkeyPatch) -> None:
    def select(self: Any, swarms: list[str]) -> list[str]:
        self._ended = {probe.STOPPED}
        self._remove("stream", probe.READER, probe.READER)
        return [probe.RUNNING]

    monkeypatch.setattr(probe, "HELD_S", 0.05)
    monkeypatch.setattr(Readers, "select", select)


def _tried_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.events.nats_readers.AGAIN_MS", 1)


def _told_each_time(monkeypatch: pytest.MonkeyPatch) -> None:
    put_off = Readers._put_off  # pyright: ignore[reportPrivateUsage]

    def telling(self: Any, swarm: str, what: str, error: Exception) -> None:
        self._told.clear()
        put_off(self, swarm, what, error)

    monkeypatch.setattr(Readers, "_put_off", telling)


@pytest.mark.feature("hub-retire-refused-beside-rounds")
@pytest.mark.parametrize("plant", [_inside_the_round, _tried_at_once, _told_each_time])
def test_the_check_refuses_a_build_that_meets_the_refusal_in_its_rounds(
    monkeypatch: pytest.MonkeyPatch, plant: Callable[[pytest.MonkeyPatch], None]
) -> None:
    plant(monkeypatch)
    assert probe.beside_rounds() is False


@pytest.mark.feature("hub-retire-refused-beside-rounds")
@pytest.mark.parametrize("unreadable", [False, True])
def test_a_swarm_that_runs_again_during_its_retirement_keeps_its_other_readers(
    server: Any, monkeypatch: pytest.MonkeyPatch, unreadable: bool
) -> None:
    states = {probe.RUNNING: "running", probe.STOPPED: "stopped"}
    readers = hub(server, states, "hub-one", "hub-two")
    delete, meanwhile = server.delete_consumer, list[object]()

    def lost(_: str, state: str | None) -> bool:
        raise ConnectionError("the place store gave no answer")

    async def reopened(stream: str, name: str) -> bool:
        states[probe.STOPPED] = "running"
        with monkeypatch.context() as patched:
            if unreadable:
                patched.setattr(readers, "_over", lost)
            try:
                meanwhile.append(readers.select([probe.RUNNING, probe.STOPPED]))
            except ConnectionError:
                meanwhile.append("unreadable")
        return await delete(stream, name)

    server.delete_consumer = reopened
    assert retiring(readers) == [probe.RUNNING]
    assert meanwhile == ["unreadable" if unreadable else [probe.RUNNING]]
    assert server.gone == {"hub-one"}
    assert retiring(readers) == [probe.RUNNING, probe.STOPPED]


@pytest.mark.feature("hub-retire-refused-beside-rounds")
def test_a_swarm_whose_retirement_died_opens_when_it_runs_again(server: Any) -> None:
    readers: Any = hub(server, {probe.RUNNING: "running", probe.STOPPED: "running"})
    readers._retiring = probe.STOPPED
    assert retiring(readers) == [probe.RUNNING, probe.STOPPED]


@pytest.mark.feature("hub-retire-refused-beside-rounds")
@pytest.mark.parametrize(
    ("call", "error", "told"),
    [
        (
            "stream_info",
            RuntimeError("no quorum"),
            "hub: retiring swarm 'probe-stopped' failed, tried again in an hour",
        ),
        ("stream_info", BusClosed("bus is closed"), ""),
        ("consumer_info", None, "has no acknowledged floor; cleanup is withheld"),
    ],
)
def test_a_retirement_that_cannot_start_ends_no_round_and_deletes_nothing(
    server: Any, capsys: pytest.CaptureFixture[str], call: str, error: Exception | None, told: str
) -> None:
    async def failing(*_: str) -> Any:
        if error is not None:
            raise error
        return SimpleNamespace(ack_floor=None)

    setattr(server, call, failing)
    readers = hub(server, {probe.RUNNING: "running", probe.STOPPED: "stopped"})
    assert retiring(readers) == retiring(readers) == [probe.RUNNING]
    assert server.asked == []
    said = capsys.readouterr().err
    assert said.count("hub: retiring") == bool(told)
    assert told in said

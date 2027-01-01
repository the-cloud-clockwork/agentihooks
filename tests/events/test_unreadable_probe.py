"""Proof branch only: the three unreadable swarm tests twenty times beside planted processor load. Never lands."""

import asyncio
import subprocess
import sys
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import closing
from typing import Any

import pytest

from scripts.events import nats, scope
from scripts.events.bus import calls_within
from scripts.events.subjects import subject
from tests.events import test_nats_unreadable_swarm as real
from tests.events.test_nats_open_swarms import built_by, started
from tests.events.test_nats_open_swarms import old as old
from tests.events.test_scoped_nats import event
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module", autouse=True)
def busy_machine() -> Iterator[None]:
    burners = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(4)]
    try:
        yield
    finally:
        for burner in burners:
            burner.kill()
            burner.wait()


@pytest.fixture
def readings(old: nats.NatsBus, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    began, said = time.monotonic(), list[str]()

    def note(what: str) -> None:
        said.append(f"{(time.monotonic() - began) * 1000:.0f}ms {what}")

    opened, pulled, fetched = nats.NatsBus._open_view, nats.NatsConsumer._ready_fetch, scope.MergedConsumer.fetch

    def opening(self: nats.NatsBus, swarm: str, view: Any) -> None:
        note(f"open {swarm}")
        opened(self, swarm, view)
        note(f"opened {swarm} {view.exception()!r}")

    async def pulling(self: nats.NatsConsumer, batch: int, timeout_ms: int) -> Any:
        note(f"pull {self._swarm} limit {timeout_ms}")
        found = await pulled(self, batch, timeout_ms)
        note(f"pulled {self._swarm} {len(found)}")
        return found

    def fetching(self: scope.MergedConsumer, batch: int, timeout_ms: int) -> Any:
        note(f"FETCH {timeout_ms}")
        found = fetched(self, batch, timeout_ms)
        note(f"FETCHED {sorted(one.event.swarm for one in found)}")
        return found

    monkeypatch.setattr(nats.NatsBus, "_open_view", opening)
    monkeypatch.setattr(nats.NatsConsumer, "_ready_fetch", pulling)
    monkeypatch.setattr(scope.MergedConsumer, "fetch", fetching)
    return said


def played(name: str, turn: int, readings: list[str], play: Callable[[], None]) -> None:
    try:
        play()
    except AssertionError as error:
        warnings.warn(
            f"READING {name} {turn} FAILED {str(error).splitlines()[0]} | {' | '.join(readings)}", stacklevel=1
        )
        raise
    warnings.warn(f"READING {name} {turn} passed | {' | '.join(readings)}", stacklevel=1)


@pytest.mark.parametrize("turn", range(20))
def test_choice(turn: int, old: Any, signer: Any, monkeypatch: pytest.MonkeyPatch, readings: list[str]) -> None:
    check = real.test_a_choice_of_swarms_slower_than_an_opening_ends_no_round
    played("choice", turn, readings, lambda: check(old, signer, monkeypatch, False))


@pytest.mark.parametrize("turn", range(20))
def test_listing(turn: int, old: Any, signer: Any, monkeypatch: pytest.MonkeyPatch, readings: list[str]) -> None:
    check = real.test_a_listing_slower_than_an_opening_ends_no_round
    played("listing", turn, readings, lambda: check(old, signer, monkeypatch, False))


def single_read(hub: nats.NatsBus) -> None:
    with calls_within(1):
        assert real.received(hub) == {"other"}


@pytest.mark.parametrize("turn", range(20))
def test_before(turn: int, old: Any, signer: Any, monkeypatch: pytest.MonkeyPatch, readings: list[str]) -> None:
    """The first read of the silent test as it stood before the repair."""

    def broken(root: nats.NatsBus, swarm: str) -> None:
        if swarm == "rig":
            root._loop.run(asyncio.sleep(60))

    built_by(monkeypatch, broken)
    assert old.events.publish(subject("other", "execution", "started"), event("other"))
    with closing(started(signer)) as hub:
        played("before", turn, readings, lambda: single_read(hub))


@pytest.mark.parametrize("turn", range(20))
def test_silent(turn: int, old: Any, signer: Any, monkeypatch: pytest.MonkeyPatch, readings: list[str]) -> None:
    check = real.test_one_unreadable_swarm_leaves_healthy_events_within_the_round
    played("silent", turn, readings, lambda: check(old, signer, monkeypatch, True))

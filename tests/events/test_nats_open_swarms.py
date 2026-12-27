"""A starting hub opens the bus of every swarm side by side, within one limit, and names what stayed closed."""

import asyncio
import re
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from typing import Any

import pytest

from scripts.events import nats, nats_scope
from scripts.events.bus import CALLS_UNTIL, calls_within
from scripts.events.config import BusConfig
from scripts.events.subjects import subject
from tests.events.test_scoped_nats import POLICY, event, member
from tests.hive.test_nats_grant import _user_creds  # pyright: ignore[reportPrivateUsage]
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit

LIMIT_S = 20.0

Build = Callable[[nats.NatsBus, str], nats_scope.NatsScopedBus]


def started(signer: Any) -> nats.NatsBus:
    """A hub's bus as a new process opens it, holding no swarm yet."""
    creds = _user_creds(signer.account, "hub")
    return nats.open_bus(BusConfig(backend="nats", url=signer.url, scoped=True, credentials=creds, queue=POLICY))


@pytest.fixture
def old(signer: Any) -> Iterator[nats.NatsBus]:
    """The hub that ran before, with the swarms rig and other on the server."""
    with closing(started(signer)) as bus:
        bus.for_swarm("rig")
        bus.for_swarm("other")
        yield bus


def built_by(monkeypatch: pytest.MonkeyPatch, before: Callable[[nats.NatsBus, str], object]) -> list[str]:
    """The swarms whose view is built from now on, each after BEFORE ran for it."""
    build: Build = nats_scope.NatsScopedBus
    names: list[str] = []

    def building(root: nats.NatsBus, swarm: str) -> nats_scope.NatsScopedBus:
        names.append(swarm)
        before(root, swarm)
        return build(root, swarm)

    monkeypatch.setattr(nats_scope, "NatsScopedBus", building)
    return names


def read_swarms(bus: nats.NatsBus) -> set[str]:
    """The swarms whose events one reader over all swarms gets."""
    deliveries = bus.events.consumer("aggregate", "swarm.*.execution.started").fetch(10, 2000)
    for delivery in deliveries:
        delivery.ack()
    return {delivery.event.swarm for delivery in deliveries}


@pytest.mark.feature("hub-opens-swarms-before-ready")
def test_a_starting_hub_opens_two_swarms_side_by_side(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    meeting = threading.Barrier(2)
    built = built_by(monkeypatch, lambda root, swarm: meeting.wait(15))
    with closing(started(signer)) as hub:
        assert hub.open_swarms(LIMIT_S) == {}
        assert sorted(built) == ["other", "rig"]
        assert old.events.publish(subject("rig", "execution", "started"), event())
        assert read_swarms(hub) == {"rig"}
        assert len(built) == 2


@pytest.mark.feature("hub-opens-swarms-before-ready")
def test_a_swarm_that_hangs_stops_at_the_limit_and_leaves_the_others_open(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    left: list[float] = []

    def hang(root: Any, swarm: str) -> None:
        left.append(CALLS_UNTIL.get() - time.monotonic())
        if swarm == "rig":
            with calls_within(0.2):
                root._loop.run(asyncio.sleep(60))

    built = built_by(monkeypatch, hang)
    with closing(started(signer)) as hub:
        closed = hub.open_swarms(LIMIT_S)
        assert [*closed] == ["rig"] and re.fullmatch(r"TimeoutError: sleep had no end after \d\.\d s", closed["rig"])
        assert len(left) == 2 and all(0 < seconds <= LIMIT_S for seconds in left)
        hub.for_swarm("other")
        assert built.count("other") == 1


@pytest.mark.feature("hub-opens-swarms-before-ready")
def test_a_swarm_that_stayed_closed_is_opened_by_the_next_read(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = threading.Event()
    broken.set()

    def refuse(root: nats.NatsBus, swarm: str) -> None:
        if swarm == "rig" and broken.is_set():
            raise RuntimeError("no quorum")

    built_by(monkeypatch, refuse)
    with closing(started(signer)) as hub:
        assert hub.open_swarms(LIMIT_S) == {"rig": "RuntimeError: no quorum"}
        broken.clear()
        assert old.events.publish(subject("rig", "execution", "started"), event())
        assert read_swarms(hub) == {"rig"}


@pytest.mark.feature("hub-opens-swarms-before-ready")
def test_a_swarm_started_after_the_opening_is_still_read(old: nats.NatsBus, signer: Any) -> None:
    with closing(started(signer)) as hub:
        assert hub.open_swarms(LIMIT_S) == {}
        assert old.events.publish(subject("later", "execution", "started"), event("later"))
        assert read_swarms(hub) == {"later"}


@pytest.mark.feature("hub-opens-swarms-before-ready")
def test_threads_that_ask_for_one_swarm_at_once_share_one_view(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = built_by(monkeypatch, lambda root, swarm: time.sleep(0.1))
    asking = threading.Barrier(4)
    with closing(started(signer)) as hub, ThreadPoolExecutor(4) as pool:

        def ask(_: int) -> object:
            asking.wait(15)
            return hub.for_swarm("rig")

        views = list(pool.map(ask, range(4)))
    assert built == ["rig"]
    assert all(view is views[0] for view in views)


@pytest.mark.feature("hub-opens-swarms-before-ready")
def test_a_member_opens_no_swarm_of_others(old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    built = built_by(monkeypatch, lambda root, swarm: None)
    with closing(member(signer)) as client:
        assert client.open_swarms(LIMIT_S) == {}
    assert built == []

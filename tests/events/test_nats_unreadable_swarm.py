import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from typing import Any

import pytest

from scripts.events import nats, nats_scope
from scripts.events.bus import CALLS_UNTIL, calls_within
from scripts.events.subjects import subject
from tests.events.test_nats_open_swarms import built_by, read_swarms, started
from tests.events.test_nats_open_swarms import old as old
from tests.events.test_scoped_nats import event
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit


def received(bus: nats.NatsBus) -> set[str]:
    deliveries = bus.events.consumer("isolation", "swarm.*.execution.started").fetch(10, 50)
    for delivery in deliveries:
        delivery.ack()
    return {delivery.event.swarm for delivery in deliveries}


@pytest.mark.parametrize("silent", [False, True])
@pytest.mark.feature("hub-skips-unreadable-swarm")
@pytest.mark.wall_clock
def test_one_unreadable_swarm_leaves_healthy_events_within_the_round(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch, silent: bool
) -> None:
    attempts: list[str] = []

    def broken(root: nats.NatsBus, swarm: str) -> None:
        attempts.append(swarm)
        if swarm == "rig":
            if silent:
                root._loop.run(asyncio.sleep(60))
            raise RuntimeError("no quorum")

    built_by(monkeypatch, broken)
    assert old.events.publish(subject("other", "execution", "started"), event("other"))
    with closing(started(signer)) as hub:
        began = time.monotonic()
        with calls_within(1):
            assert received(hub) == {"other"}
        assert time.monotonic() - began < 1
        began = time.monotonic()
        with calls_within(0.2):
            assert received(hub) == set()
        assert time.monotonic() - began < 0.2
        assert attempts.count("rig") == 1


@pytest.mark.feature("hub-skips-unreadable-swarm")
@pytest.mark.wall_clock
def test_a_constructor_that_never_returns_cannot_hold_the_healthy_swarm(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    released = threading.Event()
    monkeypatch.setattr(nats, "OPEN_WORKERS", 1)

    async def inventory(js: Any) -> list[str]:
        return ["rig", "other"]

    monkeypatch.setattr(nats_scope, "discover_swarms", inventory)

    def blocked(root: nats.NatsBus, swarm: str) -> None:
        if swarm == "rig":
            released.wait(30)

    built_by(monkeypatch, blocked)
    assert old.events.publish(subject("other", "execution", "started"), event("other"))
    try:
        with closing(started(signer)) as hub, calls_within(1):
            began = time.monotonic()
            assert received(hub) == {"other"}
            assert time.monotonic() - began < 1
    finally:
        released.set()


@pytest.mark.parametrize("silent", [False, True])
@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_a_listing_slower_than_an_opening_ends_no_round(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch, silent: bool
) -> None:
    left: list[float] = []

    def hang(root: nats.NatsBus, swarm: str) -> None:
        if swarm == "rig" and silent:
            left.append(CALLS_UNTIL.get() - time.monotonic())
            root._loop.run(asyncio.sleep(60))

    async def slow(js: Any) -> list[str]:
        await asyncio.sleep(1)
        return ["rig", "other"]

    built_by(monkeypatch, hang)
    healthy = {"other"} if silent else {"rig", "other"}
    with closing(started(signer)) as hub:
        for swarm in healthy:
            hub.for_swarm(swarm)
            assert old.events.publish(subject(swarm, "execution", "started"), event(swarm))
        monkeypatch.setattr(nats_scope, "discover_swarms", slow)
        assert read_swarms(hub) == healthy
    assert len(left) == int(silent)
    assert all(limit <= nats.SWARM_OPEN_S for limit in left)


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_the_listing_of_one_loop_holds_no_other_loop(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    both, listing = asyncio.Event(), list[None]()

    async def met(js: Any) -> list[str]:
        listing.append(None)
        if len(listing) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), 10)
        return ["rig", "other"]

    with closing(started(signer)) as hub:
        assert hub.open_swarms(20) == {}
        monkeypatch.setattr(nats_scope, "discover_swarms", met)
        with ThreadPoolExecutor(2) as loops:
            found = [loop.result() for loop in [loops.submit(hub._logs, "events") for _ in range(2)]]
    assert [len(logs) for logs in found] == [3, 3]


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_a_failed_swarm_is_retried_and_served_after_its_own_pause(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = threading.Event()
    broken.set()

    def refuse(root: nats.NatsBus, swarm: str) -> None:
        if swarm == "rig" and broken.is_set():
            raise RuntimeError("no quorum")

    built_by(monkeypatch, refuse)
    with closing(started(signer)) as hub:
        assert received(hub) == set()
        broken.clear()
        monkeypatch.setattr(nats, "SWARM_RETRY_S", 0)
        assert old.events.publish(subject("rig", "execution", "started"), event())
        assert received(hub) == {"rig"}


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_each_swarm_failure_cause_is_logged_once_until_recovery(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    causes = ["no quorum"]

    def refuse(root: nats.NatsBus, swarm: str) -> None:
        if swarm == "rig":
            raise RuntimeError(causes[0])

    built_by(monkeypatch, refuse)
    monkeypatch.setattr(nats, "SWARM_RETRY_S", 0, raising=False)
    with closing(started(signer)) as hub:
        received(hub)
        received(hub)
        causes[0] = "permission refused"
        received(hub)
    said = capsys.readouterr().err
    assert said.count("swarm 'rig' skipped: RuntimeError: no quorum") == 1
    assert said.count("swarm 'rig' skipped: RuntimeError: permission refused") == 1


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_every_swarm_failing_still_raises_an_outage(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(root: nats.NatsBus, swarm: str) -> None:
        raise RuntimeError("store unavailable")

    built_by(monkeypatch, refuse)
    with closing(started(signer)) as hub:
        with pytest.raises(RuntimeError, match="store unavailable"):
            received(hub)

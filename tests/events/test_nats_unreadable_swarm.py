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
from tests.events.test_nats_hub_readers import retired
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


def read_until(bus: nats.NatsBus, expected: set[str]) -> set[str]:
    """What one reader over all swarms gets until EXPECTED arrived: a round ends at the first swarm that delivered, and
    the answer of a slower one comes with a later round of the same reader."""
    until = time.monotonic() + 10
    found = read_swarms(bus)
    while not expected <= found and time.monotonic() < until:
        found |= read_swarms(bus)
    return found


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_a_healthy_swarm_that_answers_late_comes_with_the_next_round(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    pulled, read = nats.NatsConsumer._ready_fetch, threading.Event()

    async def held(self: nats.NatsConsumer, batch: int, timeout_ms: int) -> list[nats.NatsDelivery]:
        if self._swarm == "rig":
            await asyncio.to_thread(read.wait, 10)
        return await pulled(self, batch, timeout_ms)

    monkeypatch.setattr(nats.NatsConsumer, "_ready_fetch", held)
    with closing(started(signer)) as hub:
        for swarm in ("rig", "other"):
            hub.for_swarm(swarm)
            assert old.events.publish(subject(swarm, "execution", "started"), event(swarm))
        try:
            first = read_swarms(hub)
        finally:
            read.set()
        assert (first, read_swarms(hub)) == ({"other"}, {"rig"})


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

    def round_within(hub: nats.NatsBus, seconds: float) -> set[str]:
        began = time.monotonic()
        with calls_within(seconds):
            found = received(hub)
        assert time.monotonic() - began < seconds
        return found

    with closing(started(signer)) as hub:
        found = round_within(hub, 1)
        for _ in range(10):
            if found:
                break
            found = round_within(hub, 0.2)
        assert found == {"other"}
        assert round_within(hub, 0.2) == set()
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
    monkeypatch.setattr(nats, "SWARM_RETRY_S", 60)
    healthy = {"other"} if silent else {"rig", "other"}
    with closing(started(signer)) as hub:
        for swarm in healthy:
            hub.for_swarm(swarm)
            assert old.events.publish(subject(swarm, "execution", "started"), event(swarm))
        monkeypatch.setattr(nats_scope, "discover_swarms", slow)
        assert read_until(hub, healthy) == healthy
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


@pytest.mark.parametrize("silent", [False, True])
@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_a_choice_of_swarms_slower_than_an_opening_ends_no_round(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch, silent: bool
) -> None:
    left: list[float] = []
    states = {"rig": "running", "other": "running", "ended": "stopped"}

    def hang(root: nats.NatsBus, swarm: str) -> None:
        if swarm == "rig" and silent:
            left.append(CALLS_UNTIL.get() - time.monotonic())
            root._loop.run(asyncio.sleep(60))

    old.for_swarm("ended")
    built = built_by(monkeypatch, hang)
    monkeypatch.setattr(nats, "SWARM_RETRY_S", 60)
    healthy = {"other"} if silent else {"rig", "other"}
    with closing(started(signer)) as hub:

        def slow(swarms: list[str]) -> dict[str, str | None]:
            hub._loop.run(asyncio.sleep(1))
            return {swarm: states.get(swarm) for swarm in swarms}

        hub.select_swarms(slow, ("hub-isolation",))
        for swarm in healthy:
            hub.for_swarm(swarm)
        for swarm in {*healthy, "ended"}:
            assert old.events.publish(subject(swarm, "execution", "started"), event(swarm))
        assert read_until(hub, healthy) == healthy
        retired()
    assert "ended" not in built
    assert len(left) == int(silent)
    assert all(limit <= nats.SWARM_OPEN_S for limit in left)


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_a_choice_of_swarms_that_never_answers_ends_by_its_own_limit(
    old: nats.NatsBus, signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    left: list[float] = []
    monkeypatch.setattr(nats, "SWARM_SELECT_S", 0.2)
    with closing(started(signer)) as hub:

        def silent(swarms: list[str]) -> dict[str, str | None]:
            left.append(CALLS_UNTIL.get() - time.monotonic())
            hub._loop.run(asyncio.sleep(60))
            return dict.fromkeys(swarms, "running")

        hub.select_swarms(silent, ("hub-isolation",))
        with pytest.raises(TimeoutError, match=r"had no end after [0-4]\.\d s"):
            hub._logs("events")
    assert len(left) == 1
    assert left[0] <= 0.2


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_the_choice_of_swarms_of_one_loop_holds_no_other_loop(old: nats.NatsBus, signer: Any) -> None:
    both = threading.Barrier(2)

    def met(swarms: list[str]) -> dict[str, str | None]:
        both.wait(10)
        return dict.fromkeys(swarms, "running")

    with closing(started(signer)) as hub:
        assert hub.open_swarms(20) == {}
        hub.select_swarms(met, ("hub-isolation",))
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

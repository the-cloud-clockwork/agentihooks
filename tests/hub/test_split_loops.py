"""Loops a stall left on two hubs come back to one of them, so the other is free of loops and answers the claims."""

import json
from collections.abc import Callable, Iterator
from typing import Any, cast

import pytest

from scripts.events.bus import Bus, StateConflict
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.memory import open_bus
from scripts.hub import lease, registry, runner
from scripts.hub.free_hub import FreeHub

pytestmark = pytest.mark.unit

TTL_MS = 15_000
STEP_MS = 5_000
LOOPS = ("one", "two", "three", "four", "five", "six", "seven")
MOVED = ("one", "two", "three")
SETTLE = runner._settle_claims  # pyright: ignore[reportPrivateUsage]


class Clock:
    def __init__(self) -> None:
        self.now = 100_000

    def __call__(self) -> int:
        return self.now


class Pod:
    """One hub pod. Without its loops at turn it takes no lease; stalled it renews and settles nothing either."""

    def __init__(
        self, bus: Bus, name: str, clock: Clock, loops: tuple[str, ...], handler: Callable[[Envelope], None]
    ) -> None:
        self.name = name
        self.turning, self.stalled = True, False
        self.free = FreeHub(bus, name, TTL_MS, clock)
        reactors = [registry.Reactor(loop, f"swarm.*.{loop}.>", handler, singleton=True) for loop in loops]
        self.hub = runner.HubRunner(bus, registry.Registry(reactors), name, clock=clock, lease_ttl_ms=TTL_MS)

    def turn(self) -> None:
        if self.turning and not self.stalled:
            self.hub.run_once(timeout_ms=0)

    def settle(self) -> None:
        if not self.stalled:
            SETTLE(self.hub, self.free)

    def renew(self) -> None:
        if not self.stalled:
            self.hub.renew()


class Rig:
    """Two hubs on one store and one clock moved by hand, every loop at the first of them."""

    def __init__(self, capsys: pytest.CaptureFixture[str], loops: tuple[str, ...] = LOOPS) -> None:
        self.clock, self.capsys, self.loops = Clock(), capsys, loops
        self.bus = cast(Bus, open_bus(BusConfig()))
        self.store = self.bus.state(lease.BUCKET)
        self.work: Callable[[Envelope], None] = lambda _: None
        self.first, self.second = (
            Pod(self.bus, name, self.clock, loops, lambda event: self.work(event)) for name in ("a", "b")
        )
        self.lines: list[tuple[int, str]] = []
        self.pods: tuple[Pod, ...] = (self.first, self.second)
        self.first.turn()
        for pod in (self.second, self.first):
            pod.settle()

    def write(self, name: str, holder: str, expires_ms: int) -> None:
        entry = self.store.get(f"reactor.{name}")
        assert entry is not None
        self.store.update(entry.key, lease.LeaseState(holder, expires_ms).encode(), entry.revision)

    def moved(self, names: tuple[str, ...], giver: Pod, taker: Pod) -> None:
        """The leases NAMES of one hub ran out while it stood still, and the other hub took them."""
        for name in names:
            self.write(name, giver.name, self.clock.now - 1)
        taker.turn()
        giver.turn()
        assert {self.holder(name) for name in names} == {taker.name}

    def holder(self, name: str) -> str:
        """Who holds the lease and has life left in it."""
        found = lease.read(self.store, f"reactor.{name}")
        return found.holder if found is not None and found.expires_ms > self.clock.now else ""

    def held(self, pod: Pod) -> set[str]:
        return {name for name in self.loops if self.holder(name) == pod.name}

    def step(self) -> None:
        self.clock.now += STEP_MS
        for act in (Pod.renew, Pod.turn, Pod.settle):
            for pod in self.pods:
                act(pod)
        self.read()

    def read(self) -> None:
        written = self.capsys.readouterr()
        self.lines += [(self.clock.now, line) for line in (written.out + written.err).splitlines()]

    def steps(self, seconds: int) -> None:
        for _ in range(seconds * 1000 // STEP_MS):
            self.step()

    def until(self, reached: Callable[[], object]) -> None:
        """Go on step by step until REACHED holds, for two minutes at most."""
        for _ in range(24):
            if reached():
                return
            self.step()
        raise AssertionError("not reached within two minutes")

    def given(self, name: str = "") -> list[tuple[int, str]]:
        """When each loop was given away, and the line that says so."""
        self.read()
        return [(at, line) for at, line in self.lines if "lease given by" in line and line.startswith(name)]

    def said(self, words: str) -> list[str]:
        self.read()
        return [line for _, line in self.lines if words in line]


@pytest.fixture
def rig(capsys: pytest.CaptureFixture[str]) -> Iterator[Rig]:
    built = Rig(capsys)
    yield built
    built.bus.close()


@pytest.mark.feature("hub-split-loops-one-home")
def test_loops_a_stall_moved_come_back_within_a_minute_and_leave_one_hub_free(rig: Rig) -> None:
    rig.moved(MOVED, rig.first, rig.second)

    rig.steps(25)
    assert rig.held(rig.second) == set(MOVED)
    rig.steps(30)

    assert rig.held(rig.first) == set(LOOPS)
    assert not rig.second.hub.at_work
    free = lease.read(rig.store, "claims")
    assert free is not None and (free.holder, free.expires_ms > rig.clock.now) == ("b", True)
    assert rig.first.free.known
    assert rig.said("the loops are split") == ["hub: the loops are split, 3 at b and 4 at a"]
    assert sorted(line for _, line in rig.given()) == [f"{name}: lease given by b to a" for name in sorted(MOVED)]
    assert rig.said("no hub was free") == []


@pytest.mark.feature("hub-split-loops-one-home")
def test_a_loop_at_work_keeps_its_lease_until_its_handler_ends(rig: Rig) -> None:
    seen: list[str] = []

    def work(_event: Envelope) -> None:
        for _ in range(12):
            rig.clock.now += STEP_MS
            rig.first.turn()
            for pod in rig.pods:
                pod.renew()
                pod.settle()
            seen.append(rig.holder("one"))

    rig.work = work
    rig.moved(MOVED, rig.first, rig.second)
    rig.bus.events.publish("swarm.s.one.t1", Envelope("e1", "one.due", "s", "one", "t1", 1, 0, "test", {}))
    rig.step()

    assert seen == ["b"] * 12
    rig.steps(10)
    assert rig.held(rig.first) == set(LOOPS)


@pytest.mark.feature("hub-split-loops-one-home")
def test_a_loop_the_other_hub_does_not_take_comes_back_and_is_tried_ever_more_rarely(rig: Rig) -> None:
    rig.moved(("one",), rig.first, rig.second)
    rig.first.turning = False
    bare = longest = 0

    for _ in range(300):
        rig.step()
        bare = 0 if rig.holder("one") else bare + STEP_MS
        longest = max(longest, bare)

    times = [at for at, _ in rig.given("one")]
    first, second, third, *later = [after - before for before, after in zip(times, times[1:])]
    assert 60_000 <= first <= 70_000
    assert 60_000 <= second <= 70_000
    assert all(600_000 <= pause <= 610_000 for pause in (third, *later))
    assert 0 < longest <= 35_000


@pytest.mark.feature("hub-split-loops-one-home")
def test_a_loop_nobody_took_is_back_at_once_when_the_other_hub_is_gone(rig: Rig) -> None:
    rig.moved(MOVED, rig.first, rig.second)
    rig.first.turning = False
    rig.until(rig.given)
    rig.first.stalled = True

    rig.steps(20)

    assert rig.held(rig.second) >= set(MOVED)


@pytest.mark.feature("hub-split-loops-one-home")
def test_a_roll_in_which_loops_move_one_after_another_gives_none_away(rig: Rig) -> None:
    rig.first.turning = False
    for name in LOOPS:
        rig.write(name, "a", 0)
        rig.second.turn()
        rig.steps(20)

    assert rig.held(rig.second) == set(LOOPS)
    rig.steps(60)
    assert (rig.given(), rig.said("the loops are split")) == ([], [])


@pytest.mark.feature("hub-split-loops-one-home")
@pytest.mark.parametrize("home", ["a", "b"])
def test_at_a_tie_only_the_hub_with_the_greater_name_gives(capsys: pytest.CaptureFixture[str], home: str) -> None:
    rig = Rig(capsys, LOOPS[:6])
    if home == "b":
        rig.moved(rig.loops, rig.first, rig.second)
        rig.moved(MOVED, rig.second, rig.first)
    else:
        rig.moved(MOVED, rig.first, rig.second)
    assert len(rig.held(rig.first)) == len(rig.held(rig.second)) == 3

    rig.steps(60)

    assert rig.held(rig.first) == set(rig.loops)
    assert [line.split(": ")[1] for _, line in rig.given()] == ["lease given by b to a"] * 3


@pytest.mark.feature("hub-split-loops-one-home")
def test_a_hub_with_every_loop_most_loops_or_none_asks_the_store_nothing_more(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    for name in ("get", "get_many", "create", "update"):
        call = getattr(rig.store, name)

        def counted(*sent: Any, _name: str = name, _call: Callable[..., Any] = call) -> Any:
            asked.append(_name)
            return _call(*sent)

        monkeypatch.setattr(rig.store, name, counted)

    def requests(act: Callable[[], None]) -> list[str]:
        asked.clear()
        act()
        return list(asked)

    def same(pod: Pod) -> bool:
        return requests(pod.settle) == requests(lambda: pod.free.settle(pod.hub.at_work))

    assert same(rig.first) and same(rig.second)
    rig.moved(MOVED, rig.first, rig.second)
    assert same(rig.first)
    assert requests(rig.second.settle).count("get_many") == 1


@pytest.mark.feature("hub-split-loops-one-home")
@pytest.mark.parametrize("sign", ["late", "leaving"])
def test_nothing_goes_to_a_hub_that_stalls_or_leaves_at_that_moment(rig: Rig, sign: str) -> None:
    rig.moved(MOVED, rig.first, rig.second)
    rig.second.turning = False
    rig.steps(35)
    assert rig.said("the loops are split")

    rig.second.turning = True
    if sign == "late":
        rig.clock.now += 8_000
        rig.second.renew()
    else:
        rig.write("seven", "a", 0)
        rig.first.turning = False
    rig.second.hub.run_once(timeout_ms=0)

    assert rig.given() == []


@pytest.mark.feature("hub-split-loops-one-home")
def test_a_hub_that_holds_most_loops_by_now_gives_none_on_an_older_look(rig: Rig) -> None:
    rig.moved(MOVED, rig.first, rig.second)
    rig.second.turning = False
    rig.steps(35)
    assert rig.said("the loops are split")
    for name in ("four", "five"):
        rig.write(name, "b", rig.clock.now + TTL_MS)

    rig.second.turning = True
    rig.second.turn()

    assert rig.given() == []


@pytest.mark.feature("hub-split-loops-one-home")
def test_a_gift_the_store_refused_is_none_and_the_loop_stays_held(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    update = rig.store.update
    refused: list[str] = []

    def refusing(key: str, value: bytes, revision: int) -> int:
        if key.startswith("reactor.") and json.loads(value) == {"holder": "b", "expires_ms": 0}:
            refused.append(key)
            raise StateConflict("the store has another revision")
        return update(key, value, revision)

    rig.moved(MOVED, rig.first, rig.second)
    monkeypatch.setattr(rig.store, "update", refusing)
    for _ in range(12):
        rig.step()
        assert rig.held(rig.second) == set(MOVED)

    assert refused and rig.given() == []


@pytest.mark.feature("hub-split-loops-one-home")
def test_a_failed_look_at_the_other_leases_leaves_a_line_and_every_loop_at_work(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def silent(_: list[str]) -> list[Any]:
        raise TimeoutError("the bus did not answer")

    rig.moved(MOVED, rig.first, rig.second)
    rig.second.turning = False
    rig.steps(35)
    rig.second.turning = True
    monkeypatch.setattr(rig.store, "get_many", silent)
    rig.steps(20)

    assert rig.held(rig.second) == set(MOVED)
    assert rig.said("hub: the leases of the other hub are not read")
    assert rig.said("hub: the lease of reactor one is not given")
    assert rig.said("transport failed") == []


@pytest.mark.feature("hub-split-loops-one-home")
def test_a_loop_handed_over_stays_a_minute_before_it_is_handed_on(rig: Rig) -> None:
    rig.moved(MOVED, rig.first, rig.second)
    rig.until(lambda: rig.held(rig.first) == set(LOOPS))
    rig.moved(LOOPS[3:], rig.first, rig.second)

    rig.steps(120)

    assert rig.held(rig.second) == set(LOOPS)
    for name in MOVED:
        there, back = (at for at, _ in rig.given(name))
        assert 60_000 <= back - there <= 80_000


@pytest.mark.feature("hub-split-loops-one-home")
def test_the_hive_loss_loop_goes_once_after_its_watch_and_not_again_within_ten_minutes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rig = Rig(capsys, ("hive-loss", *LOOPS))
    both = ("hive-loss", "one")
    began = rig.clock.now
    rig.moved(both, rig.first, rig.second)
    rig.steps(70)
    assert rig.held(rig.second) == {"hive-loss"}
    rig.steps(20)
    assert rig.held(rig.first) == set(rig.loops)
    [(gone, _)] = rig.given("hive-loss")
    assert 75_000 <= gone - began <= 85_000

    crowded = len(rig.said("no hub was free"))
    rig.moved(both, rig.first, rig.second)
    rig.steps(300)
    assert rig.held(rig.second) == {"hive-loss"}
    assert rig.said("no hub was free")[crowded:] == [
        "hub: no hub was free of loops for a minute, b still holds hive-loss"
    ]
    rig.steps(300)
    assert rig.held(rig.first) == set(rig.loops)
    assert rig.given("hive-loss")[1][0] - gone >= 600_000


@pytest.mark.feature("hub-split-loops-one-home")
def test_three_hubs_that_share_the_loops_give_none(rig: Rig) -> None:
    third = Pod(rig.bus, "c", rig.clock, LOOPS, lambda _: None)
    rig.moved(("one", "two"), rig.first, rig.second)
    rig.moved(("three", "four"), rig.first, third)
    rig.pods = (*rig.pods, third)

    rig.steps(90)

    assert [len(rig.held(pod)) for pod in rig.pods] == [3, 2, 2]
    assert rig.given() == []

"""A lane reserve: the steps a reserved step needs run against their lane less its reserve, so it still starts."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from threading import Barrier, Event, Thread
from typing import Any

import pytest

from scripts.tick import engine, pool, registry
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain, Lane, Result

pytestmark = pytest.mark.unit

CRITICAL = Lane("critical")


class View:
    def read(self, domain: Domain, key: str) -> object | None:
        return None


@dataclass
class Step:
    name: str
    group: str
    action: Callable[[Context], Result] = field(default=lambda ctx: Result())
    needs: frozenset[str] = frozenset()
    lane: Lane = CRITICAL
    budget_s: float = 5.0
    interval_s: float = 0.0
    reads: frozenset[Domain] = frozenset()
    writes: frozenset[Domain] = frozenset()
    effects: frozenset[str] = frozenset()
    feature: str = ""

    def run(self, ctx: Context) -> Result:
        return self.action(ctx)


def _ctx() -> Context:
    return Context(View(), Deadline.after(10.0))


def _stuck(release: Event, wait_s: float = 3.0) -> Callable[[Context], Result]:
    def run(ctx: Context) -> Result:
        release.wait(wait_s)
        return Result()

    return run


def _left(seen: list[float]) -> Callable[[Context], Result]:
    def run(ctx: Context) -> Result:
        seen.append(ctx.deadline.remaining)
        return Result()

    return run


@pytest.fixture(autouse=True)
def _own_run_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "_RUNNING", {})


@pytest.fixture(scope="module")
def _left_running() -> Iterator[Thread]:
    release = Event()
    engine.run_step(Step("left running", "agents", _stuck(release, 60.0), budget_s=0.1), _ctx())
    left = engine._RUNNING[(None, "left running")]
    yield left
    release.set()
    left.join(30.0)


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_spawn_still_runs_with_its_reserve_when_the_steps_it_needs_are_slow() -> None:
    release, seen, now = Event(), [], [0.0]
    started = Barrier(2)

    def clock() -> float:
        return now[0]

    def slow(ctx: Context) -> Result:
        started.wait()
        now[0] = ctx.deadline.expires_at
        release.wait()
        return Result()

    steps = (
        Step("reap", "agents", slow),
        Step("quota notice", "agents", slow),
        Step("spawn", "place", _left(seen), frozenset({"reap", "quota notice"})),
    )
    try:
        with pool.running(workers=4, critical_s=1.0, reserves={"spawn": 0.6}) as found:
            now[0] = found.critical.expires_at - 1.0
            found.critical.clock = clock
            cutoff = found.critical.expires_at - found.reserves["spawn"]
            reserve = found.critical.expires_at - cutoff
            ctx = Context(View(), Deadline.after(10.0, clock=clock))
            records = {record.name: record for record in engine.run_graph(steps, ctx)}
    finally:
        release.set()
    assert records["spawn"].outcome == engine.OK
    assert records["reap"].cut and not records["reap"].abandoned
    assert records["quota notice"].cut
    assert seen == [reserve]


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_without_a_reserve_slow_needs_spend_the_lane_and_spawn_is_skipped() -> None:
    release = Event()
    steps = (Step("reap", "agents", _stuck(release)), Step("spawn", "place", needs=frozenset({"reap"})))
    try:
        with pool.running(workers=2, critical_s=0.3, reserves={}):
            records = {record.name: record for record in engine.run_graph(steps, _ctx())}
    finally:
        release.set()
    assert records["spawn"].skipped


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_a_step_spawn_does_not_need_keeps_the_whole_lane() -> None:
    release, observed, seen, now = Event(), Event(), [], [0.0]

    def clock() -> float:
        return now[0]

    def slow(ctx: Context) -> Result:
        observed.wait()
        now[0] = ctx.deadline.expires_at
        release.wait()
        return Result()

    def beside(ctx: Context) -> Result:
        seen.append(ctx.deadline.remaining)
        observed.set()
        return Result()

    steps = (
        Step("reap", "agents", slow),
        Step("spawn", "place", needs=frozenset({"reap"})),
        Step("beside", "agents", beside),
        Step("after", "close", _left(seen), frozenset({"spawn"})),
    )
    try:
        with pool.running(workers=4, critical_s=1.0, reserves={"spawn": 0.6}) as found:
            now[0] = found.critical.expires_at - 1.0
            found.critical.clock = clock
            whole = found.critical.remaining
            cutoff = found.critical.expires_at - found.reserves["spawn"]
            reserve = found.critical.expires_at - cutoff
            ctx = Context(View(), Deadline.after(10.0, clock=clock))
            records = {record.name: record for record in engine.run_graph(steps, ctx)}
    finally:
        release.set()
    assert records["beside"].outcome == engine.OK and records["after"].outcome == engine.OK
    assert seen == [whole, reserve]


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_a_need_through_another_step_is_held_back_by_the_reserve_too() -> None:
    release, seen, now = Event(), [], [0.0]

    def clock() -> float:
        return now[0]

    def collect(ctx: Context) -> Result:
        now[0] = ctx.deadline.expires_at
        release.wait()
        return Result()

    steps = (
        Step("collect", "agents", collect),
        Step("reap", "agents", _left(seen), frozenset({"collect"})),
        Step("spawn", "place", needs=frozenset({"reap"})),
    )
    try:
        with pool.running(workers=4, critical_s=1.0, reserves={"spawn": 0.6}) as found:
            now[0] = found.critical.expires_at - 1.0
            found.critical.clock = clock
            ctx = Context(View(), Deadline.after(10.0, clock=clock))
            records = {record.name: record for record in engine.run_graph(steps, ctx)}
    finally:
        release.set()
    assert records["collect"].cut
    assert records["reap"].skipped and not seen
    assert records["spawn"].outcome == engine.OK


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_a_step_spawn_does_not_need_is_dropped_after_a_need_the_reserve_cut() -> None:
    release, seen = Event(), []
    steps = (
        Step("collect", "agents", _stuck(release)),
        Step("spawn", "place", needs=frozenset({"collect"})),
        Step("rank", "place", _left(seen), frozenset({"collect"})),
        Step("after rank", "close", _left(seen), frozenset({"rank"})),
    )
    try:
        with pool.running(workers=4, critical_s=1.0, reserves={"spawn": 0.6}):
            records = {record.name: record for record in engine.run_graph(steps, _ctx())}
    finally:
        release.set()
    assert records["spawn"].outcome == engine.OK
    assert records["rank"].skipped and records["after rank"].skipped and not seen


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_the_reserve_reaches_a_slow_step_of_an_earlier_site_through_its_site_edge() -> None:
    release, seen, now = Event(), [], [0.0]

    def clock() -> float:
        return now[0]

    def collect(ctx: Context) -> Result:
        now[0] = cutoff
        release.wait()
        return Result()

    rows = frozenset({Domain("pass:rows")})
    steps = (Step("collect", "observe", collect, writes=rows), Step("spawn", "place", _left(seen), reads=rows))
    edged = registry.site_edges(steps, ("observe", "place"))
    try:
        with pool.running(workers=2, critical_s=1.0, reserves={"spawn": 0.6}) as found:
            now[0] = found.critical.expires_at - 1.0
            found.critical.clock = clock
            cutoff = found.critical.expires_at - found.reserves["spawn"]
            reserve = found.critical.expires_at - cutoff
            ctx = Context(View(), Deadline.after(10.0, clock=clock))
            records = {record.name: record for record in engine.run_graph(edged, ctx)}
    finally:
        release.set()
    assert records["collect"].cut
    assert records["spawn"].outcome == engine.OK
    assert seen == [reserve]


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_spawn_starts_when_its_needs_are_cut_while_a_step_it_does_not_need_still_runs() -> None:
    release, seen, now = Event(), [], [0.0]
    started = Barrier(2)

    def clock() -> float:
        return now[0]

    def collect(ctx: Context) -> Result:
        started.wait()
        now[0] = ctx.deadline.expires_at
        release.wait()
        return Result()

    def intent(ctx: Context) -> Result:
        started.wait()
        release.wait()
        return Result()

    def spawn(ctx: Context) -> Result:
        seen.append(ctx.deadline.remaining)
        release.set()
        return Result()

    steps = (
        Step("collect", "agents", collect),
        Step("intent check", "agents", intent),
        Step("reap", "agents", needs=frozenset({"collect"})),
        Step("spawn", "place", spawn, frozenset({"reap"})),
    )
    try:
        with pool.running(workers=4, critical_s=1.0, reserves={"spawn": 0.6}) as found:
            now[0] = found.critical.expires_at - 1.0
            found.critical.clock = clock
            cutoff = found.critical.expires_at - found.reserves["spawn"]
            reserve = found.critical.expires_at - cutoff
            ctx = Context(View(), Deadline.after(10.0, clock=clock))
            records = {record.name: record for record in engine.run_graph(steps, ctx)}
    finally:
        release.set()
    assert records["reap"].skipped
    assert records["spawn"].outcome == engine.OK
    assert seen == [reserve]


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_a_pass_reserves_the_last_three_seconds_of_the_critical_lane_for_dispatch_seat() -> None:
    with pool.running() as found:
        assert dict(found.reserves) == {"dispatch seat": pytest.approx(3.0)}


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_a_shorter_critical_lane_reserves_the_same_share_for_dispatch_seat() -> None:
    with pool.running(critical_s=3.0) as found:
        assert dict(found.reserves) == {"dispatch seat": pytest.approx(0.15)}
    assert dict(pool.reserved(0.6)) == {"dispatch seat": pytest.approx(0.03)}


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_every_reserved_step_is_registered_and_dispatch_seat_waits_on_the_quota_notice() -> None:
    named = {step.name: step for step in registry.steps()}
    assert named.keys() >= pool.RESERVES.keys()
    assert "quota notice" in named["dispatch seat"].needs


@pytest.mark.feature("swarm-tick-spawn-reserve")
@pytest.mark.timeout(30)
def test_dispatch_seat_runs_in_its_reserve_after_a_quota_notice_that_uses_up_its_lane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheduler takes its real wait from the fake clock, so the clock moves only once that wait began and a step
    beside the quota notice ends it."""
    release, waits, moved, seen, now = Event(), Event(), Event(), [], [0.0]
    scheduler_wait = engine.wait

    def clock() -> float:
        return now[0]

    def wait(*args: Any, **options: Any) -> Any:
        waits.set()
        return scheduler_wait(*args, **options)

    def slow(ctx: Context) -> Result:
        waits.wait()
        now[0] = ctx.deadline.expires_at
        moved.set()
        release.wait()
        return Result()

    def wakes_the_scheduler(ctx: Context) -> Result:
        moved.wait()
        return Result()

    monkeypatch.setattr(engine, "wait", wait)

    steps = (
        Step("quota notice", "placement notices", slow, budget_s=70.0),
        Step("beside", "placement notices", wakes_the_scheduler),
        Step("dispatch seat", "dispatch seat", _left(seen), frozenset({"quota notice"})),
    )
    try:
        with pool.running(workers=2) as found:
            now[0] = found.critical.expires_at - 60.0
            found.critical.clock = clock
            ctx = Context(View(), Deadline.after(100.0, clock=clock))
            records = {record.name: record for record in engine.run_graph(steps, ctx)}
    finally:
        release.set()
    assert records["quota notice"].cut
    assert records["dispatch seat"].outcome == engine.OK
    assert seen == [pytest.approx(3.0)]


def critical_pass(lane: Deadline) -> pool.Pass:
    with pool.running() as found:
        return replace(found, critical=lane)


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_a_lane_less_its_reserve_keeps_the_lane_clock() -> None:
    lane = engine._lane_of(Step("a", "g"), critical_pass(Deadline(100.0, lambda: 90.0)), {"a": 4.0})
    assert lane.expires_at == 96.0
    assert lane.remaining == 6.0


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_a_step_whose_whole_lane_ran_out_drops_its_dependents_with_its_needs_intact() -> None:
    assert engine._drops(Step("a", "g"), set(), critical_pass(Deadline(100.0, lambda: 100.0)))
    assert not engine._drops(Step("a", "g"), set(), critical_pass(Deadline(100.0, lambda: 90.0)))


@pytest.mark.feature("swarm-tick-spawn-reserve")
def test_a_need_shared_by_two_reserved_steps_holds_back_the_larger_reserve() -> None:
    need = Step("a", "g")
    small = Step("small", "g", needs=frozenset({"a"}))
    large = Step("large", "g", needs=frozenset({"a"}))
    held = engine._held_back((need, small, large), {"small": 2.0, "large": 5.0})
    assert held == {"a": 5.0}


def test_a_step_left_running_before_a_test_never_holds_the_same_step_in_it(_left_running: Thread) -> None:
    """The module fixture is built before the autouse registry fixture, so its thread runs in the shared registry."""
    release = Event()
    try:
        record = engine.run_step(Step("left running", "agents", _stuck(release), budget_s=0.1), _ctx())
    finally:
        release.set()
    assert _left_running.is_alive()
    assert not record.held

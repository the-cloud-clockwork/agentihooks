"""The master seat steps run in every pass, even when an earlier step overran its lane or the intent check overran."""

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Event
from time import sleep

import pytest

from scripts.tick import engine, pool, registry
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain, Lane, Result
from scripts.tick.steps import CallStep, masters, place

JUDGED = frozenset({Domain("pass:judged")})

pytestmark = pytest.mark.unit

MARK: ContextVar[str] = ContextVar("kept step mark", default="clean")


class View:
    def read(self, domain: Domain, key: str) -> object | None:
        return None


@dataclass
class Step:
    name: str
    group: str
    action: Callable[[Context], Result] = field(default=lambda ctx: Result())
    needs: frozenset[str] = frozenset()
    lane: Lane = Lane("tick")
    budget_s: float = 5.0
    interval_s: float = 0.0
    reads: frozenset[Domain] = frozenset()
    writes: frozenset[Domain] = frozenset()
    effects: frozenset[str] = frozenset()
    feature: str = ""
    kept: bool = False

    def run(self, ctx: Context) -> Result:
        return self.action(ctx)


def _blocking(release: Event) -> Callable[[Context], Result]:
    def action(ctx: Context) -> Result:
        release.wait(3.0)
        return Result()

    return action


def _sleeping(seconds: float) -> Callable[[Context], Result]:
    def action(ctx: Context) -> Result:
        sleep(seconds)
        return Result()

    return action


@pytest.mark.feature("kept-placing-steps-first-on-the-placement-worker")
def test_the_placing_steps_of_the_place_and_masters_modules_but_quota_notice_are_kept() -> None:
    declared = (*place.STEPS, *masters.STEPS)
    placing = {step.name for step in declared if getattr(step, "placing", False)}
    kept = {step.name for step in declared if getattr(step, "kept", False)}

    assert kept - {"rank pass"} == placing - {"quota notice"}
    assert "rank pass" not in placing
    assert kept == {
        "master down",
        "tick master",
        "master scale",
        "seat alarm",
        "dispatch seat",
        "codex hook order",
        "rank pass",
    }


@pytest.mark.feature("swarm-tick-spawn-reserve")
@pytest.mark.parametrize("quota_ends", [True, False], ids=["quota step ended", "quota step cut"])
def test_dispatch_seat_runs_when_another_step_holds_the_placement_worker_past_the_lane(
    monkeypatch: pytest.MonkeyPatch, quota_ends: bool
) -> None:
    named = {step.name: step for step in registry.steps()}
    quota, expert, dispatch = (named[name] for name in ("quota notice", "expert seats", "dispatch seat"))
    release, placing = Event(), Event()

    def reads(ctx: Context) -> Result:
        assert placing.wait(10.0)
        if not quota_ends:
            release.wait(10.0)
        return Result()

    def holds(ctx: Context) -> Result:
        placing.set()
        sleep(1.0)
        return Result()

    monkeypatch.setitem(quota.__dict__, "run", reads)
    monkeypatch.setitem(expert.__dict__, "run", holds)
    monkeypatch.setitem(dispatch.__dict__, "run", lambda ctx: Result())
    try:
        with pool.running(workers=3, critical_s=0.5, slow_s=1.0):
            rows = engine.run_graph((quota, expert, dispatch), Context(View(), Deadline.after(10.0)))
    finally:
        release.set()
    records = {row.name: row for row in rows}
    assert records["quota notice"].cut is not quota_ends
    assert records["dispatch seat"].outcome == engine.OK


@pytest.mark.feature("kept-placing-steps-first-on-the-placement-worker")
def test_every_placing_step_of_the_tick_is_kept() -> None:
    placing = [step for step in registry.steps() if getattr(step, "placing", False)]

    assert "expert seats" in {step.name for step in placing}
    assert [step.name for step in placing if not getattr(step, "kept", False)] == []


@pytest.mark.feature("kept-placing-steps-first-on-the-placement-worker")
@pytest.mark.parametrize(
    ("worker_held_s", "reap_ends"), [(1.0, True), (0.0, False)], ids=["queued past the lane", "reap cut"]
)
def test_expert_seats_runs_after_the_lane_ended(
    monkeypatch: pytest.MonkeyPatch, worker_held_s: float, reap_ends: bool
) -> None:
    named = {step.name: step for step in registry.steps()}
    master, reap, expert = (named[name] for name in ("tick master", "reap", "expert seats"))
    release = Event()

    def reaps(ctx: Context) -> Result:
        if not reap_ends:
            release.wait(10.0)
        return Result()

    monkeypatch.setitem(master.__dict__, "run", _sleeping(worker_held_s))
    monkeypatch.setitem(reap.__dict__, "run", reaps)
    monkeypatch.setitem(expert.__dict__, "run", lambda ctx: Result())
    try:
        with pool.running(workers=3, critical_s=0.5, slow_s=1.0):
            rows = engine.run_graph((master, reap, expert), Context(View(), Deadline.after(10.0)))
    finally:
        release.set()
    records = {row.name: row for row in rows}
    assert records["reap"].cut is not reap_ends
    assert records["expert seats"].outcome == engine.OK


def test_a_kept_step_runs_after_its_lane_expired_and_a_step_it_needs_was_dropped() -> None:
    release = Event()
    steps = (
        Step("overrun", "a", _blocking(release)),
        Step("master down", "b", needs=frozenset({"overrun"}), kept=True),
        Step("other", "b", needs=frozenset({"overrun"})),
    )
    try:
        with pool.running(critical_s=0.3, slow_s=1.0):
            records = {r.name: r for r in engine.run_graph(steps, Context(View(), Deadline.after(10.0)))}
    finally:
        release.set()
    assert records["overrun"].cut and not records["overrun"].abandoned
    assert records["other"].skipped
    assert records["master down"].outcome == engine.OK


def test_an_overrunning_intent_check_still_lets_the_master_steps_run() -> None:
    release = Event()
    ran: list[str] = []

    def seat(name: str) -> Callable[[Context], Result]:
        def action(ctx: Context) -> Result:
            ran.append(name)
            return Result()

        return action

    steps = (
        Step("intent check", "wrapper intent", _blocking(release), budget_s=60.0, writes=JUDGED),
        Step("reboot pass", "wrapper reboot", _sleeping(0.5)),
        Step("master down", masters.SEATS, seat("master down"), kept=True),
        Step("tick master", masters.SEATS, seat("tick master"), kept=True),
        Step("page relay", "wrapper relay"),
    )
    sites = ("wrapper intent", "wrapper reboot", masters.SEATS, "wrapper relay")
    edged = registry.site_edges(steps, sites, {"wrapper relay": (JUDGED, frozenset())})
    try:
        with pool.running(critical_s=0.3, slow_s=1.0):
            records = {r.name: r for r in engine.run_graph(edged, Context(View(), Deadline.after(10.0)))}
            assert sorted(ran) == ["master down", "tick master"]
    finally:
        release.set()
    assert records["master down"].outcome == engine.OK
    assert records["tick master"].outcome == engine.OK
    assert records["intent check"].cut and not records["intent check"].abandoned
    assert records["page relay"].skipped


def _nothing(state: object, read: Callable[[str], object]) -> None:
    return None


def test_a_call_step_is_kept_only_when_it_declares_kept() -> None:
    assert CallStep("master down", masters.SEATS, _nothing, kept=True).kept is True
    assert CallStep("master down", masters.SEATS, _nothing).kept is False


def test_a_kept_step_runs_in_the_scheduling_context() -> None:
    seen: list[str] = []

    def read(ctx: Context) -> Result:
        seen.append(MARK.get())
        return Result()

    token = MARK.set("scheduled")
    try:
        with pool.running(critical_s=0.3, slow_s=1.0):
            engine.run_graph((Step("master down", "b", read, kept=True),), Context(View(), Deadline.after(10.0)))
    finally:
        MARK.reset(token)
    assert seen == ["scheduled"]

from threading import Event

import pytest

from scripts.tick import engine, pool, registry
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain, Lane, Result
from scripts.tick.steps import budgets


class View:
    def read(self, domain: Domain, key: str) -> object | None:
        return None


@pytest.mark.feature("tick-settle-after-finished-prerequisites")
@pytest.mark.parametrize("handed", [False, True], ids=["same graph", "handed lane"])
@pytest.mark.parametrize("dropped", [False, True], ids=["finished needs", "dropped need"])
@pytest.mark.parametrize("pass_ended", [False, True], ids=["live pass", "ended pass"])
def test_settle_runs_after_the_lane_only_when_its_required_steps_finished(
    monkeypatch: pytest.MonkeyPatch, handed: bool, dropped: bool, pass_ended: bool
) -> None:
    named = {step.name: step for step in registry.steps()}
    settle = named["settle"]
    dispatch = named["dispatch seat"]
    needs = [named[name] for name in sorted(settle.needs - {dispatch.name})]
    called: list[str] = []
    later: list[tuple[engine.StepRecord, ...]] = []
    deadline = Deadline.after(10.0)
    for step in needs:
        monkeypatch.setattr(step, "needs", frozenset())
        monkeypatch.setitem(step.__dict__, "run", lambda ctx: Result())
    monkeypatch.setattr(dispatch, "needs", frozenset(step.name for step in needs))

    def completes(ctx: Context) -> Result:
        assert 0.0 < ctx.deadline.live() <= settle.budget_s
        called.append("settle")
        return Result()

    monkeypatch.setitem(settle.__dict__, "run", completes)
    if handed:
        monkeypatch.setattr(named["orphans"], "lane", Lane("slow"))

    with pool.running(critical_s=60.0, reserves={}) as current:

        def finish(ctx: Context) -> Result:
            current.critical.expires_at = 0.0
            if pass_ended:
                deadline.expires_at = 0.0
            return Result()

        monkeypatch.setitem(dispatch.__dict__, "run", finish)
        if dropped:
            current.critical.expires_at = 0.0
        first = engine.run_graph((*needs, dispatch, settle), Context(View(), deadline), finished=later.append)
    records = {row.name: row for rows in (first, *later) for row in rows}
    if not pass_ended:
        assert records[dispatch.name].outcome == engine.OK
    assert called == ([] if dropped or pass_ended else ["settle"])
    assert records[settle.name].skipped is (dropped or pass_ended)
    if not dropped and not pass_ended:
        assert records[settle.name].outcome == engine.OK
    if dropped:
        assert records["reap"].skipped


@pytest.mark.feature("tick-settle-after-finished-prerequisites")
def test_settle_stays_off_when_a_required_step_is_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    named = {step.name: step for step in registry.steps()}
    settle, reap, dispatch = (named[name] for name in ("settle", "reap", "dispatch seat"))
    running, release = Event(), Event()
    now = [0.0]
    called: list[str] = []
    monkeypatch.setattr(reap, "needs", frozenset())
    monkeypatch.setattr(dispatch, "needs", frozenset())
    monkeypatch.setattr(settle, "needs", frozenset({reap.name, dispatch.name}))
    monkeypatch.setitem(settle.__dict__, "run", lambda ctx: called.append("settle") or Result())

    def holds(ctx: Context) -> Result:
        running.set()
        assert release.wait(10.0)
        return Result()

    monkeypatch.setitem(reap.__dict__, "run", holds)
    try:
        with pool.running(critical_s=60.0, reserves={}) as current:
            current.critical.expires_at = 60.0
            current.critical.clock = lambda: now[0]

            def finish(ctx: Context) -> Result:
                assert running.wait(10.0)
                now[0] = 61.0
                return Result()

            monkeypatch.setitem(dispatch.__dict__, "run", finish)
            records = {
                row.name: row
                for row in engine.run_graph((reap, dispatch, settle), Context(View(), Deadline.after(10.0)))
            }
    finally:
        release.set()
    assert records["reap"].cut
    assert records["settle"].skipped
    assert called == []


@pytest.mark.feature("tick-settle-after-finished-prerequisites")
def test_settle_stays_off_when_a_required_body_outlives_its_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    named = {step.name: step for step in registry.steps()}
    settle, prerequisite, dispatch = (named[name] for name in ("settle", "launch checks", "dispatch seat"))
    started, release, ended = Event(), Event(), Event()
    called: list[str] = []
    monkeypatch.setattr(prerequisite, "needs", frozenset())
    monkeypatch.setattr(prerequisite, "floor_s", 0.01)
    monkeypatch.setattr(dispatch, "needs", frozenset({prerequisite.name}))
    monkeypatch.setattr(settle, "needs", frozenset({prerequisite.name, dispatch.name}))
    monkeypatch.setitem(settle.__dict__, "run", lambda ctx: called.append("settle") or Result())

    def holds(ctx: Context) -> Result:
        started.set()
        try:
            assert release.wait(10.0)
            return Result()
        finally:
            ended.set()

    monkeypatch.setitem(prerequisite.__dict__, "run", holds)
    token = budgets.LIVE.set({})
    try:
        with pool.running(critical_s=60.0, reserves={}) as current:

            def finish(ctx: Context) -> Result:
                assert started.is_set()
                current.critical.expires_at = 0.0
                return Result()

            monkeypatch.setitem(dispatch.__dict__, "run", finish)
            records = {
                row.name: row
                for row in engine.run_graph((prerequisite, dispatch, settle), Context(View(), Deadline.after(10.0)))
            }
    finally:
        release.set()
        assert ended.wait(10.0)
        budgets.LIVE.reset(token)
    assert records[prerequisite.name].abandoned
    assert not records[prerequisite.name].skipped
    assert records[settle.name].skipped
    assert called == []


@pytest.mark.feature("tick-settle-after-finished-prerequisites")
def test_settle_waits_for_a_pending_hook_only_inside_the_pass_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    settle = next(step for step in registry.steps() if step.name == "settle")
    waits: list[float] = []

    class PendingHook(Event):
        def wait(self, timeout: float | None = None) -> bool:
            assert timeout is not None
            waits.append(timeout)
            return False

    monkeypatch.setattr(settle, "needs", frozenset())
    gate = engine.SiteGate({}, lambda step: False)
    gate.opening[settle.group] = PendingHook()
    with pool.running(critical_s=60.0, reserves={}):
        engine.run_graph((settle,), Context(View(), Deadline.after(0.05)), gate=gate)
    assert len(waits) == 1
    assert 0.0 <= waits[0] <= 0.05

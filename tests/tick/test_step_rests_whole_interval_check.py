from collections.abc import Callable, Iterable

import pytest

from scripts.feature_checks import step_rests_whole_interval
from scripts.swarm import timing
from scripts.tick import engine
from scripts.tick.step import Step

pytestmark = pytest.mark.unit


def _a_minute_early(ordered: Iterable[Step], cadence: float) -> frozenset[str]:
    store, slug, current = timing.STORE.get(), timing.SWARM.get(), timing.PASS.get()
    assert slug is not None and current is not None
    now, ends = current["start_ms"] / 1000, timing.step_ends(store, slug)
    every = {step.name: engine.interval_s(step, cadence) for step in ordered}
    return frozenset(
        name
        for name, seconds in every.items()
        if seconds > engine.CRON_S and name in ends and now - ends[name] <= seconds - engine.CRON_S
    )


def _blind(ordered: Iterable[Step], cadence: float) -> frozenset[str]:
    return frozenset()


def _never_due(ordered: Iterable[Step], cadence: float) -> frozenset[str]:
    store, slug = timing.STORE.get(), timing.SWARM.get()
    assert slug is not None
    ends = timing.step_ends(store, slug)
    return frozenset(step.name for step in ordered if step.interval_s > engine.CRON_S and step.name in ends)


@pytest.mark.feature("swarm-tick-step-isolation")
def test_the_fresh_check_plays_a_whole_rest_on_the_real_engine() -> None:
    assert step_rests_whole_interval.rests()


@pytest.mark.feature("swarm-tick-step-isolation")
@pytest.mark.parametrize("resting", [_a_minute_early, _blind, _never_due])
def test_the_fresh_check_rejects_an_engine_that_rests_a_step_too_short_or_for_good(
    monkeypatch: pytest.MonkeyPatch, resting: Callable[[Iterable[Step], float], frozenset[str]]
) -> None:
    monkeypatch.setattr(engine, "resting", resting)
    assert not step_rests_whole_interval.rests()


@pytest.mark.feature("swarm-tick-step-isolation")
def test_the_fresh_check_rejects_an_engine_that_stores_no_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timing, "step_ended", lambda store, slug, name, ended: None)
    assert not step_rests_whole_interval.rests()

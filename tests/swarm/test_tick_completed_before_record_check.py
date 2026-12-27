from contextvars import Context as ContextCopy

import pytest

from scripts.feature_checks import tick_completed_before_record
from scripts.swarm import timing
from scripts.tick import engine
from scripts.tick.step import Context, Result, Step


@pytest.mark.feature("tick-finished-step-ends-at-lane-expiry")
def test_the_fresh_check_plays_blocked_records_real_cuts_and_recording_failures() -> None:
    assert tick_completed_before_record.completed()


@pytest.mark.feature("tick-finished-step-ends-at-lane-expiry")
def test_the_fresh_check_rejects_work_results_published_after_the_timing_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def deferred(
        outcome: list[Result | BaseException],
        caller: ContextCopy,
        step: Step,
        ctx: Context,
        run: engine._Run,
        budget_s: float,
    ) -> None:
        try:
            outcome.append(
                caller.run(timing.within, budget_s, step.run, ctx, lane=step.lane, name=step.name, on_end=run.end)
            )
        except BaseException as exc:
            outcome.append(exc)
        finally:
            run.end()

    monkeypatch.setattr(engine, "_record", deferred)
    assert not tick_completed_before_record.completed()


@pytest.mark.feature("swarm-tick-step-overlap-hold")
def test_the_fresh_check_rejects_a_next_pass_held_by_a_run_that_only_writes_its_timing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine, "_working", lambda worker: worker is not None and worker.is_alive())
    assert not tick_completed_before_record.completed()

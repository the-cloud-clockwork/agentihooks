from collections.abc import Callable

import pytest


@pytest.mark.feature("tick-job-starts-handed-over")
def test_the_registered_check_sees_the_step_end_before_the_process_started() -> None:
    from scripts.swarm.fresh_proof import CHECKS

    assert CHECKS["tick-job-starts-handed-over"]()


@pytest.mark.feature("tick-job-starts-handed-over")
def test_the_check_refuses_a_step_that_waits_for_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import tick_job_starts_handed_over
    from scripts.tick import pool

    def waits(name: str, start: Callable[[], object]) -> object:
        return start()

    monkeypatch.setattr(tick_job_starts_handed_over, "SLOW_S", 0.05)
    monkeypatch.setattr(pool, "hand_over", waits)
    assert not tick_job_starts_handed_over.holds()

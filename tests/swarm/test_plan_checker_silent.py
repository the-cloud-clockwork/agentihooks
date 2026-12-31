from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import plan_checker_silent
from scripts.swarm import fresh_proof, prompt, trace_plan


@pytest.mark.feature("plan-checker-silent")
def test_the_registered_check_retries_unchecked_plans_and_preserves_a_refusal() -> None:
    check = fresh_proof.CHECKS["plan-checker-silent"]
    assert check is plan_checker_silent.holds
    assert check()


@pytest.mark.feature("plan-checker-silent")
def test_the_check_fails_when_an_unchanged_unchecked_plan_stays_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    real = trace_plan.run

    def cached(folder: Path, *args: Any, **kwargs: Any) -> tuple[dict[str, Any], bool]:
        record = trace_plan.load(folder)
        return (record, False) if record else real(folder, *args, **kwargs)

    monkeypatch.setattr(trace_plan, "run", cached)
    assert not plan_checker_silent.holds()


@pytest.mark.feature("plan-checker-silent")
def test_the_check_fails_when_a_refusing_verdict_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    real = plan_checker_silent.build.plan_areas

    def allowed(*args: Any, **kwargs: Any) -> tuple[str, str | list[str]]:
        status, areas = real(*args, **kwargs)
        return (trace_plan.PASS, []) if status == trace_plan.FAIL else (status, areas)

    monkeypatch.setattr(plan_checker_silent.build, "plan_areas", allowed)
    assert not plan_checker_silent.holds()


@pytest.mark.feature("plan-checker-silent")
def test_the_check_fails_when_launch_requires_a_passing_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prompt, "RECON_FIRST", ("before a passing verdict",))
    assert not plan_checker_silent.holds()

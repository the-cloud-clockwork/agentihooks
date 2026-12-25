"""The smoke job of the gate is not cut by its own limit while GitHub serves the commit slowly."""

from pathlib import Path

import pytest

from scripts.feature_checks import smoke_limit
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("smoke-job-holds-slow-checkout")
def test_the_smoke_job_outlasts_its_slowest_measured_checkout_and_work() -> None:
    assert smoke_limit.held()


@pytest.mark.feature("smoke-job-holds-slow-checkout")
def test_the_live_check_is_registered() -> None:
    assert fresh_proof.CHECKS["smoke-job-holds-slow-checkout"] is smoke_limit.held


@pytest.mark.feature("smoke-job-holds-slow-checkout")
@pytest.mark.parametrize(("minutes", "holds"), [(5, False), (8, False), (9, True)])
def test_the_live_check_fails_on_a_limit_the_slow_checkout_uses_up(tmp_path: Path, minutes: int, holds: bool) -> None:
    workflows = tmp_path / ".github/workflows"
    workflows.mkdir(parents=True)
    (workflows / "brain-smoke.yml").write_text(f"jobs: {{smoke: {{timeout-minutes: {minutes}}}}}\n")
    assert smoke_limit.held(tmp_path) is holds

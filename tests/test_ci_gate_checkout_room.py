"""No job of the release gate is cut by its own limit while GitHub serves the commit slowly."""

from pathlib import Path

import pytest

from scripts.feature_checks import gate_checkout_room
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("gate-jobs-hold-slow-checkout")
def test_every_gate_job_outlasts_the_slowest_measured_checkout_and_its_work() -> None:
    assert gate_checkout_room.short() == []


@pytest.mark.feature("gate-jobs-hold-slow-checkout")
def test_every_measured_or_exempt_job_is_still_a_job_of_the_gate() -> None:
    jobs = {name for name, _ in gate_checkout_room._jobs(gate_checkout_room.ROOT, "test.yml")}
    named = (
        set(gate_checkout_room.WORK_SECONDS)
        | gate_checkout_room.FEW_FILES
        | gate_checkout_room.NOT_IN_A_GATE
        | gate_checkout_room.PINNED_BY_THE_RELEASED_GRADER
    )
    assert named - jobs == set()


@pytest.mark.feature("gate-jobs-hold-slow-checkout")
def test_the_live_check_is_registered() -> None:
    assert fresh_proof.CHECKS["gate-jobs-hold-slow-checkout"] is gate_checkout_room.held


@pytest.mark.feature("gate-jobs-hold-slow-checkout")
@pytest.mark.parametrize(("minutes", "holds"), [(3, False), (7, False), (8, True)])
def test_the_live_check_fails_on_a_limit_the_slow_checkout_uses_up(tmp_path: Path, minutes: int, holds: bool) -> None:
    workflows = tmp_path / ".github/workflows"
    workflows.mkdir(parents=True)
    checkout = "steps: [{uses: actions/checkout@v4}]"
    (workflows / "test.yml").write_text(
        f"jobs: {{install-smoke: {{timeout-minutes: {minutes}, {checkout}}}, called: {{uses: ./.github/workflows/b.yml}}}}\n"
    )
    (workflows / "b.yml").write_text(f"jobs: {{inner: {{timeout-minutes: 6, {checkout}}}}}\n")
    assert gate_checkout_room.held(tmp_path) is holds
    for limit in ("5", "\"${{ github.event_name == 'push' && 60 || 5 }}\""):
        (workflows / "b.yml").write_text(f"jobs: {{inner: {{timeout-minutes: {limit}, {checkout}}}}}\n")
        assert "called / inner" in gate_checkout_room.short(tmp_path)

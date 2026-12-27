from concurrent.futures import ThreadPoolExecutor

import pytest

from scripts.ci_lab import scheduler
from scripts.feature_checks.registered import lab_old_grade_closes_together
from scripts.swarm import fresh_proof

NAME = "lab-old-grade-closes-together"
pytestmark = pytest.mark.wall_clock


@pytest.mark.feature("lab-old-grade-close-together")
def test_the_registered_check_closes_three_open_checks_together_once() -> None:
    assert fresh_proof.CHECKS[NAME] is lab_old_grade_closes_together.check
    assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("lab-old-grade-close-together")
def test_the_registered_check_refuses_serial_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    def serial(*, max_workers: int) -> ThreadPoolExecutor:
        return ThreadPoolExecutor(max_workers=1)

    monkeypatch.setattr(scheduler, "ThreadPoolExecutor", serial)
    assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("lab-old-grade-close-together")
def test_the_registered_check_refuses_to_pass_without_closing_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler.Scheduler, "_post", lambda *args: [])
    assert fresh_proof.CHECKS[NAME]() is False

import pytest

from scripts.feature_checks import scheduler_dead_history
from scripts.scheduler import history_reap
from scripts.scheduler.core import Scheduler
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("scheduler-dead-history-reap")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["scheduler-dead-history-reaped"] is scheduler_dead_history.reaped
    assert scheduler_dead_history.reaped() is True


@pytest.mark.feature("scheduler-dead-history-reap")
@pytest.mark.parametrize("broken", ["nothing goes", "every pod goes", "every mark goes"])
def test_the_check_fails_once_a_pass_keeps_or_removes_too_much(monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    if broken == "nothing goes":
        monkeypatch.setattr(Scheduler, "_reap_history", lambda self, now: None)
    elif broken == "every pod goes":
        monkeypatch.setattr(history_reap, "unserved", lambda document, now: True)
    else:
        monkeypatch.setattr(history_reap, "_rows", lambda document: [])
    assert scheduler_dead_history.reaped() is False

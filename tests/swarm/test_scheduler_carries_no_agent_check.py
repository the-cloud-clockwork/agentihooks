"""The fresh session check of the scheduler service's variables."""

import pytest

from scripts.feature_checks import scheduler_carries_no_agent
from scripts.scheduler import service
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("scheduler-carries-no-agent")
def test_the_registered_check_passes_on_the_code_as_it_is() -> None:
    assert fresh_proof.CHECKS["scheduler-carries-no-agent"] is scheduler_carries_no_agent.carries_none
    assert scheduler_carries_no_agent.carries_none() is True


@pytest.mark.feature("scheduler-carries-no-agent")
def test_the_check_fails_once_the_scheduler_keeps_every_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "service_environ", dict)
    assert scheduler_carries_no_agent.carries_none() is False

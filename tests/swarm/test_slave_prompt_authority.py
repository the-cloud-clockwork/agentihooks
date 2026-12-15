"""The slave's opening prompt gives it its master's authority and sends no decision back up."""

from typing import Any

import pytest

from scripts.swarm import prompt
from scripts.swarm_v2 import slave_seats

pytestmark = pytest.mark.unit

NAME = "slave@a1b2c3-0001"
TASK: dict[str, Any] = {"id": "slave", "title": "slave of master sw-master-1", "master": "sw-master-1"}


def _built() -> str:
    return prompt.build_slave("sw", "/repo", NAME, TASK)


@pytest.mark.feature("slave-prompt-mirrors-master")
def test_the_slave_prompt_hands_it_the_masters_authority() -> None:
    built = _built()
    assert "You hold your master's authority for the swarm's routine work and act on it yourself" in built
    assert "Never send a decision up to your master." in built


@pytest.mark.feature("slave-prompt-mirrors-master")
@pytest.mark.parametrize(
    "gone",
    ["Authority stays with your master", "Slave report", "--fyi", "Propose work you find as a follow up"],
)
def test_the_slave_prompt_sends_nothing_up(gone: str) -> None:
    assert gone not in _built()


@pytest.mark.feature("slave-prompt-mirrors-master")
def test_the_slave_prompt_keeps_the_revive_duty_and_the_operator_questions_line() -> None:
    built = _built()
    assert slave_seats.REVIVE_RULE.format(slug="sw") in built
    assert prompt.NO_ASKS.format(slug="sw") in built


@pytest.mark.feature("slave-prompt-mirrors-master")
def test_the_slave_joins_the_ledger_as_orchestrator() -> None:
    assert f"Run once: agentihooks api --slug sw --as {NAME} join --role orchestrator." in _built()

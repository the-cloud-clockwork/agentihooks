"""The fresh session check of the panel class counts answers no once the panel data miscounts experts or slaves."""

from collections import Counter

import pytest

from hooks.context import agent_class
from scripts.events import factory, state
from scripts.feature_checks import panel_class_counts
from scripts.swarm import commands, fresh_proof, name_state
from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit


@pytest.mark.feature("capacity-expert-slave-classes")
def test_the_registered_check_counts_running_experts_and_slaves_as_the_agent_list() -> None:
    assert fresh_proof.CHECKS["panel-class-counts"] is panel_class_counts.equal
    assert panel_class_counts.counted() == (Counter(expert=2, slave=1), Counter(expert=2, slave=1))
    assert panel_class_counts.equal() is True


@pytest.mark.feature("capacity-expert-slave-classes")
def test_the_check_opens_no_message_server_where_the_fleet_keeps_its_names_on_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[object] = []
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, ",".join(state.FLEET_BUCKETS))
    monkeypatch.setattr(factory, "open_bus", opened.append)
    state.forget()
    name_state.forget()
    assert panel_class_counts.equal() is True
    assert opened == []


@pytest.mark.feature("capacity-expert-slave-classes")
@pytest.mark.parametrize("lost", ["expert", "slave"])
def test_the_check_fails_once_the_panel_data_loses_a_class(monkeypatch: pytest.MonkeyPatch, lost: str) -> None:
    resolved = agent_class.of_agent

    def of_agent(lane: str, profile: str) -> str:
        return "engineer" if lane == lost else resolved(lane, profile)

    monkeypatch.setattr(agent_class, "of_agent", of_agent)
    assert panel_class_counts.equal() is False


@pytest.mark.feature("capacity-expert-slave-classes")
def test_the_check_fails_once_the_page_read_drops_an_expert(monkeypatch: pytest.MonkeyPatch) -> None:
    read = commands.view

    def view(store: RedisStore, slug: str) -> dict[str, object]:
        status = read(store, slug)
        first = next(agent for agent in status["agents"] if agent["lane"] == "expert")
        return {**status, "agents": [agent for agent in status["agents"] if agent is not first]}

    monkeypatch.setattr(commands, "view", view)
    assert panel_class_counts.equal() is False

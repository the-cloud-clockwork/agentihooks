from dataclasses import replace
from typing import Any

import pytest

from scripts.feature_checks import agent_record_follows_process
from scripts.hive import orders
from scripts.swarm import fresh_proof, spawn_counts

pytestmark = pytest.mark.unit


@pytest.mark.feature("agent-record-follows-process")
@pytest.mark.parametrize("fault", ["", "record", "reap", "empty"])
def test_registered_check_observes_reopening_and_truthful_reap(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    reap = orders.Consumer.reap_execution

    def old_record(store: Any, slug: str, agent: Any, runtime: Any, launched: Any) -> None:
        agent = replace(agent, runtime_target={**agent.runtime_target, "pid": 11, "pid_start": 1})
        store.put_agent(slug, agent)

    def empty_done(consumer: Any, order: Any, agent: Any) -> Any:
        answer = reap(consumer, order, agent)
        return orders.Ack(orders.DONE, agent.runtime_target) if answer.status == orders.FAILED else answer

    if fault == "record":
        monkeypatch.setattr(spawn_counts, "placed", old_record)
    elif fault == "reap":
        monkeypatch.setattr(orders.Consumer, "reap_execution", lambda *_args: orders.Ack(orders.DONE, {}))
    elif fault == "empty":
        monkeypatch.setattr(orders.Consumer, "reap_execution", empty_done)

    assert agent_record_follows_process.follows_process() is not bool(fault)
    assert fresh_proof._observe("agent-record-follows-process") is not bool(fault)

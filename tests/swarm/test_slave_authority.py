"""The slave mirrors its master's authority: every check that admits the master lane admits the slave lane too."""

import argparse
from typing import Any, cast

import pytest

from scripts.swarm import cli
from scripts.swarm.store import AgentRecord, SwarmError
from tests.swarm.test_master_clearance import FAMILIES, acting, changed, swarm  # noqa: F401

pytestmark = pytest.mark.unit

SLAVE = "slave@a1b2c3-0001"
GATED = (
    "only the master or the operator gives a finding a verdict",
    "only the master or the operator presses panic on",
    "only the master or the operator prioritizes the merge queue",
    "only the master or the operator classifies an execution attempt",
    "reindex requires the master or operator",
)


def _seated(store: Any) -> None:
    store.put_agent("demo", AgentRecord(SLAVE, "slave", "", seat="slave@demo", state="working"))
    store.seats.occupy("slave@demo", SLAVE, at=1)


@pytest.mark.feature("slave-master-authority")
@pytest.mark.parametrize("message", GATED)
def test_the_slave_passes_every_master_or_operator_check(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    message: str,
) -> None:
    store, _ = swarm
    _seated(store)
    acting(monkeypatch, SLAVE, "demo")
    assert cli._master_or_operator(store, argparse.Namespace(slug="demo", name=SLAVE), message) == SLAVE


@pytest.mark.feature("slave-master-authority")
def test_an_engineer_still_fails_the_master_or_operator_check(swarm: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    store, _ = swarm
    acting(monkeypatch, "engineer@a1b2c3-0002", "demo")
    with pytest.raises(SwarmError):
        cli._master_or_operator(store, argparse.Namespace(slug="demo", name="engineer@a1b2c3-0002"), GATED[0])


@pytest.mark.feature("slave-master-authority")
@pytest.mark.parametrize("family", FAMILIES)
def test_the_slave_uses_each_swarm_control(swarm: Any, monkeypatch: pytest.MonkeyPatch, family: str) -> None:  # noqa: F811
    store, ledger = swarm
    _seated(store)
    store.update("demo", lanes={"master": {"agent": "claude"}})
    before = changed(store)
    acting(monkeypatch, SLAVE, "demo")
    assert cli.main(["demo", *FAMILIES[family][0]]) == 0
    assert changed(store) != before
    assert len(ledger.notes) == 1


@pytest.mark.feature("slave-master-authority")
def test_the_slave_queues_without_a_task_claim(swarm: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    store, _ = swarm
    _seated(store)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    acting(monkeypatch, SLAVE, "demo")
    assert cli._hotfix_master(store, argparse.Namespace(slug="demo", name="")) is True


@pytest.mark.feature("slave-master-authority")
def test_the_slave_chooses_resume_or_fresh(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.swarm import resume

    store, _ = swarm
    _seated(store)
    acting(monkeypatch, SLAVE, "demo")
    chosen: list[str] = []

    def decide(store: Any, slug: str, agent: str, choice: str, *rest: Any) -> Any:
        chosen.append(choice)
        return resume.Outcome(agent, "eng", "t1", choice, "")

    monkeypatch.setattr(resume, "decide", decide)
    assert cli.main(["demo", "restore-decision", "engineer@a1b2c3-0002", "fresh"]) == 0
    assert chosen == ["fresh"]


@pytest.mark.feature("slave-master-authority")
def test_the_slave_reviews_a_plan_at_delegate_autonomy(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import phase_state, plan_review

    monkeypatch.setattr(phase_state, "lifecycle", lambda phase, doc: "in_review")
    slave = AgentRecord(SLAVE, "slave", "", seat="slave@demo")
    assert plan_review.refusal(slave, "delegate", {"id": "p1"}, {}) == ""
    engineer = AgentRecord("engineer@a1b2c3-0002", "eng", "t1")
    assert plan_review.refusal(engineer, "delegate", {"id": "p1"}, {}).startswith("only the swarm master")


@pytest.mark.feature("slave-master-authority")
def test_the_slave_reviews_a_closed_enhancement(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from scripts.swarm import enhance_review
    from scripts.swarm.plan_review import Decision

    set_to: list[tuple[str, str]] = []
    ledger = SimpleNamespace(
        task=lambda slug, task: {"id": task, "enhances": "t1", "description": "d"},
        set_enhancement=lambda slug, target, value, by, expected: set_to.append((target, by)),
    )
    monkeypatch.setattr(enhance_review, "active", lambda *args: True)
    slave = AgentRecord(SLAVE, "slave", "", seat="slave@demo")
    reviewed = enhance_review.review(ledger, "demo", slave, "delegate", Decision("approve", "", "", "e1"))
    assert reviewed["state"] == "approved"
    assert set_to == [("t1", SLAVE)]


@pytest.mark.feature("slave-master-authority")
def test_the_slave_chooses_resume_or_fresh_on_a_kubernetes_seat(swarm: Any) -> None:  # noqa: F811
    from scripts.swarm_v2.api.recovery import RecoveryAPI

    store, _ = swarm
    _seated(store)
    api = RecoveryAPI(store, "demo", lambda: None, agent=lambda slug, token, name: True)
    api._authorize("token", SLAVE)


@pytest.mark.feature("slave-master-authority")
@pytest.mark.parametrize("lane", ["master", "slave"])
def test_a_routed_master_or_slave_spawn_joins_the_ledger_as_orchestrator(
    monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    from types import SimpleNamespace

    from scripts.swarm import ledger_client
    from scripts.swarm_v2.runtime import routed

    joined: list[tuple[str, str, str]] = []

    class Client:
        def __init__(self, service: bool = False) -> None:
            self.service = service

        def join(self, slug: str, name: str, role: str) -> None:
            joined.append((slug, name, role))

    monkeypatch.setattr(ledger_client, "LedgerClient", Client)
    placed = SimpleNamespace(ok=True, value="placed")
    router = SimpleNamespace(spawn_backend=lambda request: "local", spawn=lambda request: placed)
    runtime = routed.RoutedRuntime(cast(Any, SimpleNamespace()), cast(Any, router), None)
    runtime.spawn(SimpleNamespace(slug="demo"), lane, f"{lane}@a1b2c3-0001", {})
    assert joined == [("demo", f"{lane}@a1b2c3-0001", "orchestrator")]

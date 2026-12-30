from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

from scripts.hive import remove
from scripts.swarm import idle, naming
from scripts.swarm.runtime import PaneObservation
from scripts.swarm.store import AgentRecord
from scripts.tick.steps import agents


def rolled() -> bool:
    own = AgentRecord(
        naming.build("engineer", "a1b2c3", 1),
        "eng",
        "task",
        member="old",
        hive="check-hive",
        runtime_target={"process_namespace": "old-pod"},
    )
    sibling = replace(
        own,
        name=naming.build("engineer", "a1b2c3", 2),
        task="other",
        member="new",
        runtime_target={"process_namespace": "new-pod"},
    )
    live = [own, sibling]
    claims = {own.task: own.name, sibling.task: sibling.name}
    rows = {agent.task: {"state": "claimed", "claimed_by": agent.name} for agent in live}
    handoffs: dict[str, dict[str, str]] = {}

    def handed(slug: str, task: str) -> dict[str, str] | None:
        return handoffs.get(task)

    def claimant(slug: str, task: str) -> str | None:
        return claims.get(task)

    def release(slug: str, task: str, name: str) -> str | None:
        return claims.pop(task, None)

    def drop(slug: str, name: str) -> bool:
        live.remove(next(agent for agent in live if agent.name == name))
        return True

    def save(slug: str, task: str, text: str, seat: str = "", envelope: dict[str, str] | None = None) -> None:
        handoffs[task] = envelope or {}

    def task_row(slug: str, task: str) -> dict[str, str] | None:
        return rows.get(task)

    def update(slug: str, task: str, fields: dict[str, str], if_state: tuple[str, ...] = ()) -> None:
        rows[task].update(fields)

    def hosted(store: Any, hive: str) -> list[tuple[str, AgentRecord]]:
        return [("check", agent) for agent in live]

    def envelope(
        store: Any, slug: str, agent: AgentRecord, reason: str, rows: Any, at: int, run: Any
    ) -> dict[str, str]:
        return {"agent": agent.name}

    store = Mock()
    store.handoff_envelope.side_effect = handed
    store.claimant.side_effect = claimant
    store.claim_generation.return_value = 1
    store.release.side_effect = release
    store.drop_agent.side_effect = drop
    store.put_handoff.side_effect = save
    ledger = Mock()
    ledger.task.side_effect = task_row
    ledger.update_task.side_effect = update
    with (
        TemporaryDirectory() as folder,
        patch.multiple(
            remove, hosted=hosted, _sibling_names=Mock(return_value=frozenset[str]()), _order=Mock(), _withdraw=Mock()
        ),
        patch.object(remove.registry, "show", return_value={}),
        patch.object(remove.registry, "leave", return_value=True),
        patch.object(remove.Repeats, "run"),
        patch("scripts.handoff.envelope.build", side_effect=envelope),
        patch("scripts.handoff.transfers.record"),
    ):
        host = remove.Host(
            clock=lambda: 0.0,
            wall=lambda: 1.0,
            namespace=lambda: "old-pod",
            started=lambda: 0,
            ledger=lambda: ledger,
            home=Path(folder),
            worktrees=Path(folder) / "worktrees",
        )
        remove.settle(store, "check-hive", 0, host, "old")
    return (
        live == [sibling]
        and own.task not in claims
        and rows[own.task] == {"state": "open", "claimed_by": ""}
        and handoffs.get(own.task, {}).get("agent") == own.name
        and claims.get(sibling.task) == sibling.name
        and rows[sibling.task]["state"] == "claimed"
    )


def dead() -> bool:
    agent = AgentRecord(
        naming.build("engineer", "a1b2c3", 1),
        "eng",
        "task",
        hive="check-hive",
        runtime_target={"host_id": "check-hive"},
    )
    report = Mock()
    report.vanished.return_value = False
    report.gone.return_value = False
    report.lost.return_value = False
    runtime = Mock()
    runtime.observe.return_value = PaneObservation("dead")
    with patch.object(agents.tick.reports, "Reports", return_value=report):
        reason = getattr(agents, "_remote_gone_reason")("check", Mock(), runtime, agent, 1_000)
    return (
        reason == "its hive pane is gone"
        and idle.verdict("dead", {"state": "working", "at": 1_000}, None, 1_000) == "dead"
    )


def holds() -> bool:
    return rolled() and dead()

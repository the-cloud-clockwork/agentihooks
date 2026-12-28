from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from scripts.hive import remove
from scripts.swarm import idle, naming
from scripts.swarm.runtime import PaneObservation
from scripts.swarm.store import AgentRecord
from scripts.tick.steps import agents


def rolled() -> bool:
    own = AgentRecord(naming.build("engineer", "a1b2c3", 1), "eng", "task", member="old", hive="check-hive")
    sibling = replace(own, name=naming.build("engineer", "a1b2c3", 2), task="other", member="new")
    live = [own, sibling]
    claims = {own.task: own.name, sibling.task: sibling.name}
    rows = {agent.task: {"state": "claimed", "claimed_by": agent.name} for agent in live}
    handoffs: dict[str, dict] = {}
    store = Mock()
    store.handoff_envelope.side_effect = lambda slug, task: handoffs.get(task)
    store.claimant.side_effect = lambda slug, task: claims.get(task)
    store.claim_generation.return_value = 1
    store.release.side_effect = lambda slug, task, name: claims.pop(task, None)
    store.drop_agent.side_effect = lambda slug, name: (
        live.remove(next(agent for agent in live if agent.name == name)) or True
    )
    store.put_handoff.side_effect = lambda slug, task, text, **kw: handoffs.update({task: kw["envelope"]})
    ledger = Mock()
    ledger.task.side_effect = lambda slug, task: rows.get(task)
    ledger.update_task.side_effect = lambda slug, task, fields, **kw: rows[task].update(fields)
    with (
        TemporaryDirectory() as folder,
        patch.multiple(
            remove,
            hosted=lambda store, hive: [("check", agent) for agent in live],
            _sibling_names=lambda *args: frozenset(),
            _order=Mock(),
            _withdraw=Mock(),
        ),
        patch.object(remove.registry, "show", return_value={}),
        patch.object(remove.registry, "leave", return_value=True),
        patch.object(remove.Repeats, "run"),
        patch(
            "scripts.handoff.envelope.build", side_effect=lambda store, slug, agent, *args, **kw: {"agent": agent.name}
        ),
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
        reason = agents._remote_gone_reason("check", Mock(), runtime, agent, 1_000)
    return (
        reason == "its hive pane is gone"
        and idle.verdict("dead", {"state": "working", "at": 1_000}, None, 1_000) == "dead"
    )


def holds() -> bool:
    return rolled() and dead()

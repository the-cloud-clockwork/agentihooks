"""Live check that a hive writes the process a resume started into the record of the agent, which the record keeps only
for a later launch, and answers a retire order done only once no process of that agent runs, asked of the installed code
over a stand in store."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

SLUG, NAME, HIVE = "probe", "probe-engineer", "probe-hive"
FIRST = {"host_id": HIVE, "process_namespace": "probe", "pid": 11, "pid_start": 1}
SECOND = {**FIRST, "pid": 22, "pid_start": 2}


def _agent() -> Any:
    from scripts.swarm.store import AgentRecord

    return AgentRecord(NAME, "eng", "probe", runtime_target=FIRST, pane_id="w0:p0", launched_at=1)


def _consumer() -> Any:
    from scripts.hive import orders
    from scripts.swarm_v2.runtime.base import LOCAL, Outcome, Status

    placed = SimpleNamespace(pane_id="w0:p1", launched_at=2, profile_decision={"validation": {"pid": 22}})
    runtime = MagicMock()
    runtime.reap.return_value = runtime.terminate.return_value = Outcome("probe", Status.OK, LOCAL)
    runtime.recover.return_value = Outcome("recover", Status.OK, LOCAL, placed)
    runtime.namespace.return_value = "probe"
    runtime.table.return_value = {22: SimpleNamespace(start_time=2)}
    consumer: Any = orders.Consumer(MagicMock(), HIVE, runtime)
    consumer.store = MagicMock()
    consumer.store.config.return_value = SimpleNamespace(repo_origin="")
    return consumer


def _recorded() -> Any:
    """The record a resume of the agent writes."""
    from scripts.hive import orders
    from scripts.swarm import expert_lineage, spawn_counts

    consumer = _consumer()
    with (
        patch.object(orders.Consumer, "_holding", return_value=_agent()),
        patch.object(expert_lineage, "resumed", return_value=_agent()),
        patch.object(spawn_counts, "record"),
    ):
        consumer.resume(orders.CommandOrder("probe", "resume", SLUG, NAME))
    return consumer.store.put_agent.call_args.args[1]


def _retired(left: Any) -> bool:
    """Whether a retire order is answered done while ``left`` is the process that still runs for the agent."""
    from scripts.hive import orders
    from scripts.swarm import reaper

    with patch.object(orders, "reopened_process", return_value=left), patch.object(reaper, "scratch_homes"):
        order = orders.CommandOrder("probe", "retire", SLUG, NAME)
        return _consumer()._retire(order, _agent(), None).status == orders.DONE


def ends_resumed_process() -> bool:
    """Whether a resumed agent is recorded with the process that runs now and retired only once that is gone."""
    from scripts.swarm import execution

    first, resumed = _agent(), _recorded()
    landed, refused = execution._resolve(first, resumed)  # pyright: ignore[reportPrivateUsage]
    older, stale = execution._resolve(landed, first)  # pyright: ignore[reportPrivateUsage]
    _, moved = execution._resolve(first, replace(resumed, launched_at=1))  # pyright: ignore[reportPrivateUsage]
    kept = landed.runtime_target == older.runtime_target == SECOND and not refused and not stale and moved
    return kept and _retired(None) and not _retired(SimpleNamespace(pid=22, start_time=2))

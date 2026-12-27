from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from scripts.hive.orders import DONE, FAILED, Ack, CommandOrder, Consumer
from scripts.swarm import dead_resume, expert_lineage, naming, spawn_counts
from scripts.swarm.store import AgentRecord
from scripts.swarm.tick import Placed
from scripts.swarm_v2.runtime import process
from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

SLUG, HIVE, NAMESPACE = "probe", "probe-hive", "probe-processes"
NAME = naming.build("engineer", "a1b2c3", 1)


class Processes:
    def __init__(self) -> None:
        self.table: dict[int, Any] = {11: SimpleNamespace(pid=11, start_time=1, state="S")}
        self.ended: list[int] = []

    def retire_process(self, agent: AgentRecord, pid: int | None, homes: tuple[Any, ...], start: int) -> bool:
        found = self.table.get(pid) if pid is not None else None
        if found is None or found.start_time != start or agent.name != NAME:
            return False
        self.ended.append(found.pid)
        del self.table[found.pid]
        return True


def _agent(*given: Any) -> Any:
    return given[-1]


def _reopened(running: Processes) -> Any:
    store: Any = MagicMock()
    runtime: Any = MagicMock()
    ledger: Any = MagicMock()
    store.config.return_value = SimpleNamespace(state="running")
    store.start_execution.side_effect = _agent
    placed = Placed("w0:p2", "claude", launched_at=2, profile_decision={"validation": {"pid": 22}})
    runtime.resume.return_value = placed
    initial = AgentRecord(
        NAME,
        "eng",
        "probe",
        pane_id="w0:p1",
        conversation_id="probe-conversation",
        profile="engineer",
        execution_id="probe-execution",
        generation=1,
        launched_at=1,
        runtime_target={"host_id": HIVE},
        profile_decision={"validation": {"pid": 11}},
    )
    first: Any = LocalHerdrRuntime(runtime, namespace=lambda: NAMESPACE, table=lambda: running.table).admit(
        store, SLUG, initial
    )
    if first.runtime_target.get("pid") != 11 or first.runtime_target.get("pid_start") != 1:
        return None
    running.table = {22: SimpleNamespace(pid=22, start_time=2, state="S")}
    with (
        patch.object(dead_resume, "_owns", return_value=True),
        patch.object(dead_resume, "_reason", return_value=""),
        patch.object(expert_lineage, "resumed", side_effect=_agent),
        patch.object(spawn_counts, "record"),
        patch("scripts.hive.reports.host", return_value=""),
        patch("hooks.proc.processes", side_effect=lambda: running.table),
        patch.object(process, "local_namespace", return_value=NAMESPACE),
    ):
        if not dead_resume.reopen(SLUG, store, ledger, runtime, first, 2):
            return None
    if not store.put_agent.called:
        return None
    return store.put_agent.call_args.args[1]


def follows_process() -> bool:
    running: Any = Processes()
    reopened = _reopened(running)
    current = {"host_id": HIVE, "process_namespace": NAMESPACE, "pid": 22, "pid_start": 2}
    if reopened is None or reopened.runtime_target != current:
        return False
    local = LocalHerdrRuntime(running, namespace=lambda: NAMESPACE, table=lambda: running.table)
    connection: Any = MagicMock()
    consumer: Any = Consumer(connection, HIVE, local)
    first = {**current, "pid": 11, "pid_start": 1}
    consumer.store.redis.hget.return_value = Ack("live", first, execution={"pane_id": "w0:p1"}).encode()
    order = CommandOrder("probe-reap", "reap_execution", SLUG, NAME, reopened.execution_id, reopened.generation)
    with patch("scripts.hive.reports.host", return_value=""):
        ended = consumer.reap_execution(order, reopened)
        absent = consumer.reap_execution(replace(order, id="probe-empty"), reopened)
        running.table[22] = SimpleNamespace(pid=22, start_time=3, state="S")
        reused = consumer.reap_execution(replace(order, id="probe-reused"), reopened)
    return (
        ended.status == DONE
        and ended.target == current
        and running.ended == [22]
        and absent.status == FAILED
        and "nothing ended" in absent.failure
        and reused.status == FAILED
        and 22 in running.table
    )

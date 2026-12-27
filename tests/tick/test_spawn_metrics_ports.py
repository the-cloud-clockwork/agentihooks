"""The gate log, metrics spool and process table: the dispatcher log, the tick ports and the codex admission."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.gates import log as gate_log
from scripts.swarm import dispatcher, metrics
from scripts.swarm_v2.runtime import codex
from scripts.tick.adapters.fakes import Call, FakeMetrics, FakeProcesses, fake_tools
from scripts.tick.adapters.metrics import SpoolMetrics
from scripts.tick.deadline import Deadline
from scripts.tick.ports import UndeclaredEffect

pytestmark = pytest.mark.unit

DEADLINE = Deadline(10, lambda: 0)
EXPIRED = Deadline(0, lambda: 0)


def _refuse(*args: object, **kwargs: object) -> None:
    raise AssertionError("the codex admission scanned the host process table itself")


@pytest.mark.feature("tick-spawn-metrics-processes")
def test_the_dispatcher_log_outside_a_pass_writes_the_host_gate_log_and_outbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    landed: list[tuple[str, object]] = []
    recorded: list[tuple[object, object, int]] = []
    monkeypatch.setattr(gate_log, "append", lambda slug, row: landed.append((slug, row)))
    monkeypatch.setattr(metrics, "record", lambda table, rows, now_ms: recorded.append((table, rows, now_ms)) or [])
    action = dispatcher.Action(dispatcher.CHAIN, "apply", "chain claimed", {"id": "t1"})

    assert dispatcher.log("sw", [action], 9) == []

    row = gate_log.Row(9, dispatcher.AUTHOR, "apply", dispatcher.AUTHOR, "t1", dispatcher.CHAIN, "chain claimed")
    assert landed == [("sw", row)]
    assert recorded == [(dispatcher.TABLE, [dispatcher.dispatch_row("sw", 0, action, 9)], 9)]


@pytest.mark.feature("tick-spawn-metrics-processes")
def test_the_spool_metrics_appends_each_gate_row_to_the_gate_log(monkeypatch: pytest.MonkeyPatch) -> None:
    landed: list[tuple[str, object]] = []
    monkeypatch.setattr(gate_log, "append", lambda slug, row: landed.append((slug, row)))
    spool = SpoolMetrics(cast(Any, None), {})

    assert spool.log("sw", ["a", "b"], deadline=DEADLINE) == 2
    assert landed == [("sw", "a"), ("sw", "b")]
    with pytest.raises(TimeoutError):
        spool.log("sw", ["c"], deadline=EXPIRED)
    assert landed == [("sw", "a"), ("sw", "b")]


@pytest.mark.feature("tick-spawn-metrics-processes")
def test_the_gate_log_write_needs_the_metrics_effect_and_a_rescan_needs_none() -> None:
    tools = fake_tools(frozenset())

    with pytest.raises(UndeclaredEffect):
        tools.metrics.log("sw", ["row"], deadline=DEADLINE)
    assert tools.processes.rescan(deadline=DEADLINE) is None
    calls = cast(FakeProcesses, cast(Any, tools.processes).adapter).calls
    assert [(call.operation, call.args, call.deadline) for call in calls] == [("rescan", (), DEADLINE)]
    metrics_port = FakeMetrics({"log": 1})
    declared = replace(fake_tools(), metrics=metrics_port).for_effects(frozenset({"metrics"}))
    assert declared.metrics.log("sw", ["row"], deadline=DEADLINE) == 1
    assert metrics_port.calls == [Call("log", ("sw", ("row",)), DEADLINE)]


@pytest.mark.feature("tick-spawn-metrics-processes")
def test_the_codex_legacy_admission_reads_the_table_it_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex, "processes", _refuse)
    monkeypatch.setattr(codex.process, "local_namespace", lambda: "ns")
    seen: list[object] = []

    def target(pid: object, namespace: str, table: object) -> dict[str, object]:
        seen.append((pid, namespace, table))
        raise codex.SwarmError("stop here")

    monkeypatch.setattr(codex.process, "launch_target", target)
    agent = SimpleNamespace(
        harness="codex",
        transport=codex.LEGACY_TRANSPORT,
        execution_id="",
        profile_decision={"validation": {"pid": 41}},
        pane_id="%1",
    )
    retired: list[object] = []
    runtime = SimpleNamespace(retire=retired.append)

    with pytest.raises(codex.SpawnError, match="stop here"):
        codex.admit_legacy(
            cast(Any, None), "sw", cast(Any, agent), cast(Any, runtime), cast(Any, lambda: {41: "agent"})
        )

    assert seen == [(41, "ns", {41: "agent"})]
    assert retired == [agent]

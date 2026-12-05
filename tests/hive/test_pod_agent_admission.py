from typing import Any

import pytest

from scripts.hive import admission


@pytest.fixture
def measured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.delenv("AGENTIHOOKS_HIVE_AGENT_CPU", raising=False)
    return {
        "cpus": 16,
        "load5": 0.0,
        "available_mb": 60000,
        "total_mb": 64000,
        "pod_cpus": 7.0,
        "pod_load": 0.1,
        "agents": {"claude": 8, "codex": 3},
    }


@pytest.mark.feature("hive-admission-pod-agents")
@pytest.mark.parametrize("first", [False, True])
@pytest.mark.parametrize("agents,pending,expected", [(11, 0, 0), (9, 2, 0), (8, 2, 1)])
def test_pod_cpu_counts_admitted_agents_even_when_load_is_low(
    measured: dict[str, Any], agents: int, pending: int, expected: int, first: bool
) -> None:
    measured["agents"] = {"claude": agents - 3, "codex": 3}
    found = admission.room(measured, swarm_agents=1, pending=pending, first=first)
    assert found.room == expected
    assert found.reason == admission.CPU
    assert found.detail.startswith(f"pod {agents} agents on a 7 CPU limit, 0.5 CPU per agent ")
    if not expected:
        assert admission.refusal(found).startswith(f"cpu: pod {agents} agents on a 7 CPU limit,")


@pytest.mark.feature("hive-admission-pod-agents")
@pytest.mark.parametrize("first", [False, True])
def test_measured_pod_load_still_binds_when_it_leaves_less_room(
    measured: dict[str, Any], monkeypatch: pytest.MonkeyPatch, first: bool
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_AGENT_CPU", "0.5")
    measured.update(pod_load=3.5, agents={"claude": 1})
    found = admission.room(measured, pending=1, first=first)
    assert found == admission.Room(
        3,
        admission.CPU,
        "pod load 3.50 on a 7 CPU limit, 0.5 CPU per agent set by AGENTIHOOKS_HIVE_AGENT_CPU "
        "with 1 pending launches, fits 3 more under the 80 percent line",
    )

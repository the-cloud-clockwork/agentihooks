from typing import Any

import pytest

from scripts.hive import admission

pytestmark = pytest.mark.unit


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
    }


@pytest.mark.feature("hive-admission-pod-agents")
@pytest.mark.parametrize("first", [False, True])
@pytest.mark.parametrize(
    ("agents", "pending", "expected"),
    [(11, 0, 0), (12, 0, 0), (9, 2, 0), (8, 2, 1)],
)
def test_admitted_agents_fill_the_pod_cpu_line_on_a_quiet_reading(
    measured: dict[str, Any], first: bool, agents: int, pending: int, expected: int
) -> None:
    measured["agents"] = {"claude": agents - 5, "codex": 4, "copilot": 1}
    found = admission.room(measured, pending=pending, first=first)
    assert found.room == expected
    assert found.reason == admission.CPU
    assert f"pod agents {agents} on a 7 CPU limit" in found.detail
    assert "0.5 CPU per agent" in found.detail
    if not expected:
        assert admission.refusal(found) == f"cpu: {found.detail}"


@pytest.mark.feature("hive-admission-pod-agents")
def test_measured_pod_load_still_binds_before_the_agent_count(
    measured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_AGENT_CPU", "0.5")
    measured.update(pod_load=5.2, agents={"claude": 2})
    found = admission.room(measured)
    assert found.room == 0
    assert found.reason == admission.CPU
    assert found.detail == (
        "pod load 5.20 on a 7 CPU limit, 0.5 CPU per agent set by AGENTIHOOKS_HIVE_AGENT_CPU, "
        "fits 0 more under the 80 percent line"
    )

import io
import json
from pathlib import Path

import pytest

from hooks.targets.normalizer import normalize_payload
from scripts.gates import entry, log, modes
from scripts.gates.budget import Budget


@pytest.fixture
def swarm(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setattr(modes, "swarm_gates", lambda swarm, environ: {})
    return {"AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_AGENT_NAME": "engineer@1-1", "AGENTIHOOKS_SWARM_TASK": "t1"}


def invoke(tool: str, swarm: dict[str, str], home: Path) -> int:
    payload = normalize_payload(
        {
            "hook_event_name": "PreToolUse",
            "session_id": "sid-1",
            "tool_name": tool,
            "tool_input": {"target": "scouter", "message": "continue"},
        }
    )
    return entry.main(["subagents"], io.StringIO(json.dumps(payload)), swarm, home)


@pytest.mark.feature("codex-subagent-continuations")
@pytest.mark.parametrize("tool", ["collaborationsend_message", "collaborationfollowup_task"])
def test_codex_continuation_is_normalized_and_counted(tool: str, swarm: dict[str, str], tmp_path: Path) -> None:
    arguments = {"target": "scouter", "message": "continue"}
    payload = normalize_payload({"tool_name": tool, "tool_input": arguments.copy()})
    assert payload["tool_name"] == "SendMessage"
    assert payload["tool_input"] == arguments
    assert invoke(tool, swarm, tmp_path) == 0
    budget = Budget("demo", "subagents", tmp_path)
    assert budget.spent("t1", "continuations") == 1
    assert budget.spent("t1", "launches") == 0
    rows = log.recent("demo", home=tmp_path)
    assert len(rows) == 1
    assert {key: rows[0][key] for key in ("gate", "kind", "agent", "task", "tool", "reason")} == {
        "gate": "subagents",
        "kind": "count",
        "agent": "engineer@1-1",
        "task": "t1",
        "tool": "SendMessage",
        "reason": "sub-agent continuations 1 of 8 for task t1",
    }


@pytest.mark.feature("codex-subagent-continuations")
def test_codex_continuation_tools_share_the_cap(swarm: dict[str, str], tmp_path: Path) -> None:
    tools = ("collaborationsend_message", "collaborationfollowup_task")
    assert [invoke(tools[index % 2], swarm, tmp_path) for index in range(9)] == [0] * 8 + [2]
    assert invoke("collaborationwait_agent", swarm, tmp_path) == 0
    assert invoke("collaborationspawn_agent", swarm, tmp_path) == 0
    budget = Budget("demo", "subagents", tmp_path)
    assert budget.spent("t1", "continuations") == 8
    assert budget.spent("t1", "launches") == 1
    rows = log.recent("demo", home=tmp_path)
    assert [row["kind"] for row in rows] == ["count"] * 8 + ["deny", "count"]
    assert [row["reason"] for row in rows[:8]] == [
        f"sub-agent continuations {index} of 8 for task t1" for index in range(1, 9)
    ]
    assert rows[-1]["reason"] == "sub-agent launches 1 of 8 for task t1"


@pytest.mark.feature("codex-subagent-continuations")
def test_codex_launch_mapping_preserves_reader_names(swarm: dict[str, str]) -> None:
    payload = normalize_payload(
        {"tool_name": "collaborationspawn_agent", "tool_input": {"task_name": "standards_reader"}}
    )
    assert payload["tool_name"] == "Agent"
    assert payload["tool_input"] == {"task_name": "standards_reader", "name": "standards-reader"}


@pytest.mark.feature("codex-subagent-continuations")
def test_codex_wait_does_not_spend_subagent_budget(swarm: dict[str, str], tmp_path: Path) -> None:
    assert invoke("collaborationwait_agent", swarm, tmp_path) == 0
    budget = Budget("demo", "subagents", tmp_path)
    assert budget.spent("t1", "continuations") == 0
    assert budget.spent("t1", "launches") == 0
    assert log.recent("demo", home=tmp_path) == []


@pytest.mark.feature("codex-subagent-continuations")
@pytest.mark.parametrize("target", ["claude", "copilot"])
@pytest.mark.parametrize("tool", ["collaborationsend_message", "collaborationfollowup_task"])
def test_other_targets_keep_codex_tool_names(target: str, tool: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    assert normalize_payload({"tool_name": tool, "tool_input": {"target": "scouter"}})["tool_name"] == tool


@pytest.mark.feature("codex-subagent-continuations")
@pytest.mark.parametrize(
    "tool", ["send_message", "followup_task", "collaboration.send_message", "collaboration.followup_task"]
)
def test_unobserved_codex_aliases_are_not_mapped(tool: str, swarm: dict[str, str]) -> None:
    assert normalize_payload({"tool_name": tool, "tool_input": {"target": "scouter"}})["tool_name"] == tool

from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks import config, hook_manager
from hooks.context import context_recycle as recycle
from hooks.targets import emitter

pytestmark = pytest.mark.unit


@pytest.fixture
def handoff_context(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "master@sw")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(recycle, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(recycle, "COMPACT_LIMIT", 600)
    monkeypatch.setattr(recycle, "HANDOFF_MARGIN", 50)
    monkeypatch.setattr(config, "SECRETS_MODE", "off")
    for flag in (
        "BRAIN_ENABLED",
        "BROADCAST_ENABLED",
        "ENFORCEMENT_INJECTION_ENABLED",
        "QUOTA_USAGE_INJECTION_ENABLED",
        "QUOTA_POLICY_ENABLED",
        "RETRY_BREAKER_ENABLED",
    ):
        monkeypatch.setattr(config, flag, False)
    for name in ("_operator_reminder", "_swarm_heartbeat", "_swarm_after_tool", "_inject_ledger_decision"):
        monkeypatch.setattr(hook_manager, name, Mock())
    monkeypatch.setattr(hook_manager, "_operator_question", Mock(return_value=""))
    for name in ("_inbox_blocks", "_refocus_blocks", "_wait_nudge_blocks"):
        monkeypatch.setattr(hook_manager, name, Mock(return_value=[]))
    monkeypatch.setattr(hook_manager, "_inject_after_tool", Mock())
    for name in ("pre_effect", "post_effect"):
        monkeypatch.setattr(f"hooks.context.conditions.{name}", Mock(return_value=None))
    monkeypatch.setattr("hooks.context.swarm_gates.pretool", Mock(return_value=None))
    monkeypatch.setattr("hooks.lifecycle.guard.pretool", Mock(return_value=None))
    monkeypatch.setattr("hooks.tool_memory.inject_memory", Mock())
    monkeypatch.setattr("hooks.tool_memory.record_error", Mock())
    monkeypatch.setattr(emitter, "_buffer", [])
    monkeypatch.setattr(emitter, "_forced", True)
    monkeypatch.setattr(emitter, "_plain", False)
    monkeypatch.setattr(emitter, "_hook_fields", {})
    monkeypatch.setattr(emitter, "_top_fields", {})


@pytest.mark.feature("swarm-handoff-main-thread")
@pytest.mark.parametrize("used,stage", [(600_000, "prepare"), (650_000, "recycle")])
def test_child_directive_leaves_the_parent_marker_unspent(
    handoff_context: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, used: int, stage: str
) -> None:
    monkeypatch.setattr(recycle, "_used", lambda _: used)
    assert recycle.directive("parent", agent_id="child") is None
    assert not (tmp_path / "context_usage").exists()
    text = recycle.directive("parent")
    assert text is not None
    assert "600k" in text if stage == "prepare" else "650k" in text
    assert (tmp_path / "context_usage" / f"parent.{stage}").exists()
    assert recycle.directive("parent") is None


@pytest.mark.feature("swarm-handoff-main-thread")
@pytest.mark.parametrize("route", [("claude", "PreToolUse"), ("codex", "PostToolUse")])
@pytest.mark.parametrize("threshold", [(600_000, "prepare"), (650_000, "recycle")])
def test_child_hook_preserves_the_directive_for_its_parent(
    handoff_context: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    route: tuple[str, str],
    threshold: tuple[int, str],
) -> None:
    target, event = route
    used, stage = threshold
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    monkeypatch.setattr(recycle, "_used", lambda _: used)
    payload = {"session_id": "parent", "tool_name": "Unknown", "tool_input": {}}
    handler = hook_manager.EVENT_HANDLERS[event]
    handler({**payload, "agent_id": "child"})
    emitter.flush(event)
    assert "HANDOFF" not in capsys.readouterr().out
    assert not (tmp_path / "context_usage" / f"parent.{stage}").exists()
    handler(payload)
    emitter.flush(event)
    output = capsys.readouterr().out
    assert "HANDOFF" in output
    assert "agentihooks swarm sw handoff" in output
    assert (tmp_path / "context_usage" / f"parent.{stage}").exists()
    handler(payload)
    emitter.flush(event)
    assert "HANDOFF" not in capsys.readouterr().out

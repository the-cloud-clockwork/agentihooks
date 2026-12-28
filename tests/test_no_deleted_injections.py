"""A session start, a prompt and twenty tool calls carry no text of a hook module that was deleted for only injecting."""

import importlib.util
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.unit

DELETED_TEXT = (
    "TOOL MEMORY",
    "DEPENDENCY INSTALL",
    "SEAT NOTES:",
    "Default effort:",
    "Consider using sonnet for this agent type",
    "TOKEN CONTROL ACTIVE",
    "MCP overhead",
    "Delivery requirements:",
    "LEDGER DECISION",
    "CI MANIFESTO",
    "RULES IMPORTANT!!",
    "a rule body of the project",
)
DELETED_MODULES = (
    "hooks.tool_memory",
    "hooks.context.seat_notes",
    "hooks.context.delivery_requirements",
    "hooks.context.dep_banner",
    "hooks.context.pane_guard",
    "hooks.context.thinking_policy",
    "hooks.context.compact_advisor",
    "hooks.context.ledger_decision",
    "hooks.context.amygdala_hook",
    "hooks.context.task_context",
    "hooks.context.project_memory",
    "hooks.context.project_render",
    "hooks.context.broadcast_text",
)
STORED = {"severity": "critical", "persistent": True, "ttl_seconds": 3600, "expires_at": "2999-01-01T00:00:00Z"}
CALLS = [
    ("ExitPlanMode", {"plan": "# Ship it", "planFilePath": "/plans/ship.md"}, {"plan": "# Ship it"}),
    ("Bash", {"command": "pip install requests"}, {"stdout": "", "stderr": "No matching distribution", "exitCode": 1}),
    ("Agent", {"subagent_type": "Explore", "model": "opus", "prompt": "look"}, {"content": "done"}),
    ("Bash", {"command": "npm install left-pad"}, {"stdout": "added 1 package", "stderr": "", "exitCode": 0}),
    ("Glob", {"pattern": "*.md"}, {"filenames": []}),
]


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, str]:
    """A seated Claude session whose swarm, store and background steps are replaced, so only hook text is left."""
    from hooks import config, hook_manager

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo-swarm")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@323133-4958")
    monkeypatch.setattr("scripts.swarm.store.shared_client", Mock(return_value=None))
    for flag in (
        "BRAIN_ENABLED",
        "BROADCAST_ENABLED",
        "QUOTA_POLICY_ENABLED",
        "QUOTA_USAGE_INJECTION_ENABLED",
        "RETRY_BREAKER_ENABLED",
    ):
        monkeypatch.setattr(config, flag, False)
    for step in (
        "_fresh_receipt",
        "_herdr_resume",
        "_hive_join",
        "_inject_after_tool",
        "_inject_refocus",
        "_link_codex_rollout",
        "_request_trace_flush",
        "_start_documentation_session",
        "_swarm_after_tool",
        "_swarm_heartbeat",
        "_swarm_ledger",
    ):
        monkeypatch.setattr(hook_manager, step, Mock())
    for step in ("_refocus_blocks", "_seat_inbox_blocks", "_wait_nudge_blocks"):
        monkeypatch.setattr(hook_manager, step, Mock(return_value=[]))
    monkeypatch.setattr("hooks.context.swarm_gates.pretool", Mock(return_value=None))
    monkeypatch.setattr("hooks.context.context_recycle.directive", Mock(return_value=None))
    monkeypatch.setattr("hooks.lifecycle.guard.pretool", Mock(return_value=None))
    monkeypatch.setattr("hooks.lifecycle.guard.session_event", Mock())
    monkeypatch.setattr("hooks.lifecycle.deps_kick.kick", Mock())
    monkeypatch.setattr("hooks.lifecycle.start_kicks.kick", Mock())
    monkeypatch.setattr("scripts.swarm.health.activity.record", Mock())
    servers = {f"server{n}": {"command": "true"} for n in range(50)}
    (Path.home() / ".claude.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    manifesto = tmp_path / "MANIFESTO.md"
    manifesto.write_text("# Doctrine\n", encoding="utf-8")
    monkeypatch.setenv("CI_MANIFESTO_PATH", str(manifesto))
    monkeypatch.setattr(config, "CI_MANIFESTO_RUNTIME_INJECT", True, raising=False)
    repo = tmp_path / "repo"
    (repo / ".claude/skills/demo").mkdir(parents=True)
    (repo / ".claude/rules").mkdir()
    (repo / ".claude/rules/one.md").write_text("a rule body of the project", encoding="utf-8")
    return {"session_id": "no-deleted-text", "cwd": str(repo)}


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
def test_a_start_and_twenty_tool_calls_carry_no_text_of_a_deleted_module(
    target: str, session: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from hooks.hook_manager import EVENT_HANDLERS
    from hooks.targets import emitter

    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    emitter.drain()
    EVENT_HANDLERS["SessionStart"]({**session, "hook_event_name": "SessionStart", "source": "startup"})
    EVENT_HANDLERS["SubagentStart"]({**session, "hook_event_name": "SubagentStart", "agent_id": "helper"})
    EVENT_HANDLERS["UserPromptSubmit"](
        {**session, "hook_event_name": "UserPromptSubmit", "prompt": "Implement the plan."}
    )
    for number in range(20):
        name, given, result = CALLS[number % len(CALLS)]
        call = {**session, "tool_name": name, "tool_input": given, "tool_use_id": f"call-{number}"}
        EVENT_HANDLERS["PreToolUse"]({**call, "hook_event_name": "PreToolUse"})
        EVENT_HANDLERS["PostToolUse"]({**call, "hook_event_name": "PostToolUse", "tool_response": result})

    told = capsys.readouterr().out + "\n".join(text for _, text in emitter.drain_blocks())
    assert "session_id is `no-deleted-text`" in told, "the kept start text is missing, so this run proves nothing"
    assert [text for text in DELETED_TEXT if text in told] == []


@pytest.mark.feature("hook-modules-marked")
def test_a_prompt_tells_no_emergency_signal_and_asks_no_brain_for_one(
    session: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from hooks import config
    from hooks.hook_manager import EVENT_HANDLERS
    from hooks.targets import emitter

    asked = Mock(return_value={"active": True, "title": "Disk full", "content": "the vault disk is full"})
    monkeypatch.setattr("hooks._brain_http.get", asked)
    monkeypatch.setattr("hooks._brain_http.brain_http_enabled", lambda: True)
    monkeypatch.setattr(config, "BRAIN_URL", "http://brain.example")
    monkeypatch.setattr(config, "AMYGDALA_ENABLED", True, raising=False)
    emitter.drain()

    EVENT_HANDLERS["UserPromptSubmit"]({**session, "hook_event_name": "UserPromptSubmit", "prompt": "Go on."})

    told = capsys.readouterr().out + "\n".join(text for _, text in emitter.drain_blocks())
    assert "the vault disk is full" not in told
    asked.assert_not_called()


@pytest.mark.feature("emit-through-inbox")
@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
def test_a_broadcast_an_older_install_stored_reaches_no_session(
    target: str, session: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from hooks import config
    from hooks.context import broadcast
    from hooks.hook_manager import EVENT_HANDLERS
    from hooks.targets import emitter

    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    monkeypatch.setattr(config, "BROADCAST_ENABLED", True)
    monkeypatch.setattr(broadcast, "BROADCAST_ENABLED", True, raising=False)
    stored = Path(broadcast.BROADCAST_FILE)
    stored.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {**STORED, "id": "old-fleet", "message": "fleet halt", "source": "operator", "delivered_to": []},
        {**STORED, "id": "old-ops", "message": "ops freeze", "source": "operator", "channel": "*"},
    ]
    stored.write_text(json.dumps(rows), encoding="utf-8")
    emitter.drain()
    call = {**session, "tool_name": "Glob", "tool_input": {"pattern": "*.md"}, "tool_use_id": "call-1"}

    EVENT_HANDLERS["SessionStart"]({**session, "hook_event_name": "SessionStart", "source": "startup"})
    EVENT_HANDLERS["UserPromptSubmit"]({**session, "hook_event_name": "UserPromptSubmit", "prompt": "Go on."})
    EVENT_HANDLERS["PreToolUse"]({**call, "hook_event_name": "PreToolUse"})
    EVENT_HANDLERS["PostToolUse"]({**call, "hook_event_name": "PostToolUse", "tool_response": {"filenames": []}})

    told = capsys.readouterr().out + "\n".join(text for _, text in emitter.drain_blocks())
    assert "session_id is `no-deleted-text`" in told, "the kept start text is missing, so this run proves nothing"
    assert [text for text in ("fleet halt", "ops freeze") if text in told] == []


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize("module", DELETED_MODULES)
def test_a_deleted_hook_module_is_gone(module: str) -> None:
    assert importlib.util.find_spec(module) is None


@pytest.mark.feature("emit-through-inbox")
@pytest.mark.parametrize("name", ["BROADCAST_ENABLED", "PROFILE_BROADCAST_ENABLED"])
def test_no_setting_of_the_removed_delivery_is_left(name: str) -> None:
    from hooks import config

    defaults = json.loads((Path(config.__file__).parents[1] / "profiles/_base/env.defaults.json").read_text())
    assert not hasattr(config, name)
    assert name not in defaults

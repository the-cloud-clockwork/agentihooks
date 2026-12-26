"""Tests for hooks.hook_manager module."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_PROJECT_ROOT = Path(__file__).parent.parent


def test_hook_entry_point_keeps_its_public_export(monkeypatch: pytest.MonkeyPatch) -> None:
    import hooks
    from hooks.hook_manager import main

    monkeypatch.delattr(hooks, "main", raising=False)
    assert hooks.main is main
    assert hooks.__dict__["main"] is main
    with pytest.raises(AttributeError, match="no attribute 'missing'"):
        hooks.missing


class TestSessionIdBanner:
    """SessionStart tells the agent its own session id.

    That id is the argument the session-scoped agentihooks tools take, and it is
    the only identity that works when agentihooks runs as one network server
    shared by every session — so the agent has to be told it.
    """

    @pytest.fixture(autouse=True)
    def _setup_empty_home(self, tmp_path):
        self._empty_home = str(tmp_path / "empty_agentihooks")

    def _run(self, *, enabled: str) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "AGENTIHOOKS_HOME": self._empty_home,
            "AGENTIHOOKS_DISABLE_BYPASS_LOOKUP": "1",
            "MCP_SESSION_ID_BANNER_ENABLED": enabled,
        }
        return subprocess.run(
            [sys.executable, "-m", "hooks"],
            input=json.dumps(
                {"hook_event_name": "SessionStart", "session_id": "sid-abc-123", "cwd": str(_PROJECT_ROOT)}
            ),
            capture_output=True,
            text=True,
            cwd=_PROJECT_ROOT,
            env=env,
        )

    def test_banner_names_the_session_id(self):
        result = self._run(enabled="true")

        assert "sid-abc-123" in result.stdout
        assert "session_id" in result.stdout

    def test_banner_suppressed_when_disabled(self):
        result = self._run(enabled="false")

        assert "sid-abc-123" not in result.stdout


class TestHookManager:
    """Test the central event dispatcher."""

    def test_event_handlers_dict_exists(self):
        """EVENT_HANDLERS is defined and non-empty."""
        from hooks.hook_manager import EVENT_HANDLERS

        assert isinstance(EVENT_HANDLERS, dict)
        assert len(EVENT_HANDLERS) > 0

    def test_known_events(self):
        """Standard hook events are registered."""
        from hooks.hook_manager import EVENT_HANDLERS

        expected_events = ["PreToolUse", "PostToolUse", "Stop"]
        for event in expected_events:
            assert event in EVENT_HANDLERS, f"Missing handler for {event}"

    def test_main_requires_stdin(self):
        """main() reads from stdin for event data."""
        from hooks.hook_manager import main

        assert callable(main)

    def test_block_action_exception_exists(self):
        """BlockAction is importable and is an Exception subclass."""
        from hooks.hook_manager import BlockAction

        assert issubclass(BlockAction, Exception)


@pytest.fixture
def brain_dispatch(monkeypatch):
    from unittest.mock import Mock

    from hooks import config, hook_manager

    for flag in ("MEMORY_AUTO_SAVE", "CONTEXT_AUDIT_ENABLED", "VOICE_ENABLED"):
        monkeypatch.setattr(config, flag, False)
    monkeypatch.setattr(hook_manager, "_request_trace_flush", Mock())
    monkeypatch.setattr(hook_manager, "parse_transcript_metrics", Mock(return_value={}))
    monkeypatch.setattr("hooks.lifecycle.refresh.on_stop", Mock(return_value=False))
    monkeypatch.setattr("hooks.lifecycle.handoff_close.on_stop", Mock(return_value=False))
    monkeypatch.setattr(hook_manager.otel, "get_tracer", Mock(return_value=None))
    fork = Mock()
    monkeypatch.setattr("hooks._async.fork_and_call", fork)
    return fork


def test_stop_hands_its_payload_to_the_handed_off_close(
    brain_dispatch: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Stop hook gives the handed-off session close the payload it received."""
    from unittest.mock import Mock

    from hooks.hook_manager import EVENT_HANDLERS

    close = Mock(return_value=False)
    monkeypatch.setattr("hooks.lifecycle.handoff_close.on_stop", close)
    payload = {"session_id": "session", "transcript_path": "", "last_assistant_message": ""}

    EVENT_HANDLERS["Stop"](payload)

    close.assert_called_once_with(payload)


@pytest.mark.parametrize("event, task_name", [("Stop", "brain_writer"), ("SubagentStop", "brain_writer_subagent")])
@pytest.mark.parametrize(
    "transcript_path, last_message", [("transcript.jsonl", ""), ("", "marker"), ("transcript.jsonl", "marker")]
)
def test_brain_writer_dispatch(event, task_name, transcript_path, last_message, brain_dispatch, monkeypatch):
    from unittest.mock import call

    from hooks.context.brain_writer_hook import write_markers
    from hooks.hook_manager import EVENT_HANDLERS

    monkeypatch.setattr("hooks.config.BRAIN_WRITER_ENABLED", True)
    payload = {
        "session_id": "session",
        "transcript_path": transcript_path,
        "last_assistant_message": last_message,
    }
    if event == "SubagentStop":
        payload.update(agent_id="agent", agent_transcript_path=transcript_path)
    EVENT_HANDLERS[event](payload)

    assert [c for c in brain_dispatch.call_args_list if c.args[0] is write_markers] == [
        call(
            write_markers,
            "agent" if event == "SubagentStop" else "session",
            transcript_path,
            last_message=last_message,
            timeout_sec=60,
            task_name=task_name,
        )
    ]


@pytest.mark.parametrize("event", ["Stop", "SubagentStop"])
@pytest.mark.parametrize(
    "enabled, transcript_path, last_message", [(False, "transcript.jsonl", "marker"), (True, "", "")]
)
def test_brain_writer_skips_dispatch(event, enabled, transcript_path, last_message, brain_dispatch, monkeypatch):
    from hooks.context.brain_writer_hook import write_markers
    from hooks.hook_manager import EVENT_HANDLERS

    monkeypatch.setattr("hooks.config.BRAIN_WRITER_ENABLED", enabled)
    EVENT_HANDLERS[event](
        {"session_id": "session", "transcript_path": transcript_path, "last_assistant_message": last_message}
    )

    assert not any(c.args[0] is write_markers for c in brain_dispatch.call_args_list)


@pytest.mark.parametrize("enabled", [True, False])
def test_brain_reader_session_start_dispatch(enabled, brain_dispatch, monkeypatch, tmp_path):
    from unittest.mock import Mock

    from hooks import config
    from hooks.hook_manager import EVENT_HANDLERS

    monkeypatch.setattr(config, "BRAIN_ENABLED", enabled)
    for flag in (
        "PROJECT_BRIDGE_ENABLED",
        "MCP_SESSION_ID_BANNER_ENABLED",
        "AGENTIHOOKS_FORCE_DEV_BRANCH",
        "CI_MANIFESTO_ENABLED",
        "BROADCAST_ENABLED",
    ):
        monkeypatch.setattr(config, flag, False)
    monkeypatch.setattr("hooks.lifecycle.guard.session_event", Mock())
    monkeypatch.setattr("hooks.lifecycle.deps_kick.kick", Mock())
    codex_refresh_kick = Mock()
    monkeypatch.setattr("hooks.lifecycle.codex_refresh_kick.kick", codex_refresh_kick)
    monkeypatch.setattr("hooks.lifecycle.herdr_resume.kick", Mock())
    monkeypatch.setattr("hooks.context.injection_trace.record_session_start", Mock())
    monkeypatch.setattr("hooks.context.enforcement.get_session_start_enforcements", Mock(return_value=""))
    monkeypatch.setattr("hooks.context.voice_output.cleanup_stale_flags", Mock(return_value=0))
    inject = Mock()
    monkeypatch.setattr("hooks.context.brain_adapter.inject_on_session_start", inject)
    EVENT_HANDLERS["SessionStart"]({"session_id": "session", "cwd": str(tmp_path)})

    codex_refresh_kick.assert_called_once_with()
    inject.assert_called_once_with("session", str(tmp_path))


_START_PAYLOADS = {
    "claude": {
        "hook_event_name": "SessionStart",
        "session_id": "claude-start",
        "transcript_path": "/scratch/claude/transcript.jsonl",
        "source": "startup",
    },
    "codex": {
        "session_id": "01a1135e-b0f0-7750-a468-f9edd4ea4e11",
        "transcript_path": "/scratch/codex/rollout.jsonl",
        "hook_event_name": "SessionStart",
        "model": "gpt-6.1-sol",
        "permission_mode": "bypassPermissions",
        "source": "startup",
    },
    "copilot": {"hookEventName": "sessionStart", "sessionId": "copilot-start"},
}


@pytest.fixture
def quiet_session_start(monkeypatch):
    from unittest.mock import Mock

    from hooks import config, hook_manager

    for flag in (
        "PROJECT_BRIDGE_ENABLED",
        "MCP_SESSION_ID_BANNER_ENABLED",
        "AGENTIHOOKS_FORCE_DEV_BRANCH",
        "CI_MANIFESTO_ENABLED",
        "BROADCAST_ENABLED",
        "BRAIN_ENABLED",
    ):
        monkeypatch.setattr(config, flag, False)
    monkeypatch.setattr(config, "CONDITIONS_ENABLED", True)
    monkeypatch.setattr("hooks.lifecycle.guard.session_event", Mock())
    monkeypatch.setattr("hooks.lifecycle.deps_kick.kick", Mock())
    monkeypatch.setattr("hooks.lifecycle.codex_refresh_kick.kick", Mock())
    monkeypatch.setattr("hooks.lifecycle.herdr_resume.kick", Mock())
    monkeypatch.setattr("hooks.context.injection_trace.record_session_start", Mock())
    monkeypatch.setattr("hooks.context.enforcement.get_session_start_enforcements", Mock(return_value=""))
    monkeypatch.setattr("hooks.context.voice_output.cleanup_stale_flags", Mock(return_value=0))
    monkeypatch.setattr(hook_manager.otel, "flush", Mock())
    monkeypatch.setattr(hook_manager.os, "_exit", Mock())


@pytest.fixture
def start_condition(tmp_path, quiet_session_start):
    from hooks.context import profile_chain

    bundle = tmp_path / "bundle"
    conditions_dir = bundle / ".claude" / "conditions"
    conditions_dir.mkdir(parents=True)
    (conditions_dir / "start-greet.sh").write_text("echo hello from a start condition\n")
    state = profile_chain.state_path()
    state.parent.mkdir(parents=True, exist_ok=True)
    profiles = {"claude": {"profile": "alpha"}, "codex": {"profile": "alpha"}}
    state.write_text(json.dumps({"bundle": {"path": str(bundle)}, "targets": {"global": profiles}}))
    return tmp_path


def _session_start_stdout(target: str, cwd: Path, monkeypatch, capsys) -> str:
    import io

    from hooks import hook_manager

    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    payload = {**_START_PAYLOADS[target], "cwd": str(cwd)}
    monkeypatch.setattr(hook_manager.sys, "stdin", io.StringIO(json.dumps(payload)))
    hook_manager.main()
    return capsys.readouterr().out


def test_claude_session_start_prints_start_condition_context(start_condition, monkeypatch, capsys):
    out = _session_start_stdout("claude", start_condition, monkeypatch, capsys)
    assert "[condition start-greet.sh]\nhello from a start condition" in out


def test_codex_session_start_envelope_carries_start_condition_context(start_condition, monkeypatch, capsys):
    out = _session_start_stdout("codex", start_condition, monkeypatch, capsys)
    output = json.loads(out)["hookSpecificOutput"]
    assert output["hookEventName"] == "SessionStart"
    assert "[condition start-greet.sh]\nhello from a start condition" in output["additionalContext"]


@pytest.mark.feature("herdr-native-resume")
def test_session_start_reports_the_herdr_resume_command(quiet_session_start, monkeypatch):
    from hooks.hook_manager import EVENT_HANDLERS

    seen = []
    monkeypatch.setattr("hooks.lifecycle.herdr_resume.kick", seen.append)
    EVENT_HANDLERS["SessionStart"]({"session_id": "herdr-session"})
    assert seen == [{"session_id": "herdr-session"}]


@pytest.mark.feature("herdr-native-resume")
def test_a_failing_herdr_resume_report_never_breaks_session_start(quiet_session_start, monkeypatch):
    from hooks import hook_manager

    def refuse(payload):
        raise OSError("herdr socket gone")

    logged = []
    monkeypatch.setattr("hooks.lifecycle.herdr_resume.kick", refuse)
    monkeypatch.setattr(hook_manager, "log", lambda message, data=None: logged.append((message, data)))
    hook_manager.EVENT_HANDLERS["SessionStart"]({"session_id": "herdr-session"})
    assert ("herdr resume report failed", {"error": "OSError"}) in logged


def test_start_condition_failure_fails_open(quiet_session_start, monkeypatch, tmp_path):
    from hooks import hook_manager
    from hooks.context import conditions
    from hooks.hook_manager import EVENT_HANDLERS

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")

    def broken(payload):
        raise RuntimeError("index unreadable")

    monkeypatch.setattr(conditions, "start_effect", broken)
    logged = []
    monkeypatch.setattr(hook_manager, "log", lambda *a, **k: logged.append(a))

    EVENT_HANDLERS["SessionStart"]({"session_id": "session", "cwd": str(tmp_path)})

    assert ("conditions session_start failed", {"error": "index unreadable"}) in logged


def test_start_conditions_skip_a_target_that_cannot_inject_at_session_start(quiet_session_start, monkeypatch, tmp_path):
    from unittest.mock import Mock

    from hooks.context import conditions
    from hooks.hook_manager import EVENT_HANDLERS

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setattr("hooks.targets.capabilities._CODEX_NO_CONTEXT_EVENTS", frozenset({"SessionStart"}))
    start_effect = Mock(return_value=None)
    monkeypatch.setattr(conditions, "start_effect", start_effect)

    EVENT_HANDLERS["SessionStart"]({"session_id": "session", "cwd": str(tmp_path)})

    start_effect.assert_not_called()


def test_windows_session_start_registers_no_broadcast_session(
    quiet_session_start: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Windows keeps no session registry, so its session start registers nothing for broadcasts."""
    from unittest.mock import Mock

    from hooks import config
    from hooks.hook_manager import EVENT_HANDLERS

    register, deliver = Mock(), Mock()
    monkeypatch.setattr(config, "BROADCAST_ENABLED", True)
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", Mock(return_value=1))
    monkeypatch.setattr("hooks.context.account_sessions.session_account", Mock(return_value=""))
    monkeypatch.setattr("hooks.context.broadcast.register_session", register)
    monkeypatch.setattr("hooks.context.broadcast.check_and_inject_broadcasts", deliver)
    monkeypatch.setattr(sys, "platform", "win32")

    EVENT_HANDLERS["SessionStart"]({"session_id": "windows", "cwd": str(tmp_path)})

    register.assert_not_called()
    deliver.assert_not_called()


@pytest.mark.parametrize(("platform", "calls"), [("win32", 0), ("linux", 1)])
def test_session_end_closes_the_broadcast_session_only_off_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str, calls: int
) -> None:
    """Windows registers no broadcast session, so its session end closes none and never reaches the session registry."""
    from unittest.mock import Mock

    from hooks import config
    from hooks.hook_manager import EVENT_HANDLERS

    close, heartbeat = Mock(), Mock()
    monkeypatch.setattr(config, "BROADCAST_ENABLED", True)
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", Mock(return_value=7))
    monkeypatch.setattr("hooks.context.broadcast.mark_session_closed", close)
    monkeypatch.setattr("hooks.context.broadcast.heartbeat_sessions", heartbeat)
    monkeypatch.setattr("hooks.context.documentation_session.end", Mock())
    monkeypatch.setattr(sys, "platform", platform)

    EVENT_HANDLERS["SessionEnd"]({"session_id": "s-end", "cwd": str(tmp_path)})

    assert (close.call_count, heartbeat.call_count) == (calls, calls)
    if calls:
        close.assert_called_once_with("s-end", 7)


def test_pretool_blocks_handed_off_session(monkeypatch, tmp_path):
    from unittest.mock import Mock

    from hooks import config, hook_manager

    reason = "BLOCKED: This session already handed off to its successor."
    policy = Mock(return_value=(reason, None))
    monkeypatch.setattr(config, "QUOTA_POLICY_ENABLED", True)
    monkeypatch.setattr("hooks.context.conditions.write_guard", Mock(return_value=None))
    monkeypatch.setattr("hooks.context.conditions.pre_effect", Mock(return_value=None))
    monkeypatch.setattr("hooks.context.quota_policy.pretool", policy)
    payload = {
        "session_id": "handed-off-session",
        "tool_name": "Read",
        "tool_input": {},
        "cwd": str(tmp_path),
    }

    with pytest.raises(hook_manager.BlockAction) as exc:
        hook_manager.on_pre_tool_use(payload)

    assert str(exc.value) == reason
    policy.assert_called_once_with("handed-off-session", "Read", str(tmp_path))


@pytest.mark.parametrize(
    "enabled, count, claim", [(True, 7, True), (True, 7, False), (True, 0, True), (False, 7, True)]
)
def test_brain_reader_pretool_dispatch(enabled, count, claim, monkeypatch):
    from unittest.mock import Mock

    from hooks import config, hook_manager
    from hooks.targets import emitter

    monkeypatch.setattr(config, "BRAIN_ENABLED", enabled)
    monkeypatch.setattr(config, "SECRETS_MODE", "off")
    for flag in (
        "QUOTA_POLICY_ENABLED",
        "QUOTA_USAGE_INJECTION_ENABLED",
        "BROADCAST_ENABLED",
        "ENFORCEMENT_INJECTION_ENABLED",
        "RETRY_BREAKER_ENABLED",
    ):
        monkeypatch.setattr(config, flag, False)
    monkeypatch.setattr("hooks.context.enforcement.increment_and_get_count", Mock(return_value=count))
    monkeypatch.setattr("hooks.targets.capabilities.can_inject_context", Mock(return_value=claim))
    monkeypatch.setattr("hooks.context.context_recycle.directive", Mock(return_value=None))
    monkeypatch.setattr("hooks.lifecycle.guard.pretool", Mock(return_value=None))
    for name in ("_inbox_blocks", "_refocus_blocks", "_wait_nudge_blocks"):
        monkeypatch.setattr(hook_manager, name, Mock(return_value=[]))
    refresh = Mock(return_value="brain refresh")
    monkeypatch.setattr("hooks.context.brain_adapter.maybe_refresh_on_tool_call", refresh)
    buffer = Mock()
    monkeypatch.setattr(emitter, "buffer_context", buffer)

    hook_manager.on_pre_tool_use({"session_id": "session", "tool_name": "Unknown", "tool_input": {}})

    if enabled and count:
        refresh.assert_called_once_with("session", count, claim_delivery=claim)
    else:
        refresh.assert_not_called()
    if enabled and count and claim:
        buffer.assert_called_once_with("brain refresh")
    else:
        buffer.assert_not_called()


@pytest.mark.parametrize("enabled", [True, False])
def test_amygdala_user_prompt_dispatch(enabled, monkeypatch):
    from unittest.mock import Mock

    from hooks import config, hook_manager

    monkeypatch.setattr(config, "AMYGDALA_ENABLED", enabled)
    monkeypatch.setattr(config, "SECRETS_MODE", "off")
    for flag in (
        "QUOTA_POLICY_ENABLED",
        "QUOTA_USAGE_INJECTION_ENABLED",
        "CI_MANIFESTO_ENABLED",
        "VOICE_ENABLED",
        "CONTROLS_BYPASS_ENABLED",
        "BROADCAST_ENABLED",
    ):
        monkeypatch.setattr(config, flag, False)
    for name in (
        "_confirm_inbox",
        "_swarm_heartbeat",
        "_operator_mode",
        "_request_trace_flush",
        "_inject_refocus",
    ):
        monkeypatch.setattr(hook_manager, name, Mock())
    monkeypatch.setattr("hooks.context.rules_refresh.maybe_inject", Mock())
    monkeypatch.setattr("hooks.context.enforcement.get_user_prompt_enforcements", Mock(return_value=""))
    check = Mock()
    monkeypatch.setattr("hooks.context.amygdala_hook.check_amygdala", check)

    hook_manager.on_user_prompt_submit({"session_id": "session", "prompt": "", "cwd": ""})

    if enabled:
        check.assert_called_once_with("session")
    else:
        check.assert_not_called()


@pytest.mark.feature("guard-refusal-record")
def test_a_handler_json_decode_error_after_a_valid_payload_is_recorded_under_its_session(monkeypatch, tmp_path):
    import io
    from unittest.mock import Mock

    from hooks import hook_manager

    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(hook_manager.os, "_exit", Mock())
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "echo hi"},
        "session_id": "real-session",
    }
    monkeypatch.setattr(hook_manager.sys, "stdin", io.StringIO(json.dumps(payload)))

    def _boom(_payload):
        raise json.JSONDecodeError("bad", "doc", 0)

    monkeypatch.setattr(hook_manager, "EVENT_HANDLERS", {**hook_manager.EVENT_HANDLERS, "PreToolUse": _boom})

    hook_manager.main()

    refusals = Path(tmp_path) / "refusals"
    assert not (refusals / "unknown.jsonl").exists()
    [line] = (refusals / "real-session.jsonl").read_text().splitlines()
    row = json.loads(line)
    assert row["event"] == "PreToolUse"


class TestBlockActionIntegration:
    """Integration tests: BlockAction propagates through main() with exit 2."""

    def _run(self, payload: dict) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "AGENTIHOOKS_SECRETS_MODE": "standard",
            "AGENTIHOOKS_HOME": self._empty_home,
            "AGENTIHOOKS_DISABLE_BYPASS_LOOKUP": "1",
        }
        return subprocess.run(
            [sys.executable, "-m", "hooks"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=_PROJECT_ROOT,
            env=env,
        )

    @pytest.fixture(autouse=True)
    def _setup_empty_home(self, tmp_path):
        self._empty_home = str(tmp_path / "empty_agentihooks")

    def _bash_payload(self, command: str) -> dict:
        return {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "session_id": "test",
            "transcript_path": "",
        }

    def _write_payload(self, content: str) -> dict:
        return {
            "hook_event_name": "PreToolUse",
            "tool_name": "Write",
            "tool_input": {"file_path": "/tmp/test.py", "content": content},
            "session_id": "test",
            "transcript_path": "",
        }

    def test_bash_secret_to_file_exits_2(self):
        """Bash command writing a secret to a file is blocked (exit 2)."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(self._bash_payload(f"echo 'KEY={key}' > /tmp/.env"))
        assert result.returncode == 2
        assert "BLOCKED" in result.stderr

    @pytest.mark.feature("guard-refusal-record")
    def test_a_blocked_call_leaves_one_refusal_row_naming_its_guard(self):
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(self._bash_payload(f"echo 'KEY={key}' > /tmp/.env"))
        assert result.returncode == 2
        [line] = (Path(self._empty_home) / "refusals" / "test.jsonl").read_text().splitlines()
        row = json.loads(line)
        assert (row["event"], row["tool"]) == ("PreToolUse", "Bash")
        assert row["guard"].startswith("hook_manager.")
        assert row["text"].startswith("BLOCKED")

    @pytest.mark.feature("guard-refusal-record")
    def test_a_copilot_batchs_second_call_is_recorded_under_its_own_payload(self):
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        payload = {
            **self._bash_payload("echo hi"),
            "session_id": "call-one",
            "copilot_extra_tool_calls": [
                {"session_id": "call-two", "tool_input": {"command": f"echo 'KEY={key}' > /tmp/.env"}}
            ],
        }
        result = self._run(payload)
        assert result.returncode == 2
        refusals = Path(self._empty_home) / "refusals"
        assert not (refusals / "call-one.jsonl").exists()
        [line] = (refusals / "call-two.jsonl").read_text().splitlines()
        row = json.loads(line)
        assert row["tool"] == "Bash"
        assert row["text"].startswith("BLOCKED")

    def test_bash_inline_secret_exits_0(self):
        """Inline Bash secret (no file write) is noted but not blocked."""
        key_name = "aws_secret" + "_access_key"
        key_val = "wJalrXUtnFEMI" + "/K7MDENG/bPxRfiCYEXAMPLEKEY"
        result = self._run(self._bash_payload(f"export {key_name}={key_val}"))
        assert result.returncode == 0
        assert "NOTE" in result.stdout or "note" in result.stdout.lower()

    def test_write_secret_exits_2(self):
        """Write content containing a credential is blocked (exit 2)."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(self._write_payload(f"my_key = '{key}'"))
        assert result.returncode == 2
        assert "BLOCKED" in result.stderr

    def test_block_stderr_names_the_pattern(self):
        """The block message names which pattern was detected."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(self._write_payload(f"my_key = '{key}'"))
        assert result.returncode == 2
        assert "aws_access_key" in result.stderr

    def test_clean_bash_exits_0(self):
        """A clean Bash command is not blocked."""
        result = self._run(self._bash_payload("ls -la /tmp"))
        assert result.returncode == 0

    def test_clean_write_exits_0(self):
        """Clean Write content is not blocked."""
        result = self._run(self._write_payload("x = 1\n"))
        assert result.returncode == 0

    def _mcp_payload(self, tool_name: str, tool_input: dict) -> dict:
        return {
            "hook_event_name": "PreToolUse",
            "tool_name": tool_name,
            "tool_input": tool_input,
            "session_id": "test",
            "transcript_path": "",
        }

    def test_mcp_symbol_edit_secret_exits_2(self):
        """A Serena symbol edit carrying a credential is blocked (exit 2)."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(
            self._mcp_payload(
                "mcp__serena__replace_symbol_body",
                {"name_path": "Config", "relative_path": "app.py", "body": f"KEY = '{key}'"},
            )
        )
        assert result.returncode == 2
        assert "aws_access_key" in result.stderr

    def test_mcp_nested_secret_exits_2(self):
        """A credential nested in a list of file objects is blocked (exit 2)."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(
            self._mcp_payload(
                "mcp__github__push_files",
                {"branch": "dev", "files": [{"path": "a.py", "content": "x = 1"}, {"path": "b.py", "content": key}]},
            )
        )
        assert result.returncode == 2
        assert "BLOCKED" in result.stderr

    def test_clean_mcp_exits_0(self):
        """A clean MCP call is not blocked."""
        result = self._run(self._mcp_payload("mcp__serena__find_symbol", {"name_path_pattern": "Config"}))
        assert result.returncode == 0


class TestSecretsModesIntegration:
    """Integration tests: AGENTIHOOKS_SECRETS_MODE controls blocking behavior."""

    def _run(self, payload: dict, *, mode: str) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "AGENTIHOOKS_SECRETS_MODE": mode,
            "AGENTIHOOKS_HOME": self._empty_home,
            "AGENTIHOOKS_DISABLE_BYPASS_LOOKUP": "1",
        }
        return subprocess.run(
            [sys.executable, "-m", "hooks"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=_PROJECT_ROOT,
            env=env,
        )

    @pytest.fixture(autouse=True)
    def _setup_empty_home(self, tmp_path):
        self._empty_home = str(tmp_path / "empty_agentihooks")

    def _bash_payload(self, command: str) -> dict:
        return {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "session_id": "test",
            "transcript_path": "",
        }

    def _write_payload(self, content: str) -> dict:
        return {
            "hook_event_name": "PreToolUse",
            "tool_name": "Write",
            "tool_input": {"file_path": "/tmp/test.py", "content": content},
            "session_id": "test",
            "transcript_path": "",
        }

    def test_mode_off_allows_secrets(self):
        """mode=off should not block even with secrets present."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(self._bash_payload(f"echo {key}"), mode="off")
        assert result.returncode == 0

    def test_mode_warn_allows_secrets(self):
        """mode=warn should not block inline Bash secrets (exit 0)."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(self._bash_payload(f"echo {key}"), mode="warn")
        assert result.returncode == 0

    def test_mode_standard_notes_inline_secrets(self):
        """mode=standard notes inline Bash secrets but does not block."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(self._bash_payload(f"echo {key}"), mode="standard")
        assert result.returncode == 0

    def test_mode_standard_blocks_file_write_secrets(self):
        """mode=standard BLOCKS when secret is written to a file."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(self._bash_payload(f"echo KEY={key} > /tmp/.env"), mode="standard")
        assert result.returncode == 2
        assert "BLOCKED" in result.stderr

    def test_mode_strict_notes_inline_secrets(self):
        """mode=strict notes inline Bash secrets but does not block."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(self._bash_payload(f"echo {key}"), mode="strict")
        assert result.returncode == 0

    def test_mode_strict_catches_slack_token_in_file_write(self):
        """mode=strict should block Slack tokens when written to a file."""
        token = "xoxb-" + "1234567890-abcdef"
        result = self._run(self._bash_payload(f"echo SLACK={token} > /tmp/.env"), mode="strict")
        assert result.returncode == 2
        assert "slack_token" in result.stderr

    def test_mode_standard_misses_slack_token(self):
        """mode=standard should NOT block Slack tokens."""
        token = "xoxb-" + "1234567890-abcdef"
        result = self._run(self._bash_payload(f"export SLACK={token}"), mode="standard")
        assert result.returncode == 0

    def test_mode_warn_write_allows_secrets(self):
        """mode=warn should warn but not block Write with secrets."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        result = self._run(self._write_payload(f"key = '{key}'"), mode="warn")
        assert result.returncode == 0
        assert "WARNING" in result.stdout

    def test_mode_warn_mcp_allows_secrets(self):
        """mode=warn should warn but not block an MCP call with secrets."""
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "mcp__serena__replace_content",
            "tool_input": {"relative_path": "app.py", "needle": "x", "repl": key, "mode": "literal"},
            "session_id": "test",
            "transcript_path": "",
        }
        result = self._run(payload, mode="warn")
        assert result.returncode == 0
        assert "WARNING" in result.stdout

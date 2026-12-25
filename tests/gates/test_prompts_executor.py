"""The prompt guard through the real hook executor: the package role's condition shim running the gate entry point."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SHIM = "pre-bash.rm+bash.rmdir+bash.bash+bash.sh+bash.zsh+bash.eval-prompt_guard.py"
OBSERVED = "mkdir -p {cwd}/x && cd {cwd} && rm -rf * ;"


@pytest.fixture(params=["claude", "codex"])
def hook(tmp_path, request):
    home, bundle = tmp_path / "ahome", tmp_path / "bundle"
    conditions = bundle / ".claude" / "conditions"
    conditions.mkdir(parents=True)
    home.mkdir()
    (home / "state.json").write_text(json.dumps({"bundle": {"path": str(bundle)}}))
    shim = ROOT / "profiles" / "package" / "roles" / "engineer" / ".claude" / "conditions" / SHIM
    (conditions / SHIM).write_text(shim.read_text())
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_TARGET": request.param,
        "AGENTIHOOKS_DISABLE_BYPASS_LOOKUP": "1",
        "CONDITIONS_ENABLED": "true",
        "BRAIN_ENABLED": "false",
        "BROADCAST_ENABLED": "false",
        "REDIS_URL": "redis://127.0.0.1:1/0",
        "AGENTIHOOKS_SWARM": "demo",
        "AGENTIHOOKS_AGENT_NAME": "engineer@1-1",
    }

    def run(command):
        payload = {
            "hook_event_name": "PreToolUse",
            "session_id": "sid-prompts",
            "tool_name": "Bash",
            "tool_input": {"command": command.format(cwd=tmp_path), "description": "probe"},
            "permission_mode": "bypassPermissions",
            "cwd": str(tmp_path),
        }
        return subprocess.run(
            [sys.executable, "-m", "hooks"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            env=env,
            timeout=60,
        )

    return run


def test_the_observed_command_is_denied_before_the_harness_asks(hook):
    result = hook(OBSERVED)
    assert result.returncode == 2
    assert "agentihooks scratch rm" in result.stderr


def test_a_wrapped_rm_reaches_the_gate(hook):
    result = hook("sudo rm -rf $TARGET")
    assert result.returncode == 2
    assert "known only when it runs" in result.stderr


def test_a_named_file_passes(hook):
    result = hook("rm -f {cwd}/x/notes.txt")
    assert result.returncode == 0, result.stderr
    assert "agentihooks scratch rm" not in result.stderr


@pytest.fixture
def alone(tmp_path):
    """The hook as a session with no swarm, no agent name and no condition shim runs it."""
    home = tmp_path / "ahome"
    home.mkdir()
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_TARGET": "claude",
        "AGENTIHOOKS_DISABLE_BYPASS_LOOKUP": "1",
        "CONDITIONS_ENABLED": "true",
        "BRAIN_ENABLED": "false",
        "BROADCAST_ENABLED": "false",
        "REDIS_URL": "redis://127.0.0.1:1/0",
    }
    for name in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_GATE_PROMPTS"):
        env.pop(name, None)

    def run(
        command: str, event: str = "PreToolUse", mode: str = "bypassPermissions"
    ) -> subprocess.CompletedProcess[str]:
        payload = {
            "hook_event_name": event,
            "session_id": "sid-alone",
            "tool_name": "Bash",
            "tool_input": {"command": command.format(cwd=tmp_path), "description": "probe"},
            "permission_mode": mode,
            "cwd": str(tmp_path),
        }
        return subprocess.run(
            [sys.executable, "-m", "hooks"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            env=env,
            timeout=60,
        )

    return run


@pytest.mark.feature("prompt-guard-every-session")
def test_a_session_with_no_swarm_and_no_shim_is_refused_a_removal_after_do(alone):
    result = alone('for d in a b; do rm -rf "$TMP/$d"; done')
    assert result.returncode == 2
    assert "known only when it runs" in result.stderr


@pytest.mark.feature("prompt-guard-every-session")
def test_a_session_with_no_swarm_and_no_shim_is_refused_removal_text_in_a_string(alone):
    result = alone('X=\'rm -rf "$DIR/$name"\'; echo checker "$X"')
    assert result.returncode == 2
    assert "a quoted string or heredoc in it holds the removal" in result.stderr


@pytest.mark.feature("prompt-guard-every-session")
def test_a_session_with_no_swarm_and_no_shim_runs_a_named_file(alone):
    result = alone("rm -f {cwd}/x/notes.txt")
    assert result.returncode == 0, result.stderr
    assert "nobody answers" not in result.stderr


@pytest.mark.feature("prompt-guard-every-session")
def test_a_permission_request_under_skipped_permissions_is_denied_by_the_hook(alone):
    result = alone("date", event="PermissionRequest")
    assert result.returncode == 0, result.stderr
    decision = json.loads(result.stdout)["hookSpecificOutput"]["decision"]
    assert decision["behavior"] == "deny"
    assert "nobody answers a question on its screen" in decision["message"]
    assert alone("date", event="PermissionRequest", mode="default").stdout == ""


def test_a_subagent_script_running_a_variable_command_is_denied(hook):
    result = hook("bash -e -c 'replay() {{ shift; if ! \"$@\" > /dev/null; then echo failed; fi; }}; replay bad false'")
    assert result.returncode == 2
    assert "shell -c script" in result.stderr

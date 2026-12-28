import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.feature("broadcast-delivery-file-keeps-session-registry")
def test_a_session_can_register_and_prompt_without_the_delivery_file(tmp_path: Path) -> None:
    script = """
import importlib.util
from importlib.machinery import ModuleSpec
import os
import sys
from pathlib import Path

original = importlib.util.find_spec

def without_delivery(name: str, package: str | None = None) -> ModuleSpec | None:
    return None if name == "hooks.context.broadcast_text" else original(name, package)

importlib.util.find_spec = without_delivery
from hooks.context import broadcast

assert not broadcast.HAS_TEXT
assert not hasattr(broadcast, "check_and_inject_broadcasts")
broadcast._sessions_path = lambda: Path(sys.argv[1]) / "sessions.json"
broadcast._broadcast_path = lambda: Path(sys.argv[1]) / "broadcasts.json"
broadcast.create_broadcast("standing message", severity="alert", persistent=True)
broadcast.register_session("without-text", os.getpid(), sys.argv[1], "canary", name="without-text-canary")
from hooks import hook_manager

hook_manager._prompt_broadcasts("without-text")
context = hook_manager._fit_pretool([("other", "unrelated enforcement")])
assert "unrelated enforcement" in context
broadcast.record_told("without-text", context)
print(context)
assert broadcast.get_active_sessions()["without-text"]["name"] == "without-text-canary"
print("registered without broadcast delivery")
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "registered without broadcast delivery" in result.stdout
    assert "unrelated enforcement" in result.stdout


@pytest.mark.feature("broadcast-delivery-file-keeps-session-registry")
def test_remaining_operator_broadcast_text_uses_the_delivery_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from hooks.context import broadcast, broadcast_text

    monkeypatch.setattr(broadcast, "_broadcast_path", lambda: tmp_path / "broadcasts.json")
    monkeypatch.setattr(broadcast, "_delivery_state_path", lambda: tmp_path / "delivery.json")
    monkeypatch.setattr(broadcast, "BROADCAST_ENABLED", True)
    broadcast.create_broadcast("remaining operator text", severity="info", source="operator")

    broadcast_text.check_and_inject_broadcasts("operator-session")

    assert "remaining operator text" in capsys.readouterr().out
    assert broadcast.check_and_inject_broadcasts is broadcast_text.check_and_inject_broadcasts


@pytest.mark.feature("broadcast-delivery-file-keeps-session-registry")
def test_a_stopped_subagent_closes_with_broadcast_text_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from hooks import config, hook_manager
    from hooks.context import broadcast

    monkeypatch.setattr(config, "BROADCAST_ENABLED", False)
    monkeypatch.setattr(broadcast, "BROADCAST_ENABLED", False)
    monkeypatch.setattr(broadcast, "_sessions_path", lambda: tmp_path / "sessions.json")
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", os.getpid)
    broadcast.register_session("parent-lifecycle", os.getpid(), str(tmp_path), "canary")
    payload = {"session_id": "parent-lifecycle", "agent_id": "child-lifecycle", "cwd": str(tmp_path)}

    hook_manager.on_subagent_start(payload)
    assert broadcast.session_status("child-lifecycle")["status"] == "alive"
    hook_manager.on_subagent_stop(payload)

    assert broadcast.session_status("child-lifecycle")["status"] == "closed"
    assert broadcast.session_status("parent-lifecycle")["status"] == "alive"

"""Agentihooks itself gives no session the project memory pack; the record of the session's project stays."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks import config, hook_manager
from hooks.connectors import lifecycle
from hooks.context import broadcast, enforcement, project_cache, project_sessions
from scripts.swarm_v2.keyspace import key, stamp

pytestmark = pytest.mark.unit

TITLE, PACK = "[Project memory:", "[Project memory: alpha]\na lesson"


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A repository to start in, and a brain that is on in a home that names no connector."""
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path / "home")
    monkeypatch.setattr(config, "BRAIN_ENABLED", True)
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "")
    folder = tmp_path / "alpha"
    subprocess.run(["git", "init", "--quiet", str(folder)], check=True)
    return folder


@pytest.mark.feature("memory-pack-not-injected")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_start_records_the_project_and_brings_no_pack(
    project: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    told = Mock()
    monkeypatch.setattr(lifecycle, "inject_context", told)
    for _ in ("startup", "compact"):
        lifecycle.start("new", str(project))
        broadcast.register_session("new", pid=os.getpid(), cwd=str(project), model="")
    told.assert_not_called()
    recorded = project_sessions.lookup("new")
    assert recorded is not None and recorded.project == "alpha"


@pytest.mark.feature("memory-pack-not-injected")
def test_a_pack_an_older_version_held_reaches_no_session(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    scope = project_cache.namespace()
    held = project_cache._state_dir() / f"{key(scope, 'pending', 'held')}.json"
    held.parent.mkdir(parents=True)
    held.write_text(json.dumps(stamp(scope, "pending", {"context": PACK})), encoding="utf-8")
    told = Mock()
    monkeypatch.setattr("hooks.common.inject_context", told)
    monkeypatch.setattr(enforcement, "get_posttool_enforcements", lambda *_, **__: "a kept enforcement")
    call = {"tool_name": "Bash", "tool_input": {"command": "true"}, "tool_response": {"exitCode": 0}}
    hook_manager.on_post_tool_use({"session_id": "held", "cwd": str(project), **call})
    texts = [call.args[0] for call in told.call_args_list]
    assert "a kept enforcement" in texts
    assert not [text for text in texts if TITLE in text]

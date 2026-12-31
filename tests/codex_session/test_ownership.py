from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import owned_launches


@pytest.mark.feature("owned-resource-provenance")
def test_codex_app_server_is_reserved_after_admission_before_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.codex_session import supervisor
    from scripts.hive import account_slots
    from scripts.swarm.store import AgentRecord

    home = tmp_path / "registry"
    monkeypatch.setattr(owned_launches, "state_home", lambda value=None: home if value is None else value)
    agent = AgentRecord("engineer@fixture-0001", "eng", "t1", account="default", execution_id="execution-one")
    spec = supervisor.Launch(
        "fixture", agent, str(tmp_path), str(tmp_path / "codex"), {"CODEX_HOME": str(tmp_path / "codex")}
    )
    socket = tmp_path / "app.sock"
    events: list[str] = []

    def execute(harness: str, account: str, env: dict[str, str], invoke: Any) -> Any:
        assert owned_launches.read_records(home) == []
        assert harness == "codex" and account == "default"
        assert env[account_slots.EXECUTION_ENV] == agent.execution_id
        events.append("admitted")
        return invoke({**env, "SLOT_SETTING": "retained"})

    def popen(argv: list[str], **kwargs: Any) -> Any:
        record = owned_launches.read_records(home)[0]
        assert record["kind"] == "codex-app-server" and record["identity"] is None
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert argv == [
            sys.executable,
            "-m",
            "scripts.owned_exec",
            "--no-stdio",
            "--",
            *supervisor.server_command("codex", socket, ()),
        ]
        assert kwargs["env"]["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
        assert kwargs["env"]["SLOT_SETTING"] == "retained"
        assert kwargs["env"]["CODEX_HOME"] == spec.codex_home
        assert kwargs["cwd"] == spec.cwd and kwargs["start_new_session"] is True
        assert kwargs["stdin"] == supervisor.subprocess.DEVNULL
        events.append("spawn")
        return SimpleNamespace(pid=987654)

    monkeypatch.setattr(account_slots, "execute", execute)
    assert supervisor.spawn(spec, supervisor.Deps(popen=popen), socket).pid == 987654
    assert events == ["admitted", "spawn"]


@pytest.mark.feature("owned-resource-provenance")
def test_failed_codex_ownership_ticket_creates_no_app_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.codex_session import supervisor
    from scripts.hive import account_slots
    from scripts.swarm.store import AgentRecord

    agent = AgentRecord("engineer@fixture-0001", "eng", "t1", account="default")
    spec = supervisor.Launch("fixture", agent, str(tmp_path), str(tmp_path / "codex"), {})
    spawned: list[Any] = []

    def fail(*args: Any, **kwargs: Any) -> str:
        raise OSError("launch registry unavailable")

    monkeypatch.setattr(owned_launches, "prepare_process", fail)
    monkeypatch.setattr(account_slots, "execute", lambda harness, account, env, invoke: invoke(env))
    with pytest.raises(supervisor.LaunchFailure, match="launch registry unavailable"):
        supervisor.spawn(
            spec, supervisor.Deps(popen=lambda *args, **kwargs: spawned.append(args)), tmp_path / "app.sock"
        )
    assert spawned == []


@pytest.mark.feature("owned-resource-provenance")
def test_codex_inbox_pump_reserves_its_supervisor_owner_before_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.codex_session import serve, supervisor
    from tests.codex_session.test_serve import SWARM_ENV, supervised

    home = tmp_path / "registry"
    monkeypatch.setattr(owned_launches, "state_home", lambda value=None: home if value is None else value)
    started, seen = supervised(monkeypatch, lambda: 0)
    monkeypatch.setattr(supervisor, "watch_children", lambda *args: None)

    def popen(argv: list[str], **kwargs: Any) -> Any:
        record = owned_launches.read_records(home)[0]
        assert record["kind"] == "codex-inbox" and record["identity"] is None
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert argv == [
            sys.executable,
            "-m",
            "scripts.owned_exec",
            "--no-stdio",
            "--",
            sys.executable,
            "-P",
            "-m",
            "scripts.inbox.codex",
            "sw",
            "exe-1",
        ]
        assert kwargs["env"]["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
        assert kwargs["env"]["AGENTIHOOKS_SWARM"] == SWARM_ENV["AGENTIHOOKS_SWARM"]
        return seen["pump"]

    monkeypatch.setattr(serve.subprocess, "Popen", popen)
    assert (
        serve.main(["serve", "--cwd", str(tmp_path), "--profile", "engineer", "--seat", "eng-1@sw"], dict(SWARM_ENV))
        == 0
    )
    assert seen["stopped"] == [seen["pump"], started.process]
    assert len(seen["finished"]) == 1


@pytest.mark.feature("owned-resource-provenance")
def test_failed_inbox_ticket_stops_the_server_and_finishes_its_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.codex_session import serve, supervisor
    from tests.codex_session.test_serve import SWARM_ENV, supervised

    started, seen = supervised(monkeypatch, lambda: 0)
    monkeypatch.setattr(supervisor, "watch_children", lambda *args: None)

    def fail(*args: Any, **kwargs: Any) -> str:
        raise OSError("launch registry unavailable")

    monkeypatch.setattr(owned_launches, "prepare_process", fail)
    with pytest.raises(OSError, match="launch registry unavailable"):
        serve.main(["serve", "--cwd", str(tmp_path), "--profile", "engineer", "--seat", "eng-1@sw"], dict(SWARM_ENV))
    assert seen["spawns"] == []
    assert seen["stopped"] == [started.process]
    assert len(seen["finished"]) == 1

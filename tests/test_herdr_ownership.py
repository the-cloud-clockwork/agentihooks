from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import owned_launches


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "registry"
    monkeypatch.setattr(owned_launches, "state_home", lambda value=None: home if value is None else value)
    return home


@pytest.mark.feature("owned-resource-provenance")
def test_shared_herdr_reserves_a_protected_operator_owner_and_preserves_its_filtered_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: Path
) -> None:
    from scripts import herdr_host, owned_exec

    owner = tmp_path / "operator"
    owner.mkdir()
    environ = {"HOME": str(owner), "PATH": "/usr/bin", "AGENTIHOOKS_AGENT_NAME": "fixture-agent"}
    answers = iter([False, True])
    monkeypatch.setattr(herdr_host, "server_running", lambda env: next(answers))
    monkeypatch.setattr(herdr_host, "binary", lambda: "/usr/bin/herdr")
    spawned: list[Any] = []

    def popen(argv: list[str], **kwargs: Any) -> Any:
        record = owned_launches.read_records(registry)[0]
        assert record["kind"] == "operator-session" and record["protected"] is True
        assert record["identity"] is None
        assert record["owner"] == owned_launches.directory_identity(owner, Path("/proc"))
        assert argv == [sys.executable, "-m", "scripts.owned_exec", "--no-stdio", "--", "/usr/bin/herdr", "server"]
        assert kwargs["env"]["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
        assert getattr(owned_exec, "target_environment")(kwargs["env"]) == herdr_host.server_environ(environ)
        assert kwargs["start_new_session"] is True
        assert all(kwargs[key] == subprocess.DEVNULL for key in ("stdin", "stdout", "stderr"))
        spawned.append(argv)
        return SimpleNamespace(pid=987654)

    monkeypatch.setattr(herdr_host.subprocess, "Popen", popen)
    assert herdr_host.ensure_server(environ) is True
    assert len(spawned) == 1


@pytest.mark.feature("owned-resource-provenance")
def test_dedicated_herdr_reserves_its_reconciler_before_spawn_and_keeps_the_named_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: Path
) -> None:
    from scripts import owned_exec
    from scripts.swarm_v2.herdr.hive_session import Runtime

    environ = {
        "HOME": str(tmp_path),
        "PATH": "/usr/bin",
        "AGENTIHOOKS_AGENT_NAME": "fixture-agent",
        "HERDR_PANE_ID": "caller",
    }
    runtime = Runtime("dedicated-fixture", environ)
    spawned: list[Any] = []
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 1, "", ""))

    def popen(argv: list[str], **kwargs: Any) -> Any:
        record = owned_launches.read_records(registry)[0]
        assert record["kind"] == "herdr-session" and record["protected"] is False
        assert record["identity"] is None
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert argv == [
            sys.executable,
            "-m",
            "scripts.owned_exec",
            "--no-stdio",
            "--",
            "herdr",
            "--session",
            "dedicated-fixture",
            "server",
        ]
        assert getattr(owned_exec, "target_environment")(kwargs["env"]) == {
            "HOME": str(tmp_path),
            "PATH": "/usr/bin",
            "SHELL": "/bin/bash",
        }
        assert all(kwargs[key] == subprocess.DEVNULL for key in ("stdin", "stdout", "stderr"))
        assert kwargs["start_new_session"] is True
        spawned.append(argv)
        return SimpleNamespace(pid=987654, poll=lambda: None)

    monkeypatch.setattr(subprocess, "Popen", popen)
    runtime.ensure()
    runtime.ensure()
    assert len(spawned) == 1 and len(owned_launches.read_records(registry)) == 1


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("dedicated", [False, True])
def test_an_existing_herdr_server_is_never_adopted_or_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: Path, dedicated: bool
) -> None:
    from scripts import herdr_host
    from scripts.swarm_v2.herdr.hive_session import Runtime

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: pytest.fail("must not replace an existing server"))
    if dedicated:
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, '{"running":true,"compatible":true}', ""),
        )
        Runtime("dedicated-fixture", {}).ensure()
    else:
        monkeypatch.setattr(herdr_host, "server_running", lambda env: True)
        assert herdr_host.ensure_server({}) is False
    assert owned_launches.read_records(registry) == []


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("dedicated", [False, True])
def test_failed_herdr_ticket_starts_no_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: Path, dedicated: bool
) -> None:
    from scripts import herdr_host
    from scripts.swarm_v2.herdr.hive_session import Runtime

    def fail(*args: Any, **kwargs: Any) -> str:
        raise OSError("launch registry unavailable")

    monkeypatch.setattr(owned_launches, "prepare_process", fail)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: pytest.fail("must not start an unrecorded server"))
    if dedicated:
        monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 1, "", ""))
        with pytest.raises(OSError, match="launch registry unavailable"):
            Runtime("dedicated-fixture", {}).ensure()
    else:
        monkeypatch.setattr(herdr_host, "server_running", lambda env: False)
        monkeypatch.setattr(herdr_host, "binary", lambda: "/usr/bin/herdr")
        with pytest.raises(OSError, match="launch registry unavailable"):
            herdr_host.ensure_server({"HOME": str(tmp_path)})

from __future__ import annotations

import importlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import owned_exec, owned_launches


def wrapper() -> Any:
    return importlib.import_module("scripts.owned_exec")


@pytest.mark.feature("owned-resource-provenance")
def test_external_command_reserves_its_directory_before_exec(tmp_path: Path) -> None:
    owner = tmp_path / "project"
    owner.mkdir()
    home = tmp_path / "registry"
    argv, env = wrapper().command(
        ("provider", "--stdio"),
        kind="serena-server",
        owner_directory=owner,
        home=home,
        env={"KEPT": "yes", "PYTHONPATH": "prior-source", "AGENTIHOOKS_OWNED_LAUNCH": "inherited"},
    )
    record = owned_launches.read_records(home)[0]
    assert record["identity"] is None and record["phase"] == "pending"
    assert record["owner"] == owned_launches.directory_identity(owner, Path("/proc"))
    assert argv == (sys.executable, "-m", "scripts.owned_exec", "--", "provider", "--stdio")
    assert env["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"] != "inherited"
    assert env["AGENTIHOOKS_OWNED_HOME"] == str(home)
    assert env["KEPT"] == "yes"
    assert env["PYTHONPATH"].split(os.pathsep) == [
        str(Path(owned_launches.__file__).resolve().parent.parent),
        "prior-source",
    ]
    owner.rmdir()
    assert owned_launches.read_records(home)[0]["owner"] == record["owner"]


@pytest.mark.feature("owned-resource-provenance")
def test_external_command_without_a_project_captures_the_router_process(tmp_path: Path) -> None:
    _, env = wrapper().command(("provider",), kind="serena-server", home=tmp_path)
    record = owned_launches.read_records(tmp_path)[0]
    assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
    assert env["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]


@pytest.mark.feature("owned-resource-provenance")
def test_failed_external_ticket_prevents_a_launch_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> str:
        raise OSError("registry unavailable")

    monkeypatch.setattr(owned_launches, "prepare_process", fail)
    with pytest.raises(OSError, match="registry unavailable"):
        wrapper().command(("provider",), kind="serena-server", home=tmp_path)


@pytest.mark.feature("owned-resource-provenance")
def test_wrapper_claims_before_exec_and_consumes_only_its_ticket(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api = wrapper()
    events: list[Any] = []

    def claim(**kwargs: Any) -> tuple[str, Path]:
        events.append(("claim", kwargs))
        os.environ.pop("AGENTIHOOKS_OWNED_LAUNCH")
        os.environ.pop("AGENTIHOOKS_OWNED_HOME")
        return "ticket", tmp_path

    def execute(program: str, args: list[str], env: dict[str, str]) -> None:
        events.append(("exec", program, args, "AGENTIHOOKS_OWNED_LAUNCH" in env, "AGENTIHOOKS_OWNED_HOME" in env))

    monkeypatch.setenv("AGENTIHOOKS_OWNED_LAUNCH", "ticket")
    monkeypatch.setenv("AGENTIHOOKS_OWNED_HOME", str(tmp_path))
    monkeypatch.setattr(owned_launches, "claim_environment", claim)
    monkeypatch.setattr(api.os, "execvpe", execute)
    api.main(["--", "provider", "--stdio"])
    assert events == [
        ("claim", {"stdio": True, "exec_digest": api.command_digest(["provider", "--stdio"], True)}),
        ("exec", "provider", ["provider", "--stdio"], False, False),
    ]


@pytest.mark.feature("owned-resource-provenance")
def test_wrapper_without_a_ticket_never_executes(monkeypatch: pytest.MonkeyPatch) -> None:
    api = wrapper()
    executed: list[str] = []
    monkeypatch.setattr(owned_launches, "claim_environment", lambda **kwargs: None)
    monkeypatch.setattr(api.os, "execvpe", lambda *args: executed.append("exec"))
    with pytest.raises(ValueError, match="ticket"):
        api.main(["--", "provider"])
    assert executed == []


@pytest.mark.feature("owned-resource-provenance")
def test_non_stdio_wrapper_never_claims_stdio_client_authority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = wrapper()
    argv, env = api.command(("codex", "app-server"), kind="codex-app-server", home=tmp_path, stdio=False)
    assert argv == (sys.executable, "-m", "scripts.owned_exec", "--no-stdio", "--", "codex", "app-server")
    assert env["AGENTIHOOKS_OWNED_LAUNCH"] == owned_launches.read_records(tmp_path)[0]["id"]
    events: list[Any] = []
    monkeypatch.setattr(
        owned_launches, "claim_environment", lambda **kwargs: events.append(kwargs) or ("ticket", tmp_path)
    )
    monkeypatch.setattr(api.os, "execvpe", lambda program, args, child_env: events.append(args))
    api.main(["--no-stdio", "--", "codex", "app-server"])
    assert events == [
        {"stdio": False, "exec_digest": api.command_digest(["codex", "app-server"], False)},
        ["codex", "app-server"],
    ]


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("prior", [None, "", "prior-source"])
def test_exec_restores_the_original_target_pythonpath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prior: str | None
) -> None:
    api = wrapper()
    original = {"KEPT": "yes"}
    if prior is not None:
        original["PYTHONPATH"] = prior
    argv, env = api.command(("provider",), kind="serena-server", home=tmp_path, env=original, stdio=False)
    executed: list[dict[str, str]] = []
    with monkeypatch.context() as scoped:
        scoped.setattr(api.os, "environ", env)
        scoped.setattr(api.os, "execvpe", lambda program, args, child_env: executed.append(child_env))
        api.main(list(argv[3:]))
    assert executed == [original | {"AGENTIHOOKS_OWNED_REGISTRY_HOME": str(tmp_path)}]


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("saved", ["[]", "12", "invalid-json"])
def test_invalid_target_pythonpath_metadata_refuses_execution(saved: str) -> None:
    target_environment = getattr(wrapper(), "target_environment")
    with pytest.raises(ValueError):
        target_environment({"AGENTIHOOKS_OWNED_PYTHONPATH": saved})


@pytest.mark.feature("owned-resource-provenance")
def test_target_environment_removes_only_wrapper_metadata() -> None:
    target_environment = getattr(wrapper(), "target_environment")
    incoming = {
        "PYTHONPATH": "wrapper-source",
        "AGENTIHOOKS_OWNED_PYTHONPATH": '"original-source"',
        "AGENTIHOOKS_OWNED_LAUNCH": "ticket",
        "AGENTIHOOKS_OWNED_HOME": "/registry",
        "AGENTIHOOKS_MCP_DETACHED_STATE": "/retained-state",
    }
    assert target_environment(incoming) == {
        "PYTHONPATH": "original-source",
        "AGENTIHOOKS_MCP_DETACHED_STATE": "/retained-state",
    }
    assert incoming["PYTHONPATH"] == "wrapper-source"


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipe gate integration")
def test_piped_child_is_claimed_before_target_execution_without_a_python_bootstrap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker = tmp_path / "ran"
    calls = []
    claimed = owned_exec.owned_launches.claim_process

    def claim(record_id: str, pid: int, *, home: Path, exec_digest: str) -> None:
        time.sleep(0.1)
        assert not marker.exists()
        claimed(record_id, pid, home=home, exec_digest=exec_digest)
        calls.append((record_id, pid, home, exec_digest))

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the synchronous child must not start a Python bootstrap")

    monkeypatch.setattr(owned_exec.owned_launches, "claim_process", claim)
    monkeypatch.setattr(owned_exec, "command", wrapped)
    process = owned_exec.piped(
        [
            sys.executable,
            "-c",
            "import pathlib,sys; pathlib.Path(sys.argv[1]).touch(); sys.stdout.write(sys.stdin.read())",
            str(marker),
        ],
        kind="bounded-child",
        env=dict(os.environ),
        cwd=str(tmp_path),
    )
    stdout, stderr = process.communicate("first line\nsecond line\n", timeout=10)
    assert process.returncode == 0
    assert stdout == "first line\nsecond line\n"
    assert stderr == ""
    assert marker.exists()
    assert len(calls) == 1
    assert calls[0][1] == process.pid
    record = json.loads(owned_exec.owned_launches.record_path(calls[0][2], calls[0][0]).read_text())
    assert record["phase"] == "running"
    assert record["identity"]["pid"] == process.pid
    assert record["owner"]["pid"] == os.getpid()
    assert record["exec_digest"] == calls[0][3]


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipe gate integration")
def test_failed_piped_claim_reaps_the_child_without_executing_the_target(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker = tmp_path / "ran"
    children = []
    popen = subprocess.Popen

    def started(*args: Any, **kwargs: Any) -> Any:
        process = popen(*args, **kwargs)
        children.append(process)
        return process

    def claim(record_id: str, pid: int, *, home: Path, exec_digest: str) -> None:
        time.sleep(0.1)
        assert not marker.exists()
        assert len(exec_digest) == 64
        raise ValueError("claim unavailable")

    monkeypatch.setattr(subprocess, "Popen", started)
    monkeypatch.setattr(owned_exec.owned_launches, "claim_process", claim)
    with pytest.raises(ValueError, match="claim unavailable"):
        owned_exec.piped(
            [sys.executable, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()", str(marker)],
            kind="bounded-child",
            env=dict(os.environ),
            cwd=str(tmp_path),
        )
    assert not marker.exists()
    assert len(children) == 1
    assert children[0].poll() is not None


@pytest.mark.feature("condition-helper-claim-before-exec")
@pytest.mark.parametrize("platform,failed", [("posix", False), ("posix", True), ("nt", False)])
def test_piped_launch_claims_before_releasing_input_or_keeps_the_portable_wrapper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str, failed: bool
) -> None:
    events = []
    process = SimpleNamespace(pid=123, stdin=io.StringIO(), returncode=None)
    process.kill = lambda: events.append("kill")
    process.communicate = lambda: events.append("reap")

    def reserve(*args: Any, **kwargs: Any) -> str:
        assert kwargs["exec_digest"] == owned_exec.command_digest(["program"], False)
        events.append("reserve")
        return "ticket"

    def claim(record_id: str, pid: int, *, home: Path, exec_digest: str) -> None:
        assert (record_id, pid, home) == ("ticket", process.pid, tmp_path)
        assert exec_digest == owned_exec.command_digest(["program"], False)
        assert process.stdin.getvalue() == ""
        events.append("claim")
        if failed:
            raise ValueError("claim unavailable")

    def command(argv: Any, **kwargs: Any) -> Any:
        events.append("portable")
        assert kwargs["stdio"] is False
        return ("portable-wrapper",), {"KEPT": "value"}

    def start(argv: Any, **kwargs: Any) -> Any:
        if platform == "posix":
            assert events == ["reserve"]
            assert argv[0] == "/bin/sh"
            assert kwargs["env"]["AGENTIHOOKS_OWNED_REGISTRY_HOME"] == str(tmp_path)
            assert "AGENTIHOOKS_OWNED_LAUNCH" not in kwargs["env"]
            assert "AGENTIHOOKS_OWNED_HOME" not in kwargs["env"]
        else:
            assert argv == ("portable-wrapper",)
            assert kwargs["env"] == {"KEPT": "value"}
        events.append("spawn")
        return process

    monkeypatch.setattr(owned_exec, "os", SimpleNamespace(name=platform, getpid=lambda: 456))
    monkeypatch.setattr(owned_launches, "state_home", lambda: tmp_path)
    monkeypatch.setattr(owned_launches, "prepare_process", reserve)
    monkeypatch.setattr(owned_launches, "claim_process", claim)
    monkeypatch.setattr(owned_exec, "command", command)
    monkeypatch.setattr(subprocess, "Popen", start)
    env = {"AGENTIHOOKS_OWNED_LAUNCH": "inherited", "AGENTIHOOKS_OWNED_HOME": str(tmp_path)}
    if failed:
        with pytest.raises(ValueError, match="claim unavailable"):
            owned_exec.piped(["program"], kind="bounded-child", env=env)
        assert events == ["reserve", "spawn", "claim", "kill", "reap"]
        assert process.stdin.getvalue() == ""
    else:
        assert owned_exec.piped(["program"], kind="bounded-child", env=env) is process
        assert events == (["reserve", "spawn", "claim"] if platform == "posix" else ["portable", "spawn"])
        assert process.stdin.getvalue() == ("ready\n" if platform == "posix" else "")

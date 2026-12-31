from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import owned_exec, owned_launches


@pytest.mark.feature("owned-resource-provenance")
def test_owned_proof_runner_reserves_before_spawn_and_preserves_group_cleanup_output_and_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_template_resources as runner

    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    command = [sys.executable, "-c", "pass"]
    environment = {"HOME": str(tmp_path / "private"), "PROOF_MARKER": "kept", "PYTHONPATH": "prior"}
    events = []
    process = Mock(pid=99999999)
    process.wait.side_effect = lambda **kwargs: events.append("reaped") or 0

    def spawn(argv: Sequence[str], **kwargs: Any) -> Mock:
        [record] = owned_launches.read_records(registry)
        assert record["kind"] == "bounded-child" and record["identity"] is None
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert tuple(argv) == (sys.executable, "-m", "scripts.owned_exec", "--no-stdio", "--", *command)
        assert kwargs["env"]["AGENTIHOOKS_OWNED_HOME"] == str(registry)
        assert kwargs["env"]["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
        assert owned_exec.target_environment(kwargs["env"]) == environment
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["cwd"] == runner.ROOT and kwargs["start_new_session"] is True
        kwargs["stdout"].write(b"proof output")
        kwargs["stderr"].write(b"proof error")
        events.append("spawned")
        return process

    end = Mock(side_effect=lambda *args: events.append("group ended") or True)
    monkeypatch.setattr(runner.subprocess, "Popen", spawn)
    monkeypatch.setattr(runner.os, "waitid", lambda *args: object())
    monkeypatch.setattr(runner, "_end_group", end)
    done = runner._owned_run(command, environment)
    assert events == ["spawned", "group ended", "reaped"]
    assert end.call_args.args[0] == process.pid and end.call_args.args[2] == "proof runner ended"
    assert done.args == command and done.returncode == 0
    assert done.stdout == b"proof output" and done.stderr == b"proof error"


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("error_type", [OSError, ValueError])
def test_failed_proof_ticket_starts_no_runner_or_group_cleanup(
    error_type: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_template_resources as runner

    monkeypatch.setattr(owned_launches, "prepare_process", Mock(side_effect=error_type("registry unavailable")))
    process = Mock(pid=99999999)
    process.wait.return_value = 0
    spawn, end = Mock(return_value=process), Mock(return_value=True)
    monkeypatch.setattr(runner.subprocess, "Popen", spawn)
    monkeypatch.setattr(runner.os, "waitid", lambda *args: object())
    monkeypatch.setattr(runner, "_end_group", end)
    with pytest.raises(error_type, match="registry unavailable"):
        runner._owned_run([sys.executable, "-c", "pass"], {})
    spawn.assert_not_called()
    end.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("owned", [False, True])
def test_fresh_probe_environment_retains_the_selected_registry_even_on_the_direct_run_path(
    owned: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_template_resources as runner

    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    seen = []

    def direct(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(command, 0, b"", b"")

    def bounded(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
        seen.append(env)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(runner.tool_deps, "command_python", lambda: None)
    monkeypatch.setattr(runner.subprocess, "run", direct)
    monkeypatch.setattr(runner, "_owned_run", bounded)
    assert runner.run("harmless.proof", owned=owned) is True
    [environment] = seen
    assert environment["AGENTIHOOKS_OWNED_REGISTRY_HOME"] == str(registry)
    assert environment["HOME"] == environment["AGENTIHOOKS_HOME"]
    assert environment["HOME"] != str(registry)
    assert "GH_CONFIG_DIR" in environment
    assert owned_launches.read_records(registry) == []


@pytest.mark.feature("owned-resource-provenance")
def test_real_owned_proof_runner_claims_before_its_payload_and_keeps_raw_client_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_template_resources as runner

    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setattr(runner, "SECONDS", 30)
    code = (
        "import json, os\n"
        "print(json.dumps({'pid': os.getpid(), 'registry': os.environ.get('AGENTIHOOKS_OWNED_REGISTRY_HOME'), "
        "'launch': os.environ.get('AGENTIHOOKS_OWNED_LAUNCH'), 'home': os.environ.get('AGENTIHOOKS_OWNED_HOME')}))\n"
    )
    command = [sys.executable, "-c", code]
    done = runner._owned_run(command, dict(os.environ))
    assert done.returncode == 0 and done.args == command
    observed = json.loads(done.stdout)
    [record] = owned_launches.read_records(registry)
    assert record["identity"]["pid"] == observed["pid"]
    assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
    assert record["phase"] == "running" and "client_mode" not in record
    assert observed["registry"] == str(registry)
    assert observed["launch"] is None and observed["home"] is None

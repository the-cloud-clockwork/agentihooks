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


def default_viewer(entrypoint: str, command: list[str], monkeypatch: pytest.MonkeyPatch) -> int:
    from scripts.codex_session import attach

    monkeypatch.setattr(attach, "server_ended", lambda _: False)
    if entrypoint == "watched":
        return attach.watched(command, lambda: None, sleep=lambda _: None)
    monkeypatch.setattr(attach, "attach", lambda current, run, *args, **kwargs: run(command))
    return attach.main(["--slug", "proof", "--agent", "viewer"], read=lambda: None)


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("entrypoint", ["watched", "main"])
def test_default_attach_paths_reserve_the_waiting_cli_before_spawn_without_changing_terminal_settings(
    entrypoint: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setenv("VIEWER_CHILD_MARKER", "kept")
    command = [sys.executable, "-c", "pass"]
    process = Mock()
    process.poll.return_value = process.wait.return_value = 0
    calls = []

    def spawn(argv: Sequence[str], **kwargs: Any) -> Mock:
        [record] = owned_launches.read_records(registry)
        assert record["kind"] == "codex-attach" and record["identity"] is None
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert tuple(argv) == (sys.executable, "-m", "scripts.owned_exec", "--no-stdio", "--", *command)
        assert set(kwargs) == {"env"}
        assert kwargs["env"]["AGENTIHOOKS_OWNED_HOME"] == str(registry)
        assert kwargs["env"]["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
        assert owned_exec.target_environment(kwargs["env"])["VIEWER_CHILD_MARKER"] == "kept"
        calls.append(tuple(argv))
        return process

    monkeypatch.setattr(subprocess, "Popen", spawn)
    assert default_viewer(entrypoint, command, monkeypatch) == 0
    assert len(calls) == 1


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("entrypoint", ["watched", "main"])
@pytest.mark.parametrize("error_type", [OSError, ValueError])
def test_default_attach_ticket_failure_starts_no_viewer(
    entrypoint: str, error_type: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(owned_launches, "prepare_process", Mock(side_effect=error_type("registry unavailable")))
    process = Mock()
    process.poll.return_value = process.wait.return_value = 0
    spawn = Mock(return_value=process)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    with pytest.raises(error_type, match="registry unavailable"):
        default_viewer(entrypoint, [sys.executable, "-c", "pass"], monkeypatch)
    spawn.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("entrypoint", ["watched", "main"])
def test_injected_attach_runners_and_process_constructors_keep_their_original_interface(
    entrypoint: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.codex_session import attach

    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    command = ["injected-viewer"]
    if entrypoint == "watched":
        process = Mock()
        process.poll.return_value = process.wait.return_value = 0
        custom = Mock(return_value=process)
        assert attach.watched(command, lambda: None, popen=custom, sleep=lambda _: None) == 0
    else:
        custom = Mock(return_value=0)
        monkeypatch.setattr(attach, "attach", lambda current, run, *args, **kwargs: run(command))
        assert attach.main(["--slug", "proof", "--agent", "viewer"], read=lambda: None, run=custom) == 0
    custom.assert_called_once_with(command)
    assert owned_launches.read_records(registry) == []


@pytest.mark.feature("owned-resource-provenance")
def test_real_attach_spawn_claims_before_the_viewer_payload_and_consumes_only_launch_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.codex_session import attach

    registry, output = tmp_path / "registry", tmp_path / "viewer.json"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    code = (
        "import json, os, sys\nfrom pathlib import Path\n"
        "Path(sys.argv[1]).write_text(json.dumps({'pid': os.getpid(), "
        "'registry': os.environ.get('AGENTIHOOKS_OWNED_REGISTRY_HOME'), "
        "'launch': os.environ.get('AGENTIHOOKS_OWNED_LAUNCH'), "
        "'home': os.environ.get('AGENTIHOOKS_OWNED_HOME')}))\n"
    )
    viewer = attach.spawn_viewer([sys.executable, "-c", code, str(output)])
    try:
        assert viewer.wait(timeout=30) == 0
        observed = json.loads(output.read_text())
        [record] = owned_launches.read_records(registry)
        assert record["identity"]["pid"] == observed["pid"]
        assert record["identity"]["start_time"] > 0
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert record["phase"] == "running" and "client_mode" not in record
        assert observed["registry"] == str(registry)
        assert observed["launch"] is None and observed["home"] is None
    finally:
        if viewer.poll() is None:
            viewer.kill()
        viewer.wait(timeout=10)

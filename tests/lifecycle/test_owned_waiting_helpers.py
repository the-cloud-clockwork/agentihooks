from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import Mock, call

import pytest

from scripts import owned_exec, owned_launches


def invoke(name: str, folder: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from hooks.context import conditions
    from hooks.filters.finders import scripts
    from hooks.lifecycle import codex_refresh_kick, deps_kick

    if name == "condition":
        monkeypatch.setattr(conditions, "_command", lambda _: [sys.executable, str(folder / "condition.py")])
        monkeypatch.setattr(conditions, "_env", lambda *_: {"OWNED_HELPER_SENTINEL": "keep", "PYTHONPATH": "prior"})
        return conditions.execute({"file": "condition.py"}, "pre", {"cwd": str(folder), "value": "payload"}, 30)
    if name == "finder":
        return scripts.run("probe", {"probe": folder / "finder.py"}, "text", "path", "Read")
    monkeypatch.setattr(deps_kick.shutil, "which", lambda _: "/usr/bin/agentihooks")
    if name == "refresh":
        monkeypatch.setattr(codex_refresh_kick, "refresh_authority", lambda _: True)
        monkeypatch.setattr(codex_refresh_kick, "_due", lambda *_: True)
        return codex_refresh_kick.kick(folder, {})
    return deps_kick.kick(folder)


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("name", ["condition", "finder", "refresh", "dependency"])
def test_waiting_helpers_reserve_the_exact_caller_before_spawn_and_preserve_process_settings(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.lifecycle import deps_kick

    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setenv("OWNED_HELPER_SENTINEL", "keep")
    killed = Mock()
    monkeypatch.setattr(os, "killpg", killed)
    process = Mock(pid=99999999, returncode=0)
    process.communicate.return_value = ("[]", "condition-stderr")
    targets = {
        "condition": (sys.executable, str(tmp_path / "condition.py")),
        "finder": (sys.executable, str(tmp_path / "finder.py")),
        "refresh": ("/usr/bin/agentihooks", "codex", "refresh"),
        "dependency": ("/usr/bin/agentihooks", "deps", "ensure", "--quiet"),
    }
    native_gate = name == "condition" and os.name == "posix"
    claimed = Mock(wraps=owned_launches.claim_process)
    monkeypatch.setattr(owned_launches, "claim_process", claimed)
    events: list[str] = []

    def release(value: str) -> None:
        [record] = owned_launches.read_records(registry)
        claimed.assert_called_once_with(
            record["id"], process.pid, home=registry, exec_digest=owned_exec.command_digest(targets[name], False)
        )
        assert record["phase"] == "running"
        assert value == "ready\n"
        events.append("release")

    process.stdin.write.side_effect = release
    process.stdin.flush.side_effect = lambda: events.append("flush")

    def spawn(argv: Sequence[str], **kwargs: Any) -> Mock:
        [record] = owned_launches.read_records(registry)
        assert record["kind"] == "bounded-child" and record["identity"] is None
        owner = record["owner"]["launcher"] if name == "refresh" else record["owner"]
        assert owner == owned_launches.identity(os.getpid(), Path("/proc"))
        assert (record["owner"].get("kind") == "execution") is (name == "refresh")
        if native_gate:
            assert tuple(argv[:2]) == ("/bin/sh", "-c")
            assert argv[3] == "--" and tuple(argv[4:]) == targets[name]
            assert record["exec_digest"] == owned_exec.command_digest(targets[name], False)
            assert "AGENTIHOOKS_OWNED_HOME" not in kwargs["env"]
            assert "AGENTIHOOKS_OWNED_LAUNCH" not in kwargs["env"]
            assert kwargs["env"]["AGENTIHOOKS_OWNED_REGISTRY_HOME"] == str(registry)
            claimed.assert_not_called()
            assert events == []
        else:
            assert tuple(argv[:5]) == (sys.executable, "-m", "scripts.owned_exec", "--no-stdio", "--")
            assert tuple(argv[5:]) == targets[name]
            assert kwargs["env"]["AGENTIHOOKS_OWNED_HOME"] == str(registry)
            assert kwargs["env"]["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
        target = owned_exec.target_environment(kwargs["env"])
        assert target["OWNED_HELPER_SENTINEL"] == "keep"
        assert kwargs["start_new_session"] is True
        stream = subprocess.PIPE if name in {"condition", "finder"} else subprocess.DEVNULL
        assert all(kwargs[key] == stream for key in ("stdin", "stdout", "stderr"))
        if name == "condition":
            expected = {"OWNED_HELPER_SENTINEL": "keep", "PYTHONPATH": "prior"}
            if native_gate:
                expected["AGENTIHOOKS_OWNED_REGISTRY_HOME"] = str(registry)
            assert target == expected
            assert kwargs["cwd"] == str(tmp_path)
            assert kwargs["text"] is True and kwargs["errors"] == "replace"
        elif name == "finder":
            assert kwargs["text"] is True and "cwd" not in kwargs
        return process

    monkeypatch.setattr(subprocess, "Popen", spawn)
    result = invoke(name, tmp_path, monkeypatch)
    if native_gate:
        assert events == ["release", "flush"]
    else:
        assert events == []
        claimed.assert_not_called()
    if name in {"refresh", "dependency"}:
        assert result is True
        waits = [call(timeout=1.0)] if name == "refresh" else [call(timeout=deps_kick.WAIT_SECONDS), call()]
        assert process.wait.call_args_list == waits
        killed.assert_called_once_with(process.pid, signal.SIGKILL)
    else:
        killed.assert_not_called()
        process.communicate.assert_called_once()
        if name == "condition":
            assert result == {"returncode": 0, "stdout": "[]", "stderr": "condition-stderr"}
            args, kwargs = process.communicate.call_args
            assert json.loads(args[0]) == {"cwd": str(tmp_path), "value": "payload"}
            assert kwargs["timeout"] == 30
        else:
            assert result == []


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("name", ["condition", "finder", "refresh", "dependency"])
@pytest.mark.parametrize("error_type", [OSError, ValueError])
def test_waiting_helper_ticket_failure_starts_no_child_and_keeps_its_failure_contract(
    name: str, error_type: type[Exception], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.lifecycle import codex_refresh_kick

    for reserve in ("prepare_process", "prepare_job"):
        monkeypatch.setattr(owned_launches, reserve, Mock(side_effect=error_type("registry unavailable")))
    process = Mock(pid=99999999, returncode=0)
    process.communicate.return_value = ("[]", "")
    spawn = Mock(return_value=process)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(os, "killpg", Mock())
    if name == "dependency":
        with pytest.raises(error_type, match="registry unavailable"):
            invoke(name, tmp_path, monkeypatch)
    else:
        result = invoke(name, tmp_path, monkeypatch)
        if name == "condition":
            assert result == {"error": "registry unavailable"}
        elif name == "finder":
            assert result == []
        else:
            assert result is False
            assert not (tmp_path / codex_refresh_kick.STAMP).exists()
    spawn.assert_not_called()


@pytest.mark.feature("codex-renewal-never-cut")
def test_a_command_with_a_time_limit_is_owned_by_its_deadline_and_bound_to_its_program(tmp_path: Path) -> None:
    argv = ["program", "argument"]
    _, environment = owned_exec.command(argv, kind="bounded-child", home=tmp_path, stdio=False, seconds=90)
    [record] = owned_launches.read_records(tmp_path)
    assert record["id"] == environment["AGENTIHOOKS_OWNED_LAUNCH"]
    assert record["exec_digest"] == owned_exec.command_digest(argv, False)
    assert record["owner"]["kind"] == "execution"
    uptime = float(Path("/proc/uptime").read_text().split()[0])
    assert uptime + 60 < record["owner"]["deadline"] <= uptime + 90


def test_a_command_with_a_folder_and_a_time_limit_is_refused_without_a_record(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="exactly one owner"):
        owned_exec.command(["program"], kind="bounded-child", owner_directory=tmp_path, home=tmp_path, seconds=90)
    assert owned_launches.read_records(tmp_path) == []


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("name", ["condition", "finder"])
def test_real_waited_helper_claims_before_its_payload_and_keeps_stdin_and_cwd(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import config
    from hooks.context import conditions
    from hooks.filters.finders import scripts

    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setattr(config, "CONDITIONS_TIMEOUT_SEC", 30)
    script = tmp_path / "probe.py"
    script.write_text(
        "import json, os, pathlib, sys\n"
        "payload = json.load(sys.stdin)\n"
        f"rows = [json.loads(p.read_text()) for p in pathlib.Path({str(registry)!r}).glob('owned-launches/*.json')]\n"
        "print(json.dumps({'pid': os.getpid(), 'cwd': os.getcwd(), 'payload': payload, 'records': rows}))\n"
    )
    if name == "condition":
        entry = {"file": "probe.py", "path": str(script), "ext": ".py", "source": "proof"}
        payload = {"cwd": str(tmp_path), "value": "payload"}
        result = conditions.execute(entry, "pre", payload, 30)
        assert result["returncode"] == 0
        observed = json.loads(result["stdout"])
        assert observed["cwd"] == str(tmp_path) and observed["payload"] == payload
    else:
        observed = scripts._execute(script, "text", "path", "Read")
        assert isinstance(observed, dict)
        assert observed["payload"] == {"text": "text", "path": "path", "tool": "Read"}
    [record] = observed["records"]
    assert record["identity"]["pid"] == observed["pid"]
    assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
    assert record["phase"] == "running" and "client_mode" not in record

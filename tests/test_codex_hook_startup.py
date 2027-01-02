import json
import os
import shlex
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from scripts.targets import codex_target

pytestmark = [pytest.mark.unit, pytest.mark.feature("codex-pretool-hook-startup-refuses")]


@pytest.fixture
def wrapper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    root = tmp_path / "hook folder"
    root.mkdir()
    monkeypatch.setattr(codex_target._install_module(), "AGENTIHOOKS_ROOT", root)
    monkeypatch.setattr(codex_target, "WINDOWS", False)
    python = tmp_path / "hook python"
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -S "$@"\n')
    python.chmod(0o755)
    script = tmp_path / "wrapper.sh"
    script.write_text(codex_target.wrapper_text({"STARTUP_PROBE": "kept"}, str(python)))
    script.chmod(0o755)
    return script, root, python


def _package(root: Path, body: str = "print('{}')\n") -> None:
    package = root / "hooks"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text("")
    (package / "__main__.py").write_text(body)


def _run(script: Path, event: str = "PreToolUse") -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    return subprocess.run(
        [str(script), event],
        input=json.dumps({"hook_event_name": event, "tool_name": "Bash"}),
        text=True,
        capture_output=True,
        timeout=15,
        env=env,
    )


@pytest.mark.parametrize("missing", ["folder", "python", "package"])
@pytest.mark.feature("codex-pretool-hook-startup-refuses")
def test_pretool_startup_failure_names_the_cause_and_refuses(wrapper: tuple[Path, Path, Path], missing: str) -> None:
    script, root, python = wrapper
    if missing == "folder":
        root.rmdir()
    elif missing == "python":
        python.unlink()
    result = _run(script)
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert missing in result.stderr.lower()
    assert "agentihooks init --target codex" in result.stderr


@pytest.mark.feature("codex-pretool-hook-startup-refuses")
def test_the_next_call_passes_after_the_missing_folder_is_repaired(wrapper: tuple[Path, Path, Path]) -> None:
    script, root, _ = wrapper
    root.rmdir()
    assert _run(script).returncode == 2
    _package(root)
    result = _run(script)
    assert (result.returncode, result.stdout, result.stderr) == (0, "{}\n", "")


@pytest.mark.parametrize("event", ["SessionStart", "SessionEnd", "Stop", "PostToolUse"])
@pytest.mark.feature("codex-pretool-hook-startup-refuses")
def test_other_events_keep_their_startup_exit_code(wrapper: tuple[Path, Path, Path], event: str) -> None:
    script, root, _ = wrapper
    root.rmdir()
    assert _run(script, event).returncode == 1


@pytest.mark.feature("codex-pretool-hook-startup-refuses")
def test_a_guards_own_refusal_and_words_survive(wrapper: tuple[Path, Path, Path]) -> None:
    script, root, _ = wrapper
    _package(root, "import sys\nsys.stderr.write('guard owns this refusal\\n')\nsys.exit(2)\n")
    result = _run(script)
    assert (result.returncode, result.stdout, result.stderr) == (2, "", "guard owns this refusal\n")


@pytest.mark.feature("codex-pretool-hook-startup-refuses")
def test_a_running_hooks_other_exit_code_survives(wrapper: tuple[Path, Path, Path]) -> None:
    script, root, _ = wrapper
    _package(root, "import sys\nsys.stderr.write('runtime failure\\n')\nsys.exit(7)\n")
    result = _run(script)
    assert (result.returncode, result.stderr) == (7, "runtime failure\n")


@pytest.mark.feature("codex-pretool-hook-startup-refuses")
def test_a_slow_hook_keeps_its_stdin_environment_and_output(wrapper: tuple[Path, Path, Path]) -> None:
    script, root, _ = wrapper
    _package(
        root,
        "import json, os, sys, time\n"
        "event = json.load(sys.stdin)\n"
        "time.sleep(3)\n"
        "print(json.dumps([event['hook_event_name'], os.environ['STARTUP_PROBE']]))\n",
    )
    result = _run(script)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["PreToolUse", "kept"]
    assert result.stderr == ""


@pytest.mark.feature("codex-pretool-hook-startup-refuses")
def test_an_install_finishing_during_startup_does_not_refuse_the_call(wrapper: tuple[Path, Path, Path]) -> None:
    script, root, _ = wrapper
    root.rmdir()
    repair = threading.Timer(0.25, _package, args=(root,))
    repair.start()
    try:
        result = _run(script)
    finally:
        repair.join()
    assert (result.returncode, result.stdout, result.stderr) == (0, "{}\n", "")


@pytest.mark.feature("codex-pretool-hook-startup-refuses")
def test_only_pretool_registration_names_the_startup_contract(tmp_path: Path) -> None:
    codex_target.CodexAdapter()._write_hooks_json(tmp_path)
    hooks = json.loads((tmp_path / "hooks.json").read_text())["hooks"]
    for event, groups in hooks.items():
        command = groups[0]["hooks"][0]["command"]
        assert command.endswith(" PreToolUse") == (event == "PreToolUse")


@pytest.mark.feature("codex-pretool-hook-startup-refuses")
def test_install_replaces_the_whole_executable_wrapper_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / codex_target.wrapper_name()
    script.write_text("old wrapper\n")
    writes: list[tuple[Path, int]] = []
    original = codex_target.atomic_write

    def recorded(path: Path, data: bytes, mode: int) -> None:
        if path == script:
            assert script.read_text() == "old wrapper\n"
        writes.append((path, mode))
        original(path, data, mode)

    monkeypatch.setattr(codex_target, "atomic_write", recorded)
    codex_target.CodexAdapter()._write_hooks_json(tmp_path)
    assert (script, 0o755) in writes
    assert script.stat().st_mode & 0o111
    assert script.read_text() == codex_target.wrapper_text(
        {}, str(codex_target._install_module()._detect_venv() or sys.executable)
    )


@pytest.mark.feature("codex-pretool-hook-startup-refuses")
def test_fresh_check_observes_refusal_then_repair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import codex_hook_startup
    from scripts.feature_checks.registered.codex_hook_startup import check

    monkeypatch.setattr(codex_hook_startup, "_scratch", lambda: tmp_path)
    assert check()


@pytest.mark.feature("codex-pretool-hook-startup-refuses")
def test_fresh_check_rejects_the_original_fail_open_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import codex_hook_startup

    def original(profile_env: dict[str, str], python_bin: str) -> str:
        root = str(codex_target._install_module().AGENTIHOOKS_ROOT)
        return f"#!/bin/sh\nset -e\ncd {shlex.quote(root)}\nexec {shlex.quote(python_bin)} -m hooks\n"

    monkeypatch.setattr(codex_target, "wrapper_text", original)
    assert not codex_hook_startup.played(tmp_path)


@pytest.mark.feature("codex-pretool-hook-startup-refuses")
@pytest.mark.parametrize("failure", ["environment", "loader"])
def test_python_initialization_failure_refuses_before_the_bootstrap(
    wrapper: tuple[Path, Path, Path], failure: str
) -> None:
    script, root, python = wrapper
    _package(root)
    if failure == "environment":
        python.write_text(
            f"#!/bin/sh\nPYTHONHOME={shlex.quote(str(root / 'missing-runtime'))} "
            f'exec {shlex.quote(sys.executable)} -S "$@"\n'
        )
    else:
        python.write_text("#!/bin/sh\nprintf 'runtime loader is unavailable\\n' >&2\nexit 127\n")
    result = _run(script)
    assert result.returncode == 2, result.stderr
    assert len(result.stderr.splitlines()) == 1
    assert "python" in result.stderr.lower()
    assert "agentihooks init --target codex" in result.stderr

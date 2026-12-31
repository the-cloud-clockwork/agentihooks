import io
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import herdr_host, init_agent, master_login_browser, master_login_native, master_login_profiles
from scripts.targets.copilot_target import CopilotAdapter


@pytest.mark.feature("plain-linux-runtime")
def test_wsl_uses_the_linux_terminal_builder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(init_agent.platform, "system", lambda: "Linux")
    monkeypatch.setattr(init_agent, "_linux_command", lambda *args: ["linux-terminal", str(args[0])])
    monkeypatch.setattr(init_agent.shutil, "which", lambda command: f"/bin/{command}")
    launcher = tmp_path / "agent.sh"
    kind, command = init_agent._launch_command(
        launcher, tmp_path, "agent", {"DISPLAY": ":0", "WSL_DISTRO_NAME": "Ubuntu", "WSL_INTEROP": "bridge"}
    )
    assert (kind, command) == ("linux", ["linux-terminal", str(launcher)])


@pytest.mark.feature("plain-linux-runtime")
@pytest.mark.parametrize("builder", [init_agent._launch_environ, lambda env, *_: herdr_host.kept_environ(env)])
def test_child_environment_keeps_only_linux_command_lookup(
    builder: Callable[[dict[str, str], str, bool], dict[str, str]],
) -> None:
    dirty = ":".join(
        [
            "/usr/local/bin",
            *(f"/mnt/{letter}/Program Files/bin" for letter in "abcdefghijklmnopqrstuvwxyz"),
            "/usr/bin",
            "/mnt/cache/bin",
        ]
    )
    result = builder({"PATH": dirty, "WSL_INTEROP": "bridge", "WSLENV": "PATH/p"}, "agent", False)
    assert result["PATH"] == "/usr/local/bin:/usr/bin:/mnt/cache/bin"
    assert "WSL_INTEROP" not in result
    assert "WSLENV" not in result


@pytest.mark.feature("plain-linux-runtime")
def test_browser_lookup_never_searches_a_windows_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    searched = []
    monkeypatch.setattr(master_login_browser.shutil, "which", lambda command, *, path: searched.append(path))
    assert master_login_browser._found("missing-browser", {"PATH": "/usr/bin"}) is None
    assert searched == ["/usr/bin"]


@pytest.mark.feature("plain-linux-runtime")
def test_wsl_discovers_only_linux_chrome(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(master_login_profiles.sys, "platform", "linux")
    monkeypatch.setattr(master_login_profiles.shutil, "which", lambda name, **kwargs: "/usr/bin/google-chrome")
    result = master_login_profiles._locations({"HOME": str(tmp_path), "PATH": "/usr/bin", "WSL_DISTRO_NAME": "Ubuntu"})
    assert result == [(tmp_path / ".config/google-chrome", "/usr/bin/google-chrome")]


@pytest.mark.feature("plain-linux-runtime")
def test_native_authorization_accepts_linux_code_without_a_windows_process(monkeypatch: pytest.MonkeyPatch) -> None:
    process = Mock(stdout=io.StringIO(""), stdin=io.StringIO())
    attempt = master_login_native.NativeAttempt(process)
    attempt.output.url = "https://claude.ai/oauth/authorize?state=synthetic-state"
    monkeypatch.setattr(master_login_native.shutil, "which", lambda name: None)
    assert attempt.complete("synthetic-code#synthetic-state")
    assert process.stdin.getvalue() == "synthetic-code#synthetic-state\n"


@pytest.mark.feature("plain-linux-runtime")
def test_copilot_auto_keeps_the_linux_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setattr(CopilotAdapter, "_resolves", staticmethod(lambda command: True))
    assert CopilotAdapter()._resolve_browser_command("auto") is None


@pytest.mark.feature("plain-linux-runtime")
@pytest.mark.parametrize("package", ["scripts", "hooks"])
def test_package_startup_filters_drive_path_before_subprocess_lookup(package: str) -> None:
    environ = {**os.environ, "PATH": "/usr/bin:/mnt/c/Windows:/mnt/Z/Tools:/bin"}
    found = subprocess.run(
        [sys.executable, "-c", f"import {package}, os; print(os.environ['PATH'])"],
        env=environ,
        capture_output=True,
        text=True,
        check=True,
    )
    assert found.stdout.strip() == "/usr/bin:/bin"


@pytest.mark.feature("plain-linux-runtime")
def test_voice_uses_a_linux_player_and_preserves_the_audio_path(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import voice_output

    monkeypatch.setattr(voice_output, "_is_macos", lambda: False)
    monkeypatch.setattr(voice_output, "_wsl2_cache", True, raising=False)
    monkeypatch.setattr(voice_output.subprocess, "run", Mock(stdout="C:\\Tools\\ffplay.exe", returncode=0))
    monkeypatch.setattr(Path, "exists", lambda self: True)
    assert voice_output._find_player() == ["ffplay"]
    assert voice_output._audio_path_for_player("/tmp/audio.wav") == "/tmp/audio.wav"


@pytest.mark.feature("plain-linux-runtime")
def test_repository_has_no_linux_to_windows_bridges() -> None:
    import re

    root = Path(__file__).resolve().parents[1]
    native_windows_files = {"scripts/targets/codex_target.py"}
    forbidden = re.compile(r"/mnt/[a-z](?:/|\b)|wslpath|wslview|wt\.exe|wsl\.exe|powershell\.exe", re.IGNORECASE)
    assert all(
        forbidden.search(value)
        for value in ("/mnt/c", "/mnt/Z/Tools", "wslpath", "wslview", "wt.exe", "wsl.exe", "powershell.exe")
    )
    assert all(forbidden.search(value) is None for value in ("/mnt/cache", "/usr/bin", "cmd.exe"))
    findings = []
    for area in ("hooks", "scripts", "profiles"):
        for path in (root / area).rglob("*"):
            if not path.is_file() or path.suffix not in {
                ".py",
                ".sh",
                ".md",
                ".json",
                ".toml",
                ".yml",
                ".yaml",
                ".js",
                ".ts",
                ".html",
                ".css",
                ".txt",
                ".ps1",
                ".cmd",
                ".bat",
            }:
                continue
            relative = path.relative_to(root).as_posix()
            if relative in native_windows_files:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if forbidden.search(line):
                    findings.append(f"{relative}:{number}")
    assert findings == []


@pytest.mark.feature("plain-linux-runtime")
def test_native_windows_environment_is_preserved(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import environment

    environ = {"PATH": r"C:\Windows;C:\Tools", "WSLENV": "native-setting"}
    monkeypatch.setattr(sys, "platform", "win32")
    assert environment.clean(environ) == environ


@pytest.mark.feature("plain-linux-runtime")
def test_linux_terminal_script_preserves_the_raw_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import json

    binary = tmp_path / "xdg-terminal-exec"
    output = tmp_path / "arguments.json"
    binary.write_text(
        f"#!{sys.executable}\nimport json,sys,pathlib\n"
        f"pathlib.Path({str(output)!r}).write_text(json.dumps(sys.argv[1:]))\n"
    )
    binary.chmod(0o755)
    root = Path(__file__).resolve().parents[1]
    command = """printf '%s' "a; b" """
    done = subprocess.run(
        [
            "/bin/bash",
            str(root / "profiles/package/skills/run-in-terminal/scripts/02_run_terminal.sh"),
            str(tmp_path),
            "synthetic",
            command,
        ],
        env={**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin", "DISPLAY": ":synthetic", "WSL_DISTRO_NAME": "Ubuntu"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert done.returncode == 0, done.stderr
    arguments = json.loads(output.read_text())
    assert arguments[:3] == ["--title=synthetic", f"--dir={tmp_path}", "--"]
    assert arguments[3:5] == ["bash", "-c"]
    assert arguments[-1].endswith(command)


@pytest.mark.feature("plain-linux-runtime")
def test_a_linux_browser_is_used_without_a_chrome_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DISPLAY", ":synthetic")
    monkeypatch.setattr(
        master_login_profiles.shutil, "which", lambda name: "/usr/bin/firefox" if name == "firefox" else None
    )
    assert master_login_profiles.opener(None, tmp_path) == "/usr/bin/firefox"


@pytest.mark.feature("plain-linux-runtime")
def test_no_browser_keeps_the_native_link_and_code_in_the_pane(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DISPLAY", ":synthetic")
    monkeypatch.setattr(master_login_profiles.shutil, "which", lambda name: None)
    assert master_login_profiles.opener(None, tmp_path) == "true"


@pytest.mark.feature("plain-linux-runtime")
def test_synthetic_native_sign_in_finishes_after_the_code(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import time

    binary = tmp_path / "synthetic-login"
    binary.write_text(
        f"#!{sys.executable}\nimport sys\n"
        "print('https://claude.ai/oauth/authorize?state=synthetic-state', flush=True)\n"
        "raise SystemExit(0 if sys.stdin.readline().strip() == 'synthetic-code#synthetic-state' else 1)\n"
    )
    binary.chmod(0o755)
    monkeypatch.setattr(master_login_native.shutil, "which", lambda name: str(binary) if name == "claude" else None)

    def stop(process: subprocess.Popen[str]) -> None:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    with master_login_native.start({"PATH": "/usr/bin:/bin"}, tmp_path / "isolated-home", stop) as attempt:
        deadline = time.monotonic() + 10
        while not attempt.output.read_text() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert attempt.output.read_text().startswith("https://claude.ai/")
        assert attempt.complete("synthetic-code#synthetic-state")
        assert attempt.process.wait(timeout=10) == 0


@pytest.mark.feature("plain-linux-runtime")
def test_copilot_rejects_a_configured_windows_browser_before_reading_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "exists", Mock(side_effect=AssertionError("drive was read")))
    assert not CopilotAdapter._resolves("/mnt/c/browser")
    assert not CopilotAdapter._resolves("browser.exe")


@pytest.mark.feature("plain-linux-runtime")
def test_profile_discovery_cleans_path_before_lookup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    searched = []
    monkeypatch.setattr(master_login_profiles.shutil, "which", lambda name, *, path: searched.append(path))
    assert master_login_profiles._locations({"HOME": str(tmp_path), "PATH": "/mnt/c/bin:/usr/bin"}) == []
    assert searched and set(searched) == {"/usr/bin"}


@pytest.mark.feature("plain-linux-runtime")
def test_hive_unit_path_is_clean_before_any_child_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from scripts import dependency_environment
    from scripts.hive import daemon

    searched = []
    monkeypatch.setattr(dependency_environment.shutil, "which", lambda name, *, path: searched.append(path))
    monkeypatch.setenv("PATH", "/usr/bin:/mnt/c/Windows:/mnt/Z/Tools:/bin")
    unit = daemon.unit("/usr/bin/agentihooks")
    line = next(line for line in unit.splitlines() if line.startswith("Environment="))
    path = json.loads(line.partition("=")[2]).removeprefix("PATH=")
    assert "/mnt/c" not in path and "/mnt/Z" not in path
    assert searched and all("/mnt/c" not in value and "/mnt/Z" not in value for value in searched)


@pytest.mark.feature("plain-linux-runtime")
def test_native_service_child_inherits_a_clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import dependency_environment

    monkeypatch.setattr(dependency_environment.shutil, "which", lambda name, *, path: None)
    monkeypatch.setenv("PATH", "/usr/bin:/mnt/c/Windows:/bin")
    monkeypatch.setenv("WSL_INTEROP", "synthetic")
    monkeypatch.setenv("WSLENV", "PATH/p")
    child = dependency_environment.environment()
    forwarded = [key for key in ("WSL_INTEROP", "WSLENV") if key in child]
    assert forwarded == []
    done = subprocess.run(
        ["/bin/sh", "-c", 'printf "%s" "$PATH"'],
        env=child,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert "/mnt/c" not in done.stdout


@pytest.mark.feature("plain-linux-runtime")
def test_shared_helper_import_is_independent_and_has_no_side_effects() -> None:
    code = (
        "import json,os,sys; before=os.environ['PATH']; import profiles.environment; "
        "print(json.dumps([os.environ['PATH']==before, 'scripts' in sys.modules, 'hooks' in sys.modules]))"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PATH": "/usr/bin:/mnt/c/Windows:/bin"},
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert done.stdout.strip() == "[true, false, false]"


@pytest.mark.feature("plain-linux-runtime")
@pytest.mark.parametrize("helper", ["absent", "empty", "broken"])
def test_sparse_policy_startup_never_imports_the_shared_helper(tmp_path: Path, helper: str) -> None:
    root = Path(__file__).resolve().parents[1]
    package = tmp_path / "scripts"
    package.mkdir()
    for name in ("__init__.py", "gh_config.py"):
        (package / name).write_bytes((root / "scripts" / name).read_bytes())
    if helper != "absent":
        profiles = tmp_path / "profiles"
        profiles.mkdir()
        (profiles / "__init__.py").write_text("")
        if helper == "broken":
            (profiles / "environment.py").write_text('raise RuntimeError("helper must not load")\n')
    code = (
        f"import os,sys; sys.path.insert(0, {str(tmp_path)!r}); import scripts; "
        "assert 'profiles' not in sys.modules; assert os.environ['PATH']=='/usr/bin:/bin'; print('started')"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code],
        env={
            "GITHUB_ACTIONS": "true",
            "PATH": "/usr/bin:/mnt/c/Windows:/bin",
            "HOME": str(tmp_path),
            "GH_CONFIG_DIR": str(tmp_path / "gh"),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "started"

import io
import os
import subprocess
import sys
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
def test_child_environment_keeps_only_linux_command_lookup(builder: object) -> None:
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
    forbidden = re.compile(r"/mnt/[a-z](?:/|\\b)|wslpath|wslview|wt\\.exe|wsl\\.exe|powershell\\.exe", re.IGNORECASE)
    findings = []
    for area in ("hooks", "scripts", "profiles"):
        for path in (root / area).rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".sh", ".md", ".json", ".toml", ".yml", ".yaml"}:
                continue
            relative = path.relative_to(root).as_posix()
            if relative in native_windows_files:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if forbidden.search(line):
                    findings.append(f"{relative}:{number}")
    assert findings == []

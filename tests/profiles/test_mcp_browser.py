import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import deps_preflight, tool_deps
from scripts.profiles import browser


@pytest.fixture
def builds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    python_build = tmp_path / "python-chromium-1243"
    python_build.touch()
    node_build = tmp_path / "node-chromium-1259"
    launcher = tmp_path / "playwright-mcp"
    launcher.touch()
    calls: list[list[str]] = []
    original_which = shutil.which

    def which(command: str, mode: int = os.F_OK | os.X_OK, path: str | None = None) -> str | None:
        return str(launcher) if command == "playwright-mcp" else original_which(command, mode=mode, path=path)

    def call(argv: list[str]) -> str:
        calls.append(argv)
        if "install-browser" in argv:
            node_build.touch()
            return ""
        return str(node_build if argv[0] == "node" else python_build)

    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(tool_deps, "call", call)
    monkeypatch.setattr(browser, "server_python", lambda: sys.executable)
    return {"calls": calls, "launcher": launcher, "node_build": node_build}


@pytest.mark.feature("linux-tool-servers")
def test_python_build_does_not_satisfy_the_mcp_package(builds: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert deps_preflight.browser_build(check=True) == 1
    assert any(argv[0] == "node" for argv in builds["calls"])


@pytest.mark.feature("linux-tool-servers")
def test_install_provisions_the_build_of_the_selected_mcp_package(
    builds: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert deps_preflight.browser_build(check=False) == 0
    installs = [argv for argv in builds["calls"] if "install-browser" in argv]
    assert len(installs) == 1
    assert str(builds["launcher"]) in installs[0]
    assert installs[0][-2:] == ["install-browser", "chromium"]
    assert builds["node_build"].is_file()
    assert deps_preflight.browser_build(check=True) == 0


@pytest.mark.feature("linux-tool-servers")
def test_windows_keeps_its_existing_browser_provisioning(
    builds: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert deps_preflight.browser_build(check=True) == 0
    assert not any(argv[0] == "node" or "install-browser" in argv for argv in builds["calls"])

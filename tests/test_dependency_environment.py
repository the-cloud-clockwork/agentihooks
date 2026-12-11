import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import deps_preflight, tool_deps
from scripts.hive import daemon


def executable(path: Path, body: str = "exit 0") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


@pytest.mark.feature("private-dependency-auth")
@pytest.mark.parametrize("consumer", ["manifest", "declared"])
def test_private_fetch_consumers_use_gh_without_reading_a_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, consumer: str
) -> None:
    gh = executable(tmp_path / "bin" / "gh", "exit 91")
    monkeypatch.setenv("PATH", f"{gh.parent}:/usr/bin:/bin")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "example.keep")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "preserved")
    captured: dict[str, Any] = {}

    def run(argv: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        captured.update(kwargs)
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout="" if consumer == "declared" else b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", run)
    argv = ("uv", "tool", "install", "sample @ git+https://github.com/example/private")
    if consumer == "manifest":
        assert deps_preflight._run_install(argv, 10) == (0, "")
    else:
        assert tool_deps.call(list(argv)) == ""
    child = captured.get("env", {})
    assert child.get("GIT_CONFIG_KEY_0") == "example.keep"
    assert child.get("GIT_CONFIG_VALUE_0") == "preserved"
    assert child.get("GIT_CONFIG_KEY_1") == "credential.https://github.com.helper"
    assert shlex.split(child.get("GIT_CONFIG_VALUE_1", "").removeprefix("!")) == [str(gh), "auth", "git-credential"]
    assert child["GIT_CONFIG_COUNT"] == "2"
    assert captured["argv"] == (argv if consumer == "manifest" else list(argv))
    assert os.environ["GIT_CONFIG_COUNT"] == "1"


@pytest.fixture
def node_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    home = tmp_path / "home"
    managed = home / ".nvm" / "versions" / "node" / "v26.7.0" / "bin"
    node = executable(managed / "node")
    local = home / ".local" / "bin"
    local.mkdir(parents=True)
    (local / "node").symlink_to(node)
    executable(managed / "playwright-mcp", 'printf "%s\\n" "$0"')
    executable(managed / "mmdc", 'printf "%s\\n" "$0"')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{local}:/usr/bin:/bin")
    return local, managed


@pytest.mark.feature("dependency-executable-resolution")
def test_daemon_and_interactive_probes_find_version_managed_node_tools(
    node_tools: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, managed = node_tools
    unit = daemon.unit("/bin/agentihooks")
    service_path = next(
        line.removeprefix("Environment=PATH=") for line in unit.splitlines() if line.startswith("Environment=PATH=")
    )
    service_path = service_path.replace("%h", str(Path.home()))
    for name in ("playwright-mcp", "mmdc"):
        assert deps_preflight.satisfied(deps_preflight.Dep(name, "npm", (name, "--help")))
        assert shutil.which(name, path=service_path) == str(managed / name)
        monkeypatch.setenv("PATH", service_path)
        assert deps_preflight.satisfied(deps_preflight.Dep(name, "npm", (name, "--help")))
    assert not deps_preflight.satisfied(deps_preflight.Dep("absent", "system", ("uninstalled-command",)))


@pytest.mark.feature("dependency-executable-resolution")
def test_explicit_executable_precedence_survives_node_discovery(
    node_tools: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preferred = executable(tmp_path / "preferred" / "mmdc", "exit 17")
    monkeypatch.setenv("PATH", f"{preferred.parent}:{os.environ['PATH']}")
    assert not deps_preflight.satisfied(deps_preflight.Dep("mmdc", "npm", ("mmdc", "--help")))

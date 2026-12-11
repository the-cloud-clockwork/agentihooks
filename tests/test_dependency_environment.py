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
        shlex.split(line.removeprefix("Environment="))[0].removeprefix("PATH=")
        for line in unit.splitlines()
        if line.startswith("Environment=")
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


@pytest.mark.feature("private-dependency-auth")
def test_gh_helper_is_scoped_to_github_and_preserves_existing_git_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import dependency_environment

    gh = executable(tmp_path / "with spaces" / "gh")
    monkeypatch.setenv("PATH", f"{gh.parent}:/usr/bin:/bin")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "example.keep")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "original")
    child = dependency_environment.install_environment()
    assert (
        subprocess.run(
            ["git", "config", "--get", "example.keep"], env=child, capture_output=True, text=True
        ).stdout.strip()
        == "original"
    )
    github = subprocess.run(
        ["git", "config", "--get-urlmatch", "credential.helper", "https://github.com/example/private"],
        env=child,
        capture_output=True,
        text=True,
    )
    assert shlex.split(github.stdout.strip().removeprefix("!")) == [str(gh), "auth", "git-credential"]
    other = subprocess.run(
        ["git", "config", "--get-urlmatch", "credential.helper", "https://example.invalid/repo"],
        env=child,
        capture_output=True,
        text=True,
    )
    assert str(gh) not in other.stdout


@pytest.mark.feature("private-dependency-auth")
def test_missing_gh_preserves_git_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import dependency_environment

    monkeypatch.setattr(dependency_environment.shutil, "which", lambda *args, **kwargs: None)
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    monkeypatch.delenv("GIT_TERMINAL_PROMPT", raising=False)
    child = dependency_environment.install_environment()
    assert "GIT_CONFIG_COUNT" not in child
    assert child["GIT_TERMINAL_PROMPT"] == "0"


@pytest.mark.feature("private-dependency-auth")
def test_gh_helper_starts_at_zero_and_preserves_prompt_preference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import dependency_environment

    gh = executable(tmp_path / "bin" / "gh")
    monkeypatch.setenv("PATH", str(gh.parent))
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "1")
    child = dependency_environment.install_environment()
    assert child["GIT_CONFIG_COUNT"] == "1"
    assert child["GIT_CONFIG_KEY_0"] == "credential.https://github.com.helper"
    assert child["GIT_TERMINAL_PROMPT"] == "1"


@pytest.mark.feature("dependency-executable-resolution")
def test_execution_path_preserves_source_and_deduplicates_node_directory(
    node_tools: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import dependency_environment

    local, managed = node_tools
    source = {"PATH": f"{managed}:{local}:{managed}"}
    result = dependency_environment.executable_path(source).split(os.pathsep)
    assert result[:2] == [str(managed), str(local)]
    assert result.count(str(managed)) == 1
    assert source == {"PATH": f"{managed}:{local}:{managed}"}
    assert str(Path.home() / ".cargo/bin") in result
    assert "/usr/local/bin" in result


@pytest.mark.feature("dependency-executable-resolution")
def test_execution_path_without_node_uses_standard_search_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import dependency_environment

    monkeypatch.setattr(dependency_environment.shutil, "which", lambda *args, **kwargs: None)
    result = dependency_environment.executable_path({}).split(os.pathsep)
    assert result[:2] == os.defpath.split(os.pathsep)
    assert result.count("/bin") == 1
    assert result.count("/usr/bin") == 1
    assert str(Path.home() / ".local/bin") in result


@pytest.mark.feature("dependency-executable-resolution")
def test_custom_search_path_resolves_its_own_node_target(node_tools: tuple[Path, Path], tmp_path: Path) -> None:
    from scripts import dependency_environment

    target = executable(tmp_path / "other-version" / "bin" / "node")
    custom = tmp_path / "custom-bin"
    custom.mkdir()
    (custom / "node").symlink_to(target)
    result = dependency_environment.executable_path({"PATH": str(custom)}).split(os.pathsep)
    assert str(target.parent) in result


@pytest.mark.feature("private-dependency-auth")
def test_gh_in_user_bin_is_found_without_a_shell_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import dependency_environment

    home = tmp_path / "home"
    gh = executable(home / ".local/bin/gh")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    child = dependency_environment.install_environment()
    assert child["GIT_CONFIG_COUNT"] == "1"
    assert shlex.split(child["GIT_CONFIG_VALUE_0"].removeprefix("!")) == [str(gh), "auth", "git-credential"]


@pytest.mark.feature("dependency-executable-resolution")
def test_environment_resolves_from_one_snapshot_when_parent_path_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    from collections.abc import Mapping

    from scripts import dependency_environment

    original = dependency_environment.executable_path
    monkeypatch.setenv("PATH", "/original/bin")

    def change_parent(environ: Mapping[str, str] | None = None) -> str:
        monkeypatch.setenv("PATH", "/changed/bin")
        return original(environ)

    monkeypatch.setattr(dependency_environment, "executable_path", change_parent)
    child = dependency_environment.environment()
    assert child["PATH"].split(os.pathsep)[0] == "/original/bin"
    assert os.environ["PATH"] == "/changed/bin"

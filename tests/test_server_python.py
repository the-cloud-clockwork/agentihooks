"""The MCP servers run from the environment of the agentihooks command; the hooks need no MCP package at all."""

import importlib.metadata
import inspect
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import install, mcp_daemon, serena_router_daemon, tool_deps
from scripts.inbox import channel
from scripts.profiles import browser

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path("/shared/venv/bin/python")
IMPORT_HOOKS = """
import importlib, pkgutil, sys

class Blocked:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("mcp", "fastmcp"):
            raise ModuleNotFoundError(name)

sys.meta_path.insert(0, Blocked())
import hooks

for module in pkgutil.walk_packages(hooks.__path__, "hooks."):
    if not module.name.endswith("__main__") and not module.name.startswith("hooks.serena_router."):
        importlib.import_module(module.name)
import hooks.serena_router.binding
"""


@pytest.fixture
def command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The Python of an installed agentihooks command, beside a shared environment the hooks run from."""
    tool = tmp_path / "tools" / "agentihooks" / "bin"
    tool.mkdir(parents=True)
    (tool / "agentihooks").touch()
    python = tool / "python"
    python.symlink_to(sys.executable)
    link = Path.home() / ".local" / "bin" / "agentihooks"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(tool / "agentihooks")
    monkeypatch.setattr(install, "_detect_venv", lambda: SHARED)
    monkeypatch.setattr(install, "_resolve_hooks_python", lambda: SHARED)
    return python


def test_the_hooks_run_from_the_first_python_that_imports_them_away_from_the_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "workspace" / "repo"
    broken, working = (base / ".venv" / "bin" / "python" for base in (root.parent, root))
    imports_from_the_filesystem_root = '#!/bin/sh\n[ "$1 $2" = "-c import hooks" ] && [ "$(pwd)" = / ]\n'
    for python, script in ((broken, "#!/bin/sh\nexit 1\n"), (working, imports_from_the_filesystem_root)):
        python.parent.mkdir(parents=True)
        python.write_text(script)
        python.chmod(0o755)
    for name in ("AGENTIHOOKS_PYTHON", "VIRTUAL_ENV"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(install, "AGENTIHOOKS_ROOT", root)
    assert install._detect_venv() == working


@pytest.mark.feature("mcp-server-python")
def test_the_command_python_sits_beside_the_installed_command(command: Path) -> None:
    assert tool_deps.command_python() == command


@pytest.mark.feature("mcp-server-python")
def test_without_an_installed_command_there_is_no_command_python() -> None:
    assert tool_deps.command_python() is None


@pytest.mark.feature("mcp-server-python")
def test_without_an_installed_command_the_server_runs_from_the_hooks_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install, "_resolve_hooks_python", lambda: SHARED)
    assert install._resolve_server_python() == SHARED  # pyright: ignore[reportPrivateUsage]


@pytest.mark.feature("mcp-server-python")
def test_init_starts_the_server_from_the_command_and_not_the_shared_environment(
    command: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []

    def ensure_running(transport: str, python: str, cwd: str, *, restart: bool) -> SimpleNamespace:
        started.append(python)
        return SimpleNamespace(running=True, backend="pidfile", pid=1, transport=transport, detail="ok")

    monkeypatch.setattr(mcp_daemon, "ensure_running", ensure_running)
    install._ensure_mcp_daemon("streamable-http")  # pyright: ignore[reportPrivateUsage]
    assert started == [str(command)]


@pytest.mark.feature("mcp-server-python")
def test_the_service_unit_names_the_command_python(command: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install, "AGENTIHOOKS_ROOT", ROOT)
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(returncode=0))
    install._install_systemd_user_unit("streamable-http")  # pyright: ignore[reportPrivateUsage]
    unit = install._systemd_user_unit_path().read_text()  # pyright: ignore[reportPrivateUsage]
    assert f"ExecStart={command} -m hooks.mcp" in unit


@pytest.mark.feature("mcp-server-python")
def test_init_starts_the_server_after_it_reinstalled_the_command() -> None:
    source = inspect.getsource(install._install_global_inner)  # pyright: ignore[reportPrivateUsage]
    assert source.index("_install_cli_tool()") < source.index("_install_systemd_user_unit(_mcp_transport)")


@pytest.mark.feature("mcp-server-python")
def test_a_launch_starts_the_missing_server_from_the_command(command: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []

    def ensure_running(_transport: str, python: str, _cwd: str, *, restart: bool) -> SimpleNamespace:
        started.append(python)
        return SimpleNamespace(running=True)

    monkeypatch.setattr(mcp_daemon, "port_open", lambda *_a, **_k: False)
    monkeypatch.setattr(mcp_daemon, "ensure_running", ensure_running)
    assert mcp_daemon.ensure()
    assert started == [str(command)]


@pytest.mark.feature("mcp-server-python")
def test_the_serena_router_starts_from_the_command(command: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []
    opened = iter([False, True])

    def start_pidfile(python: str) -> Any:
        started.append(python)

    monkeypatch.setattr(mcp_daemon, "port_open", lambda *_a, **_k: next(opened))
    monkeypatch.setattr(mcp_daemon, "_systemctl_usable", lambda: False)
    monkeypatch.setattr(serena_router_daemon, "_start_pidfile", start_pidfile)
    assert serena_router_daemon.start() == 0
    assert started == [str(command)]


@pytest.mark.feature("mcp-server-python")
def test_the_inbox_channel_and_the_browser_proxy_run_from_the_command(command: Path) -> None:
    config = json.loads(channel.launch_args()[0].removeprefix("--mcp-config="))
    assert config["mcpServers"]["inbox"]["command"] == str(command)
    assert browser.spec()["command"] == str(command)


@pytest.mark.feature("mcp-server-python")
@pytest.mark.feature("mcp-doctrine-brief")
def test_every_hook_module_loads_with_no_mcp_package() -> None:
    done = subprocess.run([sys.executable, "-c", IMPORT_HOOKS], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.mark.feature("mcp-server-python")
def test_a_repair_of_a_shared_environment_leaves_the_server_packages_out(
    command: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def absent(name: str) -> None:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(tool_deps, "SOURCE", ROOT)
    monkeypatch.setattr(tool_deps.missing, "__defaults__", (absent,))
    shared = {spec.split(">")[0] for spec in tool_deps.missing_here()}
    monkeypatch.setattr(sys, "prefix", str(command.parents[1]))
    own = {spec.split(">")[0] for spec in tool_deps.missing_here()}
    assert own - shared == {"fastmcp", "mcp"}


@pytest.mark.feature("mcp-server-python")
def test_every_documented_install_leaves_the_server_packages_out() -> None:
    pages = [ROOT / "CLAUDE.md", ROOT / "README.md", *(ROOT / "docs").rglob("*.md")]
    installs = [
        line
        for page in pages
        for line in page.read_text().splitlines()
        if "uv pip install" in line and '-e ".[' in line
    ]
    assert len(installs) >= 6
    assert [line for line in installs if f"--excludes {tool_deps.SERVER_PACKAGES}" not in line] == []

"""Init brings the packages of the command to the declared versions before the server starts, names what it changed and
installs nothing when all is current."""

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from uv import find_uv_bin

from scripts import install, tool_deps

REPO = Path(__file__).resolve().parents[1]
GH_CONFIG = os.environ.get("GH_CONFIG_DIR", str(Path.home() / ".config" / "gh"))
HEAD = "5e8b4c2e0b" + "0" * 30
OWN = "2.1.dev3+g5e8b4c2e0b"
COMMAND = "[console_scripts]\nagentihooks = scripts.entry:main\n"
SERVES = """
import json, time
from scripts import mcp_daemon

deadline = time.monotonic() + 60
while mcp_daemon.pid_alive(mcp_daemon.read_pidfile().get("pid")) and time.monotonic() < deadline:
    if answer := mcp_daemon._answer("GET", mcp_daemon.STATE_PATH):
        print(json.loads(answer)["python"])
        break
    time.sleep(0.2)
"""


@dataclass
class Machine:
    env: dict[str, str]
    command: Path
    python: Path

    def run(self, *argv: object, **extra: str) -> subprocess.CompletedProcess[str]:
        words = [str(word) for word in argv]
        return subprocess.run(words, env=self.env | extra, cwd=REPO, capture_output=True, text=True, timeout=300)

    def init(self, **extra: str) -> str:
        done = self.run(self.command, "init", "--target", "codex", "--profile", "default", "--herdr", "no", **extra)
        output = done.stdout + done.stderr
        if done.returncode:
            child_log = Path(self.env["HOME"]) / ".agentihooks" / "logs" / "mcp-daemon.log"
            if child_log.is_file():
                output += f"\nMCP daemon child output:\n{child_log.read_text(encoding='utf-8', errors='replace')}"
        assert done.returncode == 0, output
        return done.stdout

    def version(self, package: str) -> str:
        code = "import importlib.metadata, sys; print(importlib.metadata.version(sys.argv[1]))"
        return self.run(self.python, "-P", "-c", code, package).stdout.strip()

    def server(self) -> str:
        """The Python of the server that answers on this machine's port, empty once its process is gone."""
        return self.run(self.python, "-c", SERVES).stdout.strip()


@pytest.mark.feature("installer-names-updated-packages")
def test_no_other_process_gets_the_port_before_the_server_binds_it(ledger_port: int) -> None:
    with socket.socket() as stranger, pytest.raises(OSError, match="in use"):
        stranger.bind(("127.0.0.1", ledger_port))
    with socket.create_server(("127.0.0.1", ledger_port)):
        socket.create_connection(("127.0.0.1", ledger_port), timeout=10).close()


@pytest.fixture
def machine(tmp_path: Path, ledger_port: int) -> Iterator[Machine]:
    """A home of its own with the command installed from this checkout and a free port for its server."""
    home = tmp_path / "home"
    binaries = home / ".local" / "bin"
    binaries.mkdir(parents=True)
    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "GH_CONFIG_DIR": GH_CONFIG,
        "PATH": f"{binaries}:{Path(find_uv_bin()).parent}:{Path(sys.executable).parent}:/usr/bin:/bin",
        "TERM": "dumb",
        "UV_TOOL_DIR": str(tmp_path / "tools"),
        "UV_TOOL_BIN_DIR": str(binaries),
        "UV_CACHE_DIR": str(tmp_path / "cache"),
        "AGENTIHOOKS_MCP_SUPERVISOR": "pidfile",
        "MCP_HOST": "127.0.0.1",
        "MCP_PORT": str(ledger_port),
        "LIFECYCLE_GC_ENABLED": "false",
    }
    made = Machine(env, binaries / "agentihooks", tmp_path / "tools" / "agentihooks" / "bin" / "python")
    done = made.run(find_uv_bin(), "tool", "install", "--editable", ".[nats]")
    assert done.returncode == 0, done.stderr
    yield made
    made.run(made.command, "mcp", "stop")


@pytest.mark.network
@pytest.mark.timeout(600)
@pytest.mark.feature("installer-names-updated-packages")
def test_init_over_an_old_package_names_it_and_ends_with_a_server_that_answers(machine: Machine) -> None:
    current = machine.version("mcp")
    done = machine.run(find_uv_bin(), "pip", "install", "--python", machine.python, "--no-deps", "mcp<2")
    assert done.returncode == 0, done.stderr
    old = machine.version("mcp")
    assert old != current
    machine.run(machine.command, "mcp", "start")
    assert machine.server() == ""

    printed = machine.init()

    assert machine.server() == str(machine.command.resolve().parent / "python"), printed
    assert f"Updated mcp {old} -> {current}" in printed


@pytest.mark.network
@pytest.mark.timeout(600)
@pytest.mark.feature("installer-names-updated-packages")
def test_init_over_current_packages_installs_nothing_and_needs_no_download(machine: Machine) -> None:
    receipt = machine.python.parents[1] / "uv-receipt.toml"
    before = receipt.stat()

    printed = machine.init(UV_OFFLINE="1")

    after = receipt.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns), printed
    assert "Updated" not in printed
    assert machine.server() == str(machine.python), printed


@pytest.mark.network
@pytest.mark.timeout(600)
@pytest.mark.feature("cli-reinstall-ends")
def test_init_after_a_new_commit_installs_once_though_uv_kept_the_build_of_an_older_one(
    machine: Machine, tmp_path: Path
) -> None:
    shipped = re.search(r"astral-sh/uv:([\d.]+)", (REPO / "Dockerfile").read_text())
    assert shipped
    tools = tmp_path / "shipped"
    done = machine.run(find_uv_bin(), "pip", "install", "--target", tools, f"uv=={shipped[1]}")
    assert done.returncode == 0, done.stderr
    machine.env |= {"PATH": f"{tools / 'bin'}:{machine.env['PATH']}", "UV_CACHE_DIR": str(tmp_path / "shipped-cache")}
    seed = [tools / "bin" / "uv", "tool", "install", "--editable", "--force", ".[nats]"]
    older = {"SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS": "0.dev1+g1111111111"}
    done = machine.run(*seed, "--reinstall-package", "agentihooks", **older)
    assert done.returncode == 0, done.stderr
    assert machine.version("agentihooks") == "0.dev1+g1111111111"

    first = machine.init()
    installed = machine.command.resolve()
    second = machine.init()

    head = machine.run("git", "rev-parse", "--short=7", "HEAD").stdout.strip()
    machine.python = installed.parent / "python"
    assert f"+g{head}" in machine.version("agentihooks"), first
    assert machine.command.resolve() == installed, second


Package = Callable[..., Path]


@pytest.fixture
def package(tmp_path: Path) -> Package:
    """Put one package beside a linked command, in place of any other version of it."""
    tool = tmp_path / "tools" / "agentihooks"
    site = tool / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    site.mkdir(parents=True)
    (tool / "bin").mkdir()
    (tool / "bin" / "agentihooks").touch()
    (tool / "bin" / "python").touch()
    (tool / "pyvenv.cfg").write_text(f"version_info = {platform.python_version()}\n")
    link = Path.home() / ".local" / "bin" / "agentihooks"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(tool / "bin" / "agentihooks")

    def put(name: str, version: str, *requires: str, checkout: Path | None = None, offers: str = "") -> Path:
        for old in site.glob(f"{name}-*.dist-info"):
            shutil.rmtree(old)
        info = site / f"{name}-{version}.dist-info"
        info.mkdir()
        needs = "".join(f"Requires-Dist: {need}\n" for need in requires)
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{needs}")
        (info / "entry_points.txt").write_text(offers)
        if checkout:
            (info / "direct_url.json").write_text(
                json.dumps({"url": checkout.as_uri(), "dir_info": {"editable": True}})
            )
        return info

    return put


@pytest.mark.feature("installer-names-updated-packages")
def test_only_a_package_with_another_version_is_named(package: Package) -> None:
    package("mcp", "2.4.0")
    package("nats_py", "2.9")
    package("anyio", "4.1")
    package("agentihooks", OWN)
    before = tool_deps.command_packages()
    package("mcp", "2.4.1")
    package("nats_py", "2.10")
    package("agentihooks", "2.1.dev4+g1111111111")
    package("lz4", "4.4")

    assert tool_deps.updated(before) == ["  [OK] Updated mcp 2.4.0 -> 2.4.1", "  [OK] Updated nats-py 2.9 -> 2.10"]
    assert tool_deps.updated(tool_deps.command_packages()) == []


@pytest.mark.feature("installer-names-updated-packages")
def test_without_an_installed_command_no_package_is_named() -> None:
    assert tool_deps.command_packages() == {}
    assert tool_deps.updated({}) == []


@pytest.fixture
def checkout(tmp_path: Path, package: Package, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout whose command holds every declared package and was installed from the commit it stands on."""
    path = tmp_path / "checkout"
    path.mkdir()
    (path / "pyproject.toml").write_text(
        '[project]\nname = "agentihooks"\ndependencies = ["mcp>=2.4.1", "gone>=1; python_version < \'3\'"]\n'
        '[project.scripts]\nagentihooks = "scripts.entry:main"\n'
        '[project.optional-dependencies]\nnats = ["nats-py>=2.9"]\n'
    )
    package("agentihooks", OWN, checkout=path, offers=COMMAND)
    package("mcp", "2.4.1", "mcp-types==2.4.1", "rich>=13; extra == 'cli'")
    package("mcp_types", "2.4.1")
    package("nats_py", "2.9")
    monkeypatch.setattr(tool_deps, "call", lambda _argv: HEAD)
    return path


@pytest.mark.feature("installer-names-updated-packages")
def test_a_command_with_every_declared_package_of_this_commit_is_current(checkout: Path) -> None:
    assert tool_deps.command_is_current(checkout) is True


@pytest.mark.feature("installer-names-updated-packages")
def test_a_current_command_is_not_reinstalled(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    printed: list[str] = []
    monkeypatch.setattr(install, "AGENTIHOOKS_ROOT", checkout)
    monkeypatch.setattr(install, "_cprint", printed.append)
    monkeypatch.setattr(install.shutil, "which", lambda _name: "/bin/uv")
    monkeypatch.setattr(subprocess, "run", lambda *a, **_k: pytest.fail(f"unexpected subprocess {a}"))

    install._install_cli_tool()  # pyright: ignore[reportPrivateUsage]

    assert printed == ["  [OK] CLI already has every declared package of this commit; nothing installed"]


@pytest.mark.feature("installer-names-updated-packages")
@pytest.mark.parametrize(
    ("name", "version"),
    [("mcp", "2.4.0"), ("mcp_types", "2.4.0"), ("nats_py", "2.8")],
    ids=["below its floor", "a package of a package", "of the extra"],
)
def test_a_command_with_one_old_package_is_not_current(
    checkout: Path, package: Package, name: str, version: str
) -> None:
    package(name, version, *(["mcp-types==2.4.1"] if name == "mcp" else []))
    assert tool_deps.command_is_current(checkout) is False


@pytest.mark.feature("installer-names-updated-packages")
@pytest.mark.parametrize(
    ("old", "new"),
    [('"mcp>=2.4.1"', '"mcp>=2.4.1", "lz4>=4.4"'), ("scripts.entry:main", "scripts.other:main")],
    ids=["a new package", "another command target"],
)
def test_a_command_is_not_current_once_its_project_file_declares_more(checkout: Path, old: str, new: str) -> None:
    project = checkout / "pyproject.toml"
    project.write_text(project.read_text().replace(old, new))
    assert tool_deps.command_is_current(checkout) is False


@pytest.mark.feature("installer-names-updated-packages")
@pytest.mark.parametrize("version", ["2.1.dev2+g1111111111", "2.1"], ids=["another commit", "a release"])
def test_a_command_whose_version_does_not_name_this_commit_is_not_current(
    checkout: Path, package: Package, version: str
) -> None:
    package("agentihooks", version, checkout=checkout, offers=COMMAND)
    assert tool_deps.command_is_current(checkout) is False


@pytest.mark.feature("installer-names-updated-packages")
def test_a_command_installed_from_another_folder_is_not_current(checkout: Path, package: Package) -> None:
    package("agentihooks", OWN, checkout=checkout.parent, offers=COMMAND)
    assert tool_deps.command_is_current(checkout) is False


@pytest.mark.feature("installer-names-updated-packages")
@pytest.mark.parametrize("file", ["direct_url.json", "METADATA"])
def test_a_command_whose_packages_cannot_be_read_is_not_current(checkout: Path, package: Package, file: str) -> None:
    broken = package("mcp", "2.4.1", "mcp-types==2.4.1")
    (broken / file).write_text("Name: mcp\nVersion: 2.4.1\nRequires-Dist: ==\n" if file == "METADATA" else "{")
    assert tool_deps.command_is_current(checkout) is False


@pytest.mark.feature("installer-names-updated-packages")
def test_a_command_is_current_only_with_exactly_the_linked_connectors(
    checkout: Path, package: Package, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain = tmp_path / "brain"
    brain.mkdir()
    (brain / "pyproject.toml").write_text(
        '[project]\nname = "agentibrain"\ndependencies = ["anyio>=4"]\n'
        '[project.entry-points."agentihooks.connectors"]\nbrain = "agentibrain:brain"\n'
    )
    offers = "[agentihooks.connectors]\nbrain = agentibrain:brain\n"
    monkeypatch.setattr(tool_deps, "connector_packages", lambda: ["--with-editable", str(brain)])
    assert tool_deps.command_is_current(checkout) is False
    package("agentibrain", "1.0", checkout=brain, offers=offers)
    assert tool_deps.command_is_current(checkout) is False
    package("anyio", "4.1")
    assert tool_deps.command_is_current(checkout) is True
    package("agentibrain", "1.0", checkout=brain)
    assert tool_deps.command_is_current(checkout) is False
    package("agentibrain", "1.0", checkout=brain, offers=offers)
    monkeypatch.setattr(tool_deps, "connector_packages", list)
    assert tool_deps.command_is_current(checkout) is False


@pytest.mark.feature("cli-reinstall-ends")
@pytest.mark.parametrize("key", ["version_info", "version"], ids=["made by uv", "made by venv"])
def test_a_command_on_another_python_is_judged_by_its_own(checkout: Path, tmp_path: Path, key: str) -> None:
    tool = tmp_path / "tools" / "agentihooks"
    next((tool / "lib").iterdir()).rename(tool / "lib" / "python3.99")
    (tool / "pyvenv.cfg").write_text(f"home = /usr/bin\n{key} = 3.99.1\n")
    project = checkout / "pyproject.toml"
    declared = project.read_text()

    for marker, needed in {
        "python_version < '3.99'": False,
        "python_full_version < '3.99.1'": False,
        "python_version >= '3.99'": True,
        "python_full_version >= '3.99.1'": True,
    }.items():
        project.write_text(declared.replace("python_version < '3'", marker))
        assert tool_deps.command_is_current(checkout) is not needed, marker

    project.write_text(declared)
    (tool / "pyvenv.cfg").write_text("home = /usr/bin\n")
    assert tool_deps.command_is_current(checkout) is False
    (tool / "pyvenv.cfg").unlink()
    assert tool_deps.command_is_current(checkout) is False


@pytest.mark.feature("installer-names-updated-packages")
def test_without_an_installed_command_nothing_is_current(tmp_path: Path) -> None:
    assert tool_deps.command_is_current(tmp_path) is False

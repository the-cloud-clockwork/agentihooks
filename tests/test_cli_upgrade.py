"""Init brings the packages of the command to the declared versions before the server starts, names what it changed and
installs nothing when all is current."""

import json
import os
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from uv import find_uv_bin

from scripts import tool_deps

REPO = Path(__file__).resolve().parents[1]
GH_CONFIG = os.environ.get("GH_CONFIG_DIR", str(Path.home() / ".config" / "gh"))
HEAD = "5e8b4c2e0b" + "0" * 30
OWN = "2.1.dev3+g5e8b4c2e0b"
SERVES = """
import sys
from scripts import mcp_daemon
print(mcp_daemon.serves_current("streamable-http", sys.argv[1], sys.argv[2]))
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
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def version(self, package: str) -> str:
        code = "import importlib.metadata, sys; print(importlib.metadata.version(sys.argv[1]))"
        return self.run(self.python, "-c", code, package).stdout.strip()

    def serves(self) -> str:
        return self.run(self.python, "-c", SERVES, self.python, REPO).stdout.strip()


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    """A home of its own with the command installed from this checkout and a free port for its server."""
    home = tmp_path / "home"
    binaries = home / ".local" / "bin"
    binaries.mkdir(parents=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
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
        "MCP_PORT": str(port),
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
    assert machine.serves() == "False"

    printed = machine.init()

    assert machine.serves() == "True", printed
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
    assert machine.serves() == "True", printed


Package = Callable[..., None]


@pytest.fixture
def package(tmp_path: Path) -> Package:
    """Put one package beside a linked command, in place of any other version of it."""
    tool = tmp_path / "tools" / "agentihooks"
    site = tool / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True)
    (tool / "bin").mkdir()
    (tool / "bin" / "agentihooks").touch()
    (tool / "bin" / "python").touch()
    link = Path.home() / ".local" / "bin" / "agentihooks"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(tool / "bin" / "agentihooks")

    def put(name: str, version: str, *requires: str, checkout: Path | None = None) -> None:
        for old in site.glob(f"{name}-*.dist-info"):
            old.rename(tmp_path / f"{old.name}.gone")
        info = site / f"{name}-{version}.dist-info"
        info.mkdir()
        needs = "".join(f"Requires-Dist: {need}\n" for need in requires)
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{needs}")
        if checkout:
            (info / "direct_url.json").write_text(
                json.dumps({"url": checkout.as_uri(), "dir_info": {"editable": True}})
            )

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
        '[project.optional-dependencies]\nnats = ["nats-py>=2.9"]\n'
    )
    package("agentihooks", OWN, checkout=path)
    package("mcp", "2.4.1", "mcp-types==2.4.1", "rich>=13; extra == 'cli'")
    package("mcp_types", "2.4.1")
    package("nats_py", "2.9")
    monkeypatch.setattr(tool_deps, "call", lambda _argv: HEAD)
    return path


@pytest.mark.feature("installer-names-updated-packages")
def test_a_command_with_every_declared_package_of_this_commit_is_current(checkout: Path) -> None:
    assert tool_deps.command_is_current(checkout, []) is True


@pytest.mark.feature("installer-names-updated-packages")
@pytest.mark.parametrize(
    ("name", "version"),
    [("mcp", "2.4.0"), ("mcp_types", "2.4.0"), ("nats_py", "2.8"), ("agentihooks", "2.1.dev2+g1111111111")],
    ids=["below its floor", "a package of a package", "of the extra", "another commit"],
)
def test_a_command_with_one_old_package_is_not_current(
    checkout: Path, package: Package, name: str, version: str
) -> None:
    package(name, version, checkout=checkout if name == "agentihooks" else None)
    assert tool_deps.command_is_current(checkout, []) is False


@pytest.mark.feature("installer-names-updated-packages")
def test_a_command_without_a_newly_declared_package_is_not_current(checkout: Path) -> None:
    project = checkout / "pyproject.toml"
    project.write_text(project.read_text().replace('"mcp>=2.4.1"', '"mcp>=2.4.1", "lz4>=4.4"'))
    assert tool_deps.command_is_current(checkout, []) is False


@pytest.mark.feature("installer-names-updated-packages")
def test_a_command_installed_from_another_folder_or_a_release_is_not_current(checkout: Path, package: Package) -> None:
    package("agentihooks", OWN, checkout=checkout.parent)
    assert tool_deps.command_is_current(checkout, []) is False
    package("agentihooks", "2.1", checkout=checkout)
    assert tool_deps.command_is_current(checkout, []) is False


@pytest.mark.feature("installer-names-updated-packages")
def test_a_command_is_current_only_with_exactly_the_linked_connectors(
    checkout: Path, package: Package, tmp_path: Path
) -> None:
    brain = tmp_path / "brain"
    brain.mkdir()
    (brain / "pyproject.toml").write_text('[project]\nname = "agentibrain"\ndependencies = ["anyio>=4"]\n')
    linked = ["--with-editable", str(brain)]
    assert tool_deps.command_is_current(checkout, linked) is False
    package("agentibrain", "1.0", checkout=brain)
    assert tool_deps.command_is_current(checkout, linked) is False
    package("anyio", "4.1")
    assert tool_deps.command_is_current(checkout, linked) is True
    assert tool_deps.command_is_current(checkout, []) is False


@pytest.mark.feature("installer-names-updated-packages")
def test_without_an_installed_command_nothing_is_current(tmp_path: Path) -> None:
    assert tool_deps.command_is_current(tmp_path, []) is False

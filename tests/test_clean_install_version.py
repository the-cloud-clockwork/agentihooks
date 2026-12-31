import os
import shutil
import socket
import subprocess
import sys
import sysconfig
from pathlib import Path
from zipfile import ZipFile

import pytest
from uv import find_uv_bin

REPO = Path(__file__).resolve().parents[1]
WHEEL_VERSION = "0.0.0.dev4242"
UNREACHABLE_REDIS = "redis://127.0.0.1:1/0"
# Other workers write into the checkout while the suite runs, so the build copies only what the wheel reads.
WHEEL_INPUTS = ("pyproject.toml", "README.md", "LICENSE", "hooks", "scripts", "profiles")


def _run(cmd, **kwargs):
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600, **kwargs)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def _tagged_wheel(tmp_path):
    src = tmp_path / "src"
    src.mkdir(parents=True)
    ignore = shutil.ignore_patterns("__pycache__", "*.egg-info", ".coverage", ".coverage.*")
    for name in WHEEL_INPUTS:
        path = REPO / name
        if path.is_dir():
            shutil.copytree(path, src / name, ignore=ignore)
        else:
            shutil.copy2(path, src / name)
    pyproject = src / "pyproject.toml"
    text = pyproject.read_text()
    current = next((line for line in text.splitlines() if line.startswith("version = ")), None)
    if current is not None:
        pyproject.write_text(text.replace(current, f'version = "{WHEEL_VERSION}"', 1))
    env = {**os.environ, "SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS": WHEEL_VERSION}
    _run([find_uv_bin(), "build", "--wheel", "-o", str(tmp_path / "dist"), str(src)], env=env)
    return next((tmp_path / "dist").glob("agentihooks-*.whl"))


@pytest.mark.network
def test_wheel_contains_every_hidden_profile_file(tmp_path):
    profiles = REPO / "profiles"
    hidden_files = [
        path
        for path in profiles.rglob("*")
        if path.is_file()
        and "__pycache__" not in path.parts
        and any(part.startswith(".") for part in path.relative_to(profiles).parts[:-1])
    ]
    assert hidden_files
    with ZipFile(_tagged_wheel(tmp_path)) as wheel:
        missing = sorted(
            path.relative_to(REPO).as_posix()
            for path in hidden_files
            if path.relative_to(REPO).as_posix() not in wheel.namelist()
        )
        assert not missing, f"Hidden profile files missing from wheel: {missing}"
        for path in hidden_files:
            assert wheel.read(path.relative_to(REPO).as_posix()) == path.read_bytes()


def _venv_with(tmp_path, wheel):
    venv = tmp_path / "venv"
    _run([sys.executable, "-m", "venv", "--without-pip", str(venv)])
    python = venv / "bin" / "python"
    site = _run([str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"]).strip()
    Path(site, "suite-deps.pth").write_text(sysconfig.get_path("purelib") + "\n")
    _run([find_uv_bin(), "pip", "install", "--python", str(python), "--no-deps", str(wheel)])
    return venv / "bin"


def _processes_under(root: Path) -> list[int]:
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            exe = (entry / "exe").readlink()
        except OSError:
            continue
        if exe.is_relative_to(root):
            found.append(int(entry.name))
    return found


@pytest.mark.feature("fleet-reinstall-sweep")
@pytest.mark.network
def test_init_from_a_wheel_leaves_that_wheel_on_the_path(tmp_path):
    bin_dir = _venv_with(tmp_path, _tagged_wheel(tmp_path))
    home = tmp_path / "home"
    home.mkdir()
    uv_dir = tmp_path / "uv"
    uv_dir.mkdir()
    (uv_dir / "uv").symlink_to(find_uv_bin())
    env = {
        "HOME": str(home),
        "PATH": f"{bin_dir}:{uv_dir}:/usr/bin:/bin",
        "TERM": "dumb",
        "AGENTIHOOKS_SWARM_REDIS_URL": UNREACHABLE_REDIS,
        "AGENTIHOOKS_MCP_SUPERVISOR": "none",
    }

    _run([str(bin_dir / "agentihooks"), "init"], env=env, cwd=home)

    assert not (home / ".cache" / "agentihooks" / "scheduler" / "scheduler.log").exists()
    assert _processes_under(tmp_path) == []

    assert (
        _run([str(home / ".local" / "bin" / "agentihooks"), "--version"], env=env).strip()
        == f"agentihooks {WHEEL_VERSION}"
    )


ROUND_TRIP = """
import asyncio, sys, time
from fastmcp import Client
from hooks import mcp
from scripts import mcp_daemon

async def names():
    async with Client(f"http://127.0.0.1:{sys.argv[1]}/mcp") as client:
        return [tool.name for tool in await client.list_tools()]

deadline = time.monotonic() + 60
while not mcp_daemon.port_open("127.0.0.1", int(sys.argv[1])) and time.monotonic() < deadline:
    time.sleep(0.05)
print(mcp.__file__)
print(len(asyncio.run(names())))
"""


@pytest.mark.feature("mcp-wheel-http-round-trip")
@pytest.mark.network
def test_the_server_of_a_clean_wheel_install_answers_over_http(tmp_path: Path) -> None:
    bin_dir = _venv_with(tmp_path, _tagged_wheel(tmp_path))
    home = tmp_path / "home"
    home.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    env = {"HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin", "MCP_HOST": "127.0.0.1", "MCP_PORT": port}
    server = subprocess.Popen([str(bin_dir / "python"), "-m", "hooks.mcp"], cwd=home, env=env)
    try:
        module, count = _run([str(bin_dir / "python"), "-c", ROUND_TRIP, port], cwd=home, env=env).split()
    finally:
        server.terminate()
        server.wait(timeout=15)
    assert Path(module).is_relative_to(tmp_path / "venv")
    assert int(count) == 45


@pytest.mark.network
def test_copied_package_build_accepts_tag_derived_metadata(tmp_path, monkeypatch):
    source = tmp_path / "package"
    source.mkdir()
    (source / "hooks").mkdir()
    (source / "hooks" / "__init__.py").write_text("")
    (source / "pyproject.toml").write_text(
        '[project]\nname = "agentihooks"\ndynamic = ["version"]\n'
        '[build-system]\nrequires = ["setuptools>=68", "setuptools-scm>=8"]\n'
        'build-backend = "setuptools.build_meta"\n'
        '[tool.setuptools]\npackages = ["hooks"]\n'
        "[tool.setuptools_scm]\n"
    )
    (source / "scripts").mkdir()
    (source / "profiles").mkdir()
    (source / "README.md").write_text("")
    (source / "LICENSE").write_text("")
    (source / ".coverage").symlink_to(source / "removed-coverage")
    (source / ".coverage.worker").symlink_to(source / "removed-worker-coverage")
    (source / ".coveragerc").write_text("[run]\nbranch = True\n")
    (source / "tests").mkdir()
    (source / "tests" / "durations.json").symlink_to(source / "removed-durations")
    monkeypatch.setattr(sys.modules[__name__], "REPO", source)

    wheel = _tagged_wheel(tmp_path / "build")

    assert wheel.name == f"agentihooks-{WHEEL_VERSION}-py3-none-any.whl"
    copied = tmp_path / "build" / "src"
    names = {path.name for path in copied.iterdir()}
    assert set(WHEEL_INPUTS) <= names
    assert not names & {"tests", ".coverage", ".coverage.worker", ".coveragerc"}


def test_version_is_unknown_without_package_metadata(monkeypatch):
    import importlib.metadata

    from scripts import install

    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)

    assert install._get_version() == "unknown"

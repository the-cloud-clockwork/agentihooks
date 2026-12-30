"""Self-update: resolve how this copy was installed, then upgrade that copy."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, distribution, version
from pathlib import Path

from scripts import platform_compat, tool_deps

PACKAGE = "agentihooks"
PYPI_JSON = f"https://pypi.org/pypi/{PACKAGE}/json"
IDLE_S = 3600
LINK_KEPT_S = 30 * 24 * 3600


def installed_version() -> str:
    try:
        return version(PACKAGE)
    except PackageNotFoundError:
        return "unknown"


def latest_version(timeout: float = 10.0) -> str | None:
    try:
        with urllib.request.urlopen(PYPI_JSON, timeout=timeout) as resp:
            return str(json.load(resp)["info"]["version"])
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError):
        return None


def _uv_tools_dir() -> Path:
    override = os.environ.get("UV_TOOL_DIR")
    if override:
        return Path(override).expanduser()
    data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data).expanduser() / "uv" / "tools"


def _pipx_venvs_dir() -> Path:
    override = os.environ.get("PIPX_HOME")
    base = Path(override).expanduser() if override else Path.home() / ".local" / "pipx"
    return base / "venvs"


def _under(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
    except (ValueError, OSError):
        return False
    return True


def is_editable() -> bool:
    try:
        dist = distribution(PACKAGE)
    except PackageNotFoundError:
        return False
    try:
        raw = dist.read_text("direct_url.json")
    except (OSError, ValueError):
        return False
    if not raw:
        return False
    try:
        return bool(json.loads(raw).get("dir_info", {}).get("editable"))
    except ValueError:
        return False


def install_mode(source_checkout: bool = False) -> str:
    """Which installation this process is running out of.

    Decides the upgrade command. Reading sys.prefix rather than looking for a
    tool on PATH is the whole point: uv being installed says nothing about
    whether *this* copy came from `uv tool install`.
    """
    if source_checkout or is_editable():
        return "editable"
    prefix = Path(sys.prefix)
    if _under(prefix, _uv_tools_dir()):
        return "uv-tool"
    if _under(prefix, _pipx_venvs_dir()):
        return "pipx"
    return "pip"


def upgrade_command(mode: str, index_url: str | None = None) -> list[str]:
    if mode == "uv-tool":
        cmd = ["uv", "tool", "install", "--force", f"{PACKAGE}[nats]", *tool_deps.connector_packages()]
        if index_url:
            cmd += ["--index-url", index_url]
        return cmd
    if mode == "pipx":
        return ["pipx", "upgrade", PACKAGE]
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", PACKAGE]
    if index_url:
        cmd += ["--index-url", index_url]
    return cmd


def _publish_tool(entries: Path, binary: Path) -> None:
    binary.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".agentihooks-", dir=binary) as folder:
        for entry in sorted(entries.iterdir()):
            platform_compat.make_link(entry.resolve(), Path(folder) / entry.name)
        for link in sorted(Path(folder).iterdir()):
            os.replace(link, binary / link.name)


def _retire_tools(tools: Path, stage: Path) -> None:
    """Give each environment idle for an hour a link to the live one: profile homes and server configs store paths into
    it. Where no process can be listed, none counts as idle."""
    from hooks import proc

    words = [word for process in proc.processes().values() for word in process.argv]
    if not words:
        return
    live = tools / ".agentihooks-live"
    fresh = tools / ".retired-link"
    fresh.unlink(missing_ok=True)
    fresh.symlink_to(stage.name)
    fresh.replace(live)
    for folder in tools.glob(".agentihooks-*"):
        age = time.time() - folder.lstat().st_mtime
        if folder in (live, stage) or not folder.is_dir():
            continue
        if folder.is_symlink():
            if age > LINK_KEPT_S:
                folder.unlink()
        elif age > IDLE_S and not any(f"/{folder.name}/" in word for word in words):
            folder.rename(tools / f".retired-{folder.name}")
            folder.symlink_to(live.name)
    for gone in tools.glob(".retired-*"):
        shutil.rmtree(gone, ignore_errors=True)


def install_uv_tool(cmd: list[str], *, cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    locations = [
        subprocess.run([cmd[0], "tool", "dir", *options], capture_output=True, text=True)
        for options in ((), ("--bin",))
    ]
    for location in locations:
        if location.returncode:
            return location
    tools, binary = (Path(location.stdout.strip()).expanduser().resolve() for location in locations)
    tools.mkdir(parents=True, exist_ok=True)
    with platform_compat.file_lock(tools / ".agentihooks-install.lock"):
        stage = Path(tempfile.mkdtemp(prefix=".agentihooks-", dir=tools))
        keep = False
        try:
            entries = stage / "bin"
            env = {**os.environ, "UV_TOOL_DIR": str(stage / "tools"), "UV_TOOL_BIN_DIR": str(entries)}
            fresh = [*cmd, "--refresh-package", PACKAGE]
            done = subprocess.run(fresh, cwd=cwd, env=env, capture_output=True, text=True)
            if done.returncode:
                return done
            candidate = entries / (f"{PACKAGE}.exe" if os.name == "nt" else PACKAGE)
            if not candidate.is_file():
                return subprocess.CompletedProcess(cmd, 1, "", "The staged install has no agentihooks command.")
            python = candidate.resolve().parent / ("python.exe" if os.name == "nt" else "python")
            verified = subprocess.run(
                [str(python), "-c", "import nats; from scripts.entry import main"],
                cwd=stage,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            if verified.returncode:
                return verified
            keep = True
            _publish_tool(entries, binary)
            with contextlib.suppress(OSError):
                _retire_tools(tools, stage)
            return done
        finally:
            if not keep:
                shutil.rmtree(stage)


def version_after_upgrade() -> str:
    """Re-read the version from a fresh interpreter.

    importlib.metadata in this process was populated before the upgrade
    replaced the files on disk, so asking it again reports the old number.
    """
    code = f"import importlib.metadata as m; print(m.version({PACKAGE!r}))"
    try:
        python = sys.executable
        if _under(Path(sys.prefix), _uv_tools_dir()) and (command := shutil.which(PACKAGE)):
            python = str(Path(command).resolve().parent / ("python.exe" if os.name == "nt" else "python"))
        done = subprocess.run([python, "-c", code], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return done.stdout.strip() if done.returncode == 0 else "unknown"


def run_update(
    *,
    check_only: bool = False,
    index_url: str | None = None,
    source_checkout: bool = False,
    echo: Callable[[str], None] = print,
) -> int:
    current = installed_version()
    mode = install_mode(source_checkout)
    echo(f"{PACKAGE} {current} (installed via: {mode})")

    if mode == "editable":
        echo("Editable install — update the source checkout with git pull.")
        return 0

    latest = None if index_url else latest_version()
    if latest:
        echo(f"Latest on PyPI: {latest}")
        if latest == current:
            echo("Already up to date.")
            return 0
    elif not index_url:
        echo("Could not reach PyPI; upgrading anyway.")

    cmd = upgrade_command(mode, index_url)
    if check_only:
        echo(f"Update available. Would run: {' '.join(cmd)}")
        return 0

    echo(f"Running: {' '.join(cmd)}")
    try:
        done = install_uv_tool(cmd) if mode == "uv-tool" else subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        echo(f"Upgrade tool not found: {cmd[0]}")
        return 1
    if done.returncode != 0:
        echo(f"Update failed:\n{done.stderr.strip()}")
        return 1

    new = version_after_upgrade()
    if new != current and new != "unknown":
        echo(f"Updated: {current} -> {new}")
    else:
        echo(f"Upgrade command succeeded but version is still {current}.")
    return 0

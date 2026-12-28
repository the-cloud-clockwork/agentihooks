"""Live check that a reinstall of the command names the package it brought to another version and no other, before init
starts the server. The packages are a stand in folder and the uv command is read, never run."""

import importlib
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from scripts import tool_deps

NAMED = "Updated probe 1.0 -> 2.0"


def _printed(python: Path, version: str) -> str:
    """What a reinstall prints that leaves the probe package beside *python* at this version."""
    install: Any = importlib.import_module("scripts.install")
    site = python.parents[1] / "lib" / "python3" / "site-packages"

    def uv(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if "install" in argv:
            next(site.glob("probe-*")).rename(site / f"probe-{version}.dist-info")
        return subprocess.CompletedProcess(argv, 0, "", "")

    with (
        patch.object(install, "_is_source_checkout", return_value=True),
        patch.object(install, "_cprint") as said,
        patch.object(install.shutil, "which", return_value="uv"),
        patch.object(tool_deps, "command_python", return_value=python),
        patch.object(subprocess, "run", uv),
    ):
        install._install_cli_tool()
    return "\n".join(call.args[0] for call in said.call_args_list)


def named() -> bool:
    with TemporaryDirectory() as folder:
        python = Path(folder) / "bin" / "python"
        for name in ("probe-1.0", "steady-1.0"):
            (Path(folder) / "lib" / "python3" / "site-packages" / f"{name}.dist-info").mkdir(parents=True)
        changed, same = _printed(python, "2.0"), _printed(python, "2.0")
    return NAMED in changed and "steady" not in changed and "Updated" not in same

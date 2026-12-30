"""Live check that a reinstall of the command names the package it brought to another version and no other, before init
starts the server. The packages are stand ins and the uv command is never run."""

import importlib
import subprocess
from typing import Any
from unittest.mock import patch

from scripts import tool_deps

OLD = {"probe": "1.0", "steady": "1.0"}
NEW = {"probe": "2.0", "steady": "1.0"}


def _printed(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """What a reinstall says about packages when it finds *before* beside the command and leaves *after*."""
    install: Any = importlib.import_module("scripts.install")
    with (
        patch.object(install, "_is_source_checkout", return_value=True),
        patch.object(install, "_cprint") as said,
        patch.object(install.shutil, "which", return_value="uv"),
        patch.object(tool_deps, "command_is_current", return_value=False),
        patch.object(tool_deps, "command_packages", side_effect=[before, after]),
        patch("scripts.updater.install_uv_tool", return_value=subprocess.CompletedProcess([], 0, "", "")),
    ):
        install._install_cli_tool()
    return [call.args[0] for call in said.call_args_list if "Updated" in call.args[0]]


def named() -> bool:
    return _printed(OLD, NEW) == ["  [OK] Updated probe 1.0 -> 2.0"] and _printed(NEW, NEW) == []

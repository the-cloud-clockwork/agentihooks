"""Live check that a reinstall and an upgrade of the command keep the package of a linked brain, and that an install
with no linked brain runs the command it always ran. The uv commands are read, never run."""

import importlib
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from hooks.context import profile_chain
from scripts import updater

PROJECT = '[project]\nname = "probe"\n[project.entry-points."agentihooks.connectors"]\nprobe = "probe:probe"\n'
REINSTALL = ["uv", "tool", "install", "--editable", "--force", ".[nats]"]
UPGRADE = ["uv", "tool", "install", "--force", "agentihooks[nats]"]


def _reinstall() -> list[str]:
    install: Any = importlib.import_module("scripts.install")
    with (
        patch.object(install, "_is_source_checkout", return_value=True),
        patch.object(install, "_cprint"),
        patch.object(install.shutil, "which", return_value="uv"),
        patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run,
    ):
        install._install_cli_tool()
    return list(run.call_args.args[0])


def _commands(state: Path, linked: list[dict[str, str]]) -> list[list[str]]:
    state.write_text(json.dumps({"linked_profiles": linked}))
    with patch.object(profile_chain, "state_path", return_value=state):
        return [_reinstall(), updater.upgrade_command("uv-tool")]


def kept() -> bool:
    with TemporaryDirectory() as folder:
        checkout, state = Path(folder, "checkout"), Path(folder, "state.json")
        profile = checkout / "profiles" / "brain"
        profile.mkdir(parents=True)
        (checkout / "pyproject.toml").write_text(PROJECT)
        extra = ["--with-editable", str(checkout)]
        with_brain = _commands(state, [{"name": "brain", "path": str(profile)}])
        return with_brain == [REINSTALL + extra, UPGRADE + extra] and _commands(state, []) == [REINSTALL, UPGRADE]

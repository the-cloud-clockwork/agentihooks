"""Live check that an uninstall beside an install loses no entry of the install record and that a repeated install keeps
the bytes of the Codex and Copilot instruction files, played by the installed code in a new process and a new home."""

import argparse
import importlib
import json
import subprocess
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 120
BESIDE_SECONDS = 5
PROFILE = "default"
WRITTEN = {"codex": ".codex/AGENTS.md", "copilot": ".copilot/copilot-instructions.md"}
MINE = "\n## My notes\n\nMINE\n"
PLAY = """
import sys
from pathlib import Path
from scripts.feature_checks import install_record_lock

sys.exit(not install_record_lock.played(Path(sys.argv[1])))
"""


def _same_bytes(install: Any, home: Path, target: str) -> bool:
    """Whether two more installs leave the instruction file, with a person's text at its end, as it was."""
    arguments = argparse.Namespace(profile=PROFILE, settings_profile="", install_target=target)
    install.install_global(arguments)
    persona = home / WRITTEN[target]
    persona.write_text(persona.read_text() + MINE)
    before = persona.read_bytes()
    for _ in range(2):
        install.install_global(arguments)
    return persona.read_bytes() == before


def _entry_kept(install: Any, home: Path) -> bool:
    """Whether a project install that starts before the first write of an uninstall is on record after both ended."""
    project = home / "project"
    project.mkdir()
    arguments = argparse.Namespace(path=str(project), profile=PROFILE)
    beside = threading.Thread(target=install.install_project, args=(arguments,), daemon=True)
    save = install._save_state

    def save_after_the_install_had_its_chance(state: dict[str, Any]) -> None:
        if beside.ident is None:
            beside.start()
            beside.join(BESIDE_SECONDS)
        save(state)

    with patch.object(install, "_save_state", save_after_the_install_had_its_chance):
        install.uninstall_global(argparse.Namespace(yes=True))
        beside.join(SECONDS)
    targets = json.loads(install.STATE_JSON.read_text())["targets"]
    return list(targets.get("projects", {})) == [str(project.resolve())] and targets["global"] == {}


def played(home: Path) -> bool:
    """Whether both hold for the installer of this process, whose own home must be ``home``."""
    install: Any = importlib.import_module("scripts.targets._common")._install_module()
    if Path.home() != home or not install.STATE_JSON.is_relative_to(home):
        raise RuntimeError("the installer of this process does not write into the given home")
    with (
        patch.object(install, "_install_cli_tool"),
        patch.object(install, "_uninstall_cli_tool"),
        patch.object(install, "_install_systemd_user_unit"),
        patch.object(install, "_ensure_mcp_daemon"),
        patch.object(install, "_resolve_hooks_python", return_value=Path(sys.executable)),
        patch("hooks.lifecycle.timer.reconcile_units", return_value=""),
    ):
        return all([_same_bytes(install, home, target) for target in WRITTEN]) and _entry_kept(install, home)


def held() -> bool:
    """Whether both hold in a new process that knows only an empty home and finds no command to run."""
    with TemporaryDirectory() as folder:
        home, commands = Path(folder).resolve() / "home", Path(folder).resolve() / "commands"
        home.mkdir()
        commands.mkdir()
        done = subprocess.run(
            [sys.executable, "-c", PLAY, str(home)],
            cwd=ROOT,
            env={"HOME": str(home), "PATH": str(commands)},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0

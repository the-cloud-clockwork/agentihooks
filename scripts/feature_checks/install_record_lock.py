"""Live check that an update, a herdr setup, a bundle command, a prune, a migrate, an uninstall or a forced init beside
an install loses no entry of the install record, that a command which only reads an old record never writes it, that an
install drops an entry of the removed connector command and applies none of it, that a repeated install keeps the bytes
of the Codex and Copilot instruction files and that an uninstall leaves a person's text there, played by the installed
code in a new process and a new home."""

import argparse
import importlib
import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager, redirect_stdout, suppress
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from scripts.profiles import bundles

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 120
PROFILE = "default"
CONNECTOR = "old-connector"
WRITTEN = {"codex": ".codex/AGENTS.md", "copilot": ".copilot/copilot-instructions.md"}
ABOVE = "# Mine\n\nABOVE\n\n"
BELOW = "\n## My notes\n\nBELOW\n"
PLAY = """
import sys
from pathlib import Path
from scripts.feature_checks import install_record_lock

sys.exit(not install_record_lock.played(Path(sys.argv[1])))
"""


def _same_bytes(install: Any, home: Path, target: str) -> bool:
    """Whether two more installs leave the instruction file, with a person's text above and below, as it was."""
    arguments = argparse.Namespace(profile=PROFILE, settings_profile="", install_target=target)
    install.install_global(arguments)
    persona = home / WRITTEN[target]
    persona.write_text(ABOVE + persona.read_text() + BELOW)
    before = persona.read_bytes()
    for _ in range(2):
        install.install_global(arguments)
    return persona.read_bytes() == before


def _update(install: Any) -> None:
    """The update command, whose upgrade is taken as done."""
    with (
        patch("scripts.updater.run_update", return_value=0),
        patch("scripts.updater.version_after_upgrade", return_value="0"),
        patch.object(sys, "argv", ["agentihooks", "update"]),
        suppress(SystemExit),
    ):
        install.main()


def _herdr_choice(_install: Any) -> None:
    from scripts import herdr_setup

    herdr_setup.main(["disable"])


def _herdr_apply(_install: Any) -> None:
    from scripts import herdr_setup

    with patch.dict(os.environ, {"HERDR_CONFIG_PATH": str(Path.home() / "herdr.toml")}):
        herdr_setup.main(["apply"])


def _bundle_link(_install: Any) -> None:
    mine = Path.home() / "mine"
    mine.mkdir()
    bundles.cmd_bundle("link", str(mine), user=True)


def _bundle_unlink(_install: Any) -> None:
    bundles.cmd_bundle("unlink", user=True)


def _uninstall(install: Any) -> None:
    install.uninstall_global(argparse.Namespace(yes=True))


def _typed(install: Any, *words: str) -> None:
    with patch.object(sys, "argv", ["agentihooks", *words]):
        install.main()


def _prune(install: Any) -> None:
    """A prune that finds a server on record which no source names."""
    known: dict[str, Any] = json.loads(install._CLAUDE_JSON.read_text()) if install._CLAUDE_JSON.exists() else {}
    known["mcpServers"] = {**known.get("mcpServers", {}), "gone": {"command": "gone"}}
    install._CLAUDE_JSON.write_text(json.dumps(known))
    record = json.loads(install.STATE_JSON.read_text())
    install.STATE_JSON.write_text(json.dumps({**record, "managed_mcp_servers": ["gone"]}))
    _typed(install, "prune")


def _migrate(install: Any) -> None:
    moved = Path.home() / "moved"
    (moved / "repo" / ".git").mkdir(parents=True)
    known = json.loads(install._CLAUDE_JSON.read_text())
    known["projects"] = {**known.get("projects", {}), "/gone/repo": {}}
    install._CLAUDE_JSON.write_text(json.dumps(known))
    _typed(install, "migrate", str(moved))


def _forced_init(install: Any) -> None:
    with patch("scripts.deps_preflight.ensure", return_value=0):
        _typed(install, "init", "--force", "--target", "codex", "--profile", PROFILE, "--herdr", "no")


COMMANDS = (_update, _herdr_choice, _herdr_apply, _bundle_link, _bundle_unlink, _prune, _migrate, _uninstall)


def _entry_kept(install: Any, home: Path, command: Callable[[Any], None]) -> bool:
    """Whether a project install that starts before the first write of ``command`` is on record after both ended.

    The command writes once the install was refused the lock or has ended, so no slow install is missed."""
    project = home / command.__name__
    project.mkdir()
    arguments = argparse.Namespace(path=str(project), profile=PROFILE)
    refused_or_ended = threading.Event()

    def install_beside() -> None:
        try:
            install.install_project(arguments)
        finally:
            refused_or_ended.set()

    beside = threading.Thread(target=install_beside, daemon=True)
    save, lock = install._save_state, install._sync_lock

    def lock_that_tells_of_a_refusal() -> AbstractContextManager[None]:
        if threading.current_thread() is beside:
            try:
                with lock(blocking=False):
                    pass
            except BlockingIOError:
                refused_or_ended.set()
        return lock()

    def save_after_the_install_had_its_chance(state: dict[str, Any]) -> None:
        if beside.ident is None:
            beside.start()
            refused_or_ended.wait(SECONDS)
        save(state)

    with (
        patch.object(install, "_sync_lock", lock_that_tells_of_a_refusal),
        patch.object(install, "_save_state", save_after_the_install_had_its_chance),
    ):
        command(install)
        beside.join(SECONDS)
    return str(project.resolve()) in json.loads(install.STATE_JSON.read_text())["targets"].get("projects", {})


def _old_record_only_read(install: Any) -> bool:
    """Whether a command that only reads a record in the shape from before Codex reads it right and never writes it."""
    kept = install.STATE_JSON.read_text()
    record = json.loads(kept)
    record["targets"]["global"] = {"path": "/old", "profile": PROFILE}
    old = json.dumps(record)
    install.STATE_JSON.write_text(old)
    with redirect_stdout(StringIO()) as told:
        _typed(install, "--query")
    unwritten = install.STATE_JSON.read_text() == old
    install.STATE_JSON.write_text(kept)
    return unwritten and told.getvalue().startswith(f"{PROFILE} (global)\n")


def _old_connector_dropped(install: Any, home: Path) -> bool:
    """Whether an install takes an entry of the removed connector command off the record, names it and applies none."""
    folder = home / "old-tools"
    folder.mkdir()
    (folder / "connector.yml").write_text(f"base:\n  env:\n    OLD: {CONNECTOR}\n")
    record = json.loads(install.STATE_JSON.read_text())
    install.STATE_JSON.write_text(json.dumps({**record, "connectors": {CONNECTOR: {"path": str(folder)}}}))
    with redirect_stdout(StringIO()) as told:
        install.install_global(argparse.Namespace(profile=PROFILE, settings_profile="", install_target="codex"))
    return (
        "connectors" not in json.loads(install.STATE_JSON.read_text())
        and f"Connector '{CONNECTOR}' ({folder})" in told.getvalue()
        and CONNECTOR not in (home / ".codex" / "config.toml").read_text()
    )


def _only_its_own_removed(install: Any, home: Path) -> bool:
    """Whether an uninstall left a person's text and no entry of the global install."""
    left = [(home / written).read_text() == ABOVE + BELOW for written in WRITTEN.values()]
    return all(left) and json.loads(install.STATE_JSON.read_text())["targets"]["global"] == {}


def played(home: Path) -> bool:
    """Whether all of it holds for the installer of this process, whose own home must be ``home``."""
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
        return (
            all([_same_bytes(install, home, target) for target in WRITTEN])
            and _old_record_only_read(install)
            and _old_connector_dropped(install, home)
            and all(_entry_kept(install, home, command) for command in COMMANDS)
            and _only_its_own_removed(install, home)
            and _entry_kept(install, home, _forced_init)
        )


def held() -> bool:
    """Whether all of it holds in a new process that knows only an empty home and finds no command to run."""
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

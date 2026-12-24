"""Compares what a session's claude ai login folder serves with the folder it takes its instructions from."""

import os
from collections.abc import Mapping
from pathlib import Path

from hooks import config as hooks_config
from scripts import aicode_tokens
from scripts.claude_config import NATIVE_FOLDER, ROUTE_FOLDER, claude_home
from scripts.profiles import render

SERVED = (
    "CLAUDE.md",
    "CLAUDE.local.md",
    "settings.json",
    "keybindings.json",
    "rules",
    "commands",
    "agents",
    "hooks",
    "output-styles",
    "workflows",
    "themes",
)
SYNCED = "synced"
FOREIGN = "the folder of {name}"


def _source(home: Path, environ: Mapping[str, str]) -> Path:
    linked = (home / "CLAUDE.md").resolve().parent
    owner = render.owner(linked)
    if owner and not owner.startswith(NATIVE_FOLDER):
        return linked
    return claude_home({name: value for name, value in environ.items() if name != "CLAUDE_CONFIG_DIR"})


def _same(home: Path, source: Path, name: str) -> bool:
    if not (source / name).exists():
        return not os.path.lexists(home / name)
    return (home / name).resolve() == (source / name).resolve()


def _names(folder: Path) -> set[str]:
    return {path.name for path in folder.iterdir()} - {SYNCED} if folder.is_dir() else set()


def differences(environ: Mapping[str, str]) -> list[str]:
    """The entries the session's login folder serves that are not the ones of its source; none outside such a folder."""
    home = claude_home(environ)
    if not home.resolve().is_relative_to((Path(hooks_config.AGENTIHOOKS_HOME) / ROUTE_FOLDER).resolve()):
        return []
    agent = environ.get("AGENTIHOOKS_AGENT_NAME")
    if agent and home.parent.name != aicode_tokens.slug(agent):
        return [FOREIGN.format(name=home.parent.name)]
    source = _source(home, environ)
    skills = sorted(_names(source / "skills") | _names(home / "skills"))
    entries = [f"skills/{name}" for name in skills] + [f"plugins/{name}" for name in sorted(_names(source / "plugins"))]
    return [name for name in (*SERVED, *entries) if not _same(home, source, name)]


def main() -> int:
    found = differences(os.environ)
    print("\n".join(found) if found else "every entry is the one of its source")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())

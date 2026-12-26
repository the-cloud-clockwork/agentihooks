"""Compares what a session's claude ai login folder serves with the folder it takes its instructions from."""

import os
from collections.abc import Mapping
from pathlib import Path

from hooks import config as hooks_config
from scripts import aicode_tokens
from scripts import master_claude_login as login
from scripts.claude_config import MASTER_FOLDER, NATIVE_FOLDER, ROUTE_FOLDER, claude_home
from scripts.profiles import render
from scripts.routing import slot_text

FOREIGN = "the folder of {name}"
GONE = "the render of the profile {name} is gone"


def _main(environ: Mapping[str, str]) -> Path:
    return claude_home({name: value for name, value in environ.items() if name != "CLAUDE_CONFIG_DIR"})


def _source(home: Path, environ: Mapping[str, str]) -> Path:
    linked = (home / "CLAUDE.md").resolve().parent
    owner = render.owner(linked)
    if owner and not owner.startswith(NATIVE_FOLDER):
        return linked
    return _main(environ)


def _same(home: Path, source: Path, name: str) -> bool:
    if not (source / name).exists():
        return not os.path.lexists(home / name)
    return (home / name).resolve() == (source / name).resolve()


def _master(home: Path, environ: Mapping[str, str]) -> list[str]:
    profile = login.slot_profile(home)
    source = login.rendered_home(home) if profile else _main(environ)
    if source is None or not source.is_dir():
        return [GONE.format(name=profile)]
    return slot_text.stale(home, source)


def differences(environ: Mapping[str, str]) -> list[str]:
    """The entries the session's login folder serves that are not the ones of its source; none outside such a folder."""
    home, base = claude_home(environ), Path(hooks_config.AGENTIHOOKS_HOME).resolve()
    slot = home.resolve().parent
    if slot.parent == base and slot.name.startswith(MASTER_FOLDER):
        return _master(home, environ)
    if not home.resolve().is_relative_to((base / ROUTE_FOLDER).resolve()):
        return []
    agent = environ.get("AGENTIHOOKS_AGENT_NAME")
    if agent and home.parent.name != aicode_tokens.slug(agent):
        return [FOREIGN.format(name=home.parent.name)]
    source = _source(home, environ)
    served = (*slot_text.SERVED, *slot_text.entries(home, source))
    return [name for name in served if not _same(home, source, name)]


def main() -> int:
    found = differences(os.environ)
    print("\n".join(found) if found else "every entry is the one of its source")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())

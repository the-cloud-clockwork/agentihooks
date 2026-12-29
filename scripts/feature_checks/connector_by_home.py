"""Live check of the connector host: project rules reach a home that names the connector and, by the installation's
default, one that names none; the switch turns them off, the brain stays on its adapter, and no shipped profile names a
connector."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from hooks import config
from hooks.connectors import brain, contract, host
from hooks.connectors.host import Caller
from hooks.connectors.settings import settings
from hooks.context import profile_chain

NAME = "project-rules"
SWITCH = "AGENTIHOOKS_CONNECTORS"
RULE = "the rule of this check"


def _home(root: Path, connectors: dict[str, dict[str, int]]) -> Path:
    (root / "doctrine").mkdir(parents=True)
    (root / "doctrine" / "index.json").write_text(json.dumps({"docs": [], "connectors": connectors}))
    return root


def _said(home: Path, repository: Path, switch: str) -> str:
    """What the home's connectors say at a start with the installation's switch set so; the caller names no session, so
    nothing is kept of it."""
    caller = Caller(home, "", str(repository), "codex")
    with patch.dict(os.environ, {SWITCH: switch}):
        return "\n".join(text for _, text in host.ask(caller, contract.START, list(settings(home))).texts)


def by_home() -> bool:
    with TemporaryDirectory() as folder:
        root = Path(folder)
        repository = root / "repository"
        (repository / ".claude" / "rules").mkdir(parents=True)
        (repository / ".claude" / "rules" / "one.md").write_text(RULE)
        named, plain = _home(root / "named", {NAME: {}}), _home(root / "plain", {})
        told = [RULE in _said(home, repository, switch) for home, switch in ((named, ""), (plain, NAME))]
        silent = not _said(plain, repository, "") and not _said(named, repository, "off")
        by_default = SWITCH in os.environ or NAME in config.AGENTIHOOKS_CONNECTORS.split(",")
        adapter = not brain.served(Caller(plain, "", folder, "codex"))
    shipped = [(path.parent.name, path.parent) for path in profile_chain.BUILT_IN_PROFILES.rglob("profile.yml")]
    return all(told) and silent and by_default and adapter and bool(shipped) and not profile_chain.connectors(shipped)

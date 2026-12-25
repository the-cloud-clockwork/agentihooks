"""Live check of the connector host: a home that names the example connector gets the rules of a repository through it, a
home that names none gets nothing and keeps the brain on its adapter, and no shipped profile names a connector."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from hooks.connectors import brain, contract, host
from hooks.connectors.host import Caller
from hooks.connectors.settings import settings
from hooks.context import profile_chain

NAME = "project-rules"
RULE = "the rule of this check"


def _home(root: Path, connectors: dict[str, dict[str, int]]) -> Path:
    (root / "doctrine").mkdir(parents=True)
    (root / "doctrine" / "index.json").write_text(json.dumps({"docs": [], "connectors": connectors}))
    return root


def _said(home: Path, repository: Path) -> str:
    """What the home's connectors say at a start; the caller names no session, so nothing is kept of it."""
    caller = Caller(home, "", str(repository), "codex")
    return "\n".join(text for _, text in host.ask(caller, contract.START, list(settings(home))).texts)


def by_home() -> bool:
    with TemporaryDirectory() as folder:
        root = Path(folder)
        repository = root / "repository"
        (repository / ".claude" / "rules").mkdir(parents=True)
        (repository / ".claude" / "rules" / "one.md").write_text(RULE)
        named, plain = _home(root / "named", {NAME: {}}), _home(root / "plain", {})
        only_named = RULE in _said(named, repository) and not _said(plain, repository)
        adapter = not brain.served(Caller(plain, "", folder, "codex"))
    shipped = [(path.parent.name, path.parent) for path in profile_chain.BUILT_IN_PROFILES.rglob("profile.yml")]
    return only_named and adapter and bool(shipped) and not profile_chain.connectors(shipped)

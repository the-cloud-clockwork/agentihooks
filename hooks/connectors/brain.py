"""The brain among the connectors: today's adapter in agentihooks answers for it until a connector of that name serves
a home. What is here goes with that adapter."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hooks import config
from hooks.connectors.settings import settings

if TYPE_CHECKING:
    from hooks.connectors.host import Caller

NAME = "brain"
SHARED, DIRECT = "mcp__agentihooks__", "mcp__agentibrain__"
OWN = frozenset({"brain_refresh", "brain_status"})


def direct_name(tool: str) -> str:
    """A brain tool of the shared server by its name on the direct server; any other name, OWN's too, as it is."""
    name = tool.removeprefix(SHARED)
    if name == tool or name in OWN or not name.startswith(f"{NAME}_"):
        return tool
    return DIRECT + name.removeprefix(f"{NAME}_")


def served(caller: Caller | None = None) -> bool:
    """Whether a brain connector that loads serves this home, by default the home of the running session."""
    from hooks.context.doctrine_triggers import session_home

    if NAME not in settings(caller.home if caller else session_home()):
        return False
    from hooks.connectors import host

    return host.loads(NAME)


def feed_file() -> Path:
    """Where the brain connector keeps the feed it last read well; it leaves the file alone while the brain is away."""
    source = config.BRAIN_URL.strip() or str(Path(config.BRAIN_SOURCE_PATH).expanduser())
    name = hashlib.sha256(json.dumps([source, "feed"]).encode()).hexdigest()
    return Path(config.AGENTIHOOKS_HOME) / "brain" / "connector" / f"{name}.json"


def brain_id() -> str:
    from hooks._brain_http import brain_http_enabled
    from hooks.config import BRAIN_SOURCE_PATH, BRAIN_SOURCE_TYPE, BRAIN_URL
    from scripts.swarm_v2.keyspace import brain_identity

    try:
        if brain_http_enabled():
            return brain_identity(url=BRAIN_URL)
    except ValueError:
        return "invalid"
    return brain_identity(path=BRAIN_SOURCE_PATH) if BRAIN_SOURCE_TYPE == "file" else "none"


def left_out(caller: Caller) -> str:
    """Why the brain connector this home names does not load; empty when it does or the home names none."""
    if NAME not in settings(caller.home):
        return ""
    from hooks.connectors import contract, discovery

    try:
        discovery.load(NAME)
    except contract.ConnectorError as exc:
        return str(exc)
    return ""


def status(caller: Caller) -> dict[str, Any]:
    if served(caller):
        from hooks.connectors import host

        return host.status(caller, NAME)
    from hooks.context.brain_adapter import get_status  # pyright: ignore[reportUnknownVariableType]

    return get_status()  # pyright: ignore[reportUnknownVariableType]


def refresh(caller: Caller) -> bool:
    """Read the brain again; whether it said anything. ConnectorError names a connector that failed."""
    if served(caller):
        from hooks.connectors import contract, host

        said = host.ask(caller, contract.REFRESH, [NAME])
        if NAME in said.faults:
            raise contract.ConnectorError(f"connector {NAME!r} failed: {said.faults[NAME]}")
        return bool(said.texts)
    from hooks.context.brain_adapter import force_refresh

    return force_refresh()

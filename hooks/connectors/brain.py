"""The brain among the connectors: its names, its identity and what the manual brain command asks of it."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hooks import config
from hooks.connectors.settings import settings

if TYPE_CHECKING:
    from collections.abc import Callable

    from hooks.connectors.contract import Event
    from hooks.connectors.host import Caller

NAME = "brain"
NAMES = frozenset({NAME, "agentibrain"})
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
    from hooks.connectors.host import connector_settings

    told = connector_settings()
    source = told["BRAIN_URL"].strip() or str(Path(told["BRAIN_SOURCE_PATH"]).expanduser())
    name = hashlib.sha256(json.dumps([source, "feed"]).encode()).hexdigest()
    return Path(config.AGENTIHOOKS_HOME) / "brain" / "connector" / f"{name}.json"


def brain_id() -> str:
    from hooks._brain_http import brain_http_enabled
    from hooks.connectors.host import connector_settings
    from scripts.swarm_v2.keyspace import brain_identity

    told = connector_settings()
    try:
        if brain_http_enabled():
            return brain_identity(url=told["BRAIN_URL"])
    except ValueError:
        return "invalid"
    return brain_identity(path=told["BRAIN_SOURCE_PATH"]) if told["BRAIN_SOURCE_TYPE"] == "file" else "none"


def status(caller: Caller) -> dict[str, Any]:
    from hooks.connectors import host
    from hooks.context import brain_routes
    from hooks.context.project_cache import cache_scope_mismatch_total

    return {
        **host.status(caller, NAME),
        brain_routes.FAILURES: brain_routes.failures(os.environ),
        "cache_scope_mismatch_total": cache_scope_mismatch_total(),
    }


def refresh(caller: Caller) -> bool:
    """Read the brain again; whether it said anything. ConnectorError names a connector that failed or is missing."""
    from hooks.connectors import contract, discovery, host

    discovery.load(NAME)
    said = host.ask(caller, contract.REFRESH, [NAME])
    if NAME in said.faults:
        raise contract.ConnectorError(f"connector {NAME!r} failed: {said.faults[NAME]}")
    return bool(said.texts)


def _write(event: Event) -> None:
    from hooks.context.brain_writer_hook import write_markers  # pyright: ignore[reportUnknownVariableType]

    write_markers(event.session, event.transcript, last_message=event.message)


def ending() -> Callable[[Event], None] | None:
    """What keeps the markers of a turn that ended, None while the writer is off."""
    from hooks.connectors.host import connector_settings

    return _write if connector_settings()["BRAIN_WRITER_ENABLED"] else None

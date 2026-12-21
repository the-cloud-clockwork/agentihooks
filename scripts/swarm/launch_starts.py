"""agentihooks swarm <slug> launches: each current agent's acknowledged hive and launch time, read through the public
events reader, or a seat's own record when its launch has no acknowledgement."""

import argparse
import json
from typing import Any

from scripts.events import factory
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.hive import execution_stop
from scripts.swarm.prompt import SEATS  # pyright: ignore[reportUnknownVariableType]
from scripts.swarm.store import AgentRecord

STARTED = "execution.started"
ACKNOWLEDGED = "acknowledged start"
SEAT_RECORD = "seat record"


def _data(event: Envelope) -> dict[str, Any]:
    """The event's data with its keys typed."""
    return event.data  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def _own(event: Envelope, slug: str, agent: AgentRecord) -> bool:
    """True when the acknowledgement is the started event of the agent's own execution."""
    data = _data(event)
    found = (event.type, event.swarm, event.key, event.version, data.get("name"), data.get("task"))
    return found == (STARTED, slug, agent.execution_id, agent.generation, agent.name, agent.task)


def _unacknowledged(agent: AgentRecord) -> dict[str, Any]:
    """A seat's row from its own record; a worker's row stays null so its missing acknowledgement shows."""
    if agent.lane not in SEATS:
        return {"agent": agent.name, "hive": None, "launched_at": None, "source": None}
    target: dict[str, Any] = agent.runtime_target  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    hive: str | None = agent.hive or target.get("host_id") or None
    return {"agent": agent.name, "hive": hive, "launched_at": agent.launched_at or None, "source": SEAT_RECORD}


def _row(bus: Bus, slug: str, agent: AgentRecord) -> dict[str, Any]:
    """The agent's report row from its own execution's acknowledgement, else from _unacknowledged."""
    event = execution_stop.started(bus, slug, agent.name, agent.generation)
    if event is None or not _own(event, slug, agent):
        return _unacknowledged(agent)
    data = _data(event)
    launched_at = data.get("launched_at", event.time)
    return {"agent": agent.name, "hive": data.get("hive"), "launched_at": launched_at, "source": ACKNOWLEDGED}


def command(store: Any, args: argparse.Namespace) -> None:
    """Print one row per current agent ordered by name; a failed read prints nothing and still closes the bus."""
    agents: list[AgentRecord] = store.agents(args.slug)
    bus = factory.open_bus(BusConfig.from_environ())
    try:
        rows = [_row(bus, args.slug, agent) for agent in sorted(agents, key=lambda agent: agent.name)]
    finally:
        bus.close()
    print(json.dumps(rows))

"""The live agents step of the tick wrapper: the pass live agent set, stored right after page relay for the steps
that read it, so none of them waits on the stall watch."""

from typing import Any

from scripts.tick import registry
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, pass_domains
from scripts.tick.steps.host import Get, held, listed


def _live_agents(cli: Any, get: Get) -> list[str]:
    """Store the live agent names of the pass: the runtime's live names and every agent outside the local runtime,
    listing the unfinished agents itself when page relay stored none."""
    agents = get("agents")
    if agents is None:
        agents = listed(get("store"), get("slug"))
    get("box")["live"] = get("runtime").live_names() | {
        agent.name for agent in agents if agent.runtime_backend != "local"
    }
    return []


registry.register(
    CallStep(
        "live agents",
        "wrapper relay",
        held(_live_agents),
        needs=frozenset({"page relay"}),
        reads=pass_domains("agents"),
        writes=pass_domains("live"),
        lane=Lane("tick"),
        effects=frozenset(),
        feature="tick-live-set-step",
    )
)

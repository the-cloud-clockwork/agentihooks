"""Live check of the expert launch pin: every working expert of every swarm that is not stopped runs Claude Code on
the Fable model at the effort of its lineage. It prints one line per expert and never an account or a credential."""

import sys
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Protocol

from scripts.swarm import expert_launch, expert_lineage
from scripts.swarm.store import SwarmError

if TYPE_CHECKING:
    from scripts.swarm.store import AgentRecord

PIN = f"{expert_launch.HARNESS} {expert_launch.MODEL}"
UNKNOWN = "unknown effort"
RUNS = "{slug} expert {name} runs {harness} {model} at {effort}"
OFF = f"FAIL: {{line}}, off the pin {PIN} at its lineage's {{saved}}"
NONE = "no working expert"


class Fleet(Protocol):
    """What the check reads of the swarm store: the swarms, each one's state and its agent records."""

    def slugs(self) -> Iterable[str]: ...

    def config(self, slug: str) -> Any: ...

    def agents(self, slug: str) -> Iterable["AgentRecord"]: ...


def _runs(store: Fleet, slug: str) -> bool:
    """Whether the swarm has saved settings and is not stopped; one listed without them is being made or removed."""
    try:
        return store.config(slug).state != "stopped"
    except SwarmError:
        return False


def experts(store: Fleet) -> list[tuple[str, "AgentRecord"]]:
    """Each working expert with its swarm, over the saved swarms that are not stopped, in swarm then name order."""
    return [
        (slug, agent)
        for slug in sorted(store.slugs())
        if _runs(store, slug)
        for agent in sorted(store.agents(slug), key=lambda found: found.name)
        if agent.lane == expert_launch.LANE and agent.state == "working"
    ]


def saved(store: Fleet, slug: str, agent: "AgentRecord") -> str:
    """The effort saved with the expert's lineage; a swarm without that lineage answers an unknown effort."""
    try:
        return expert_lineage.get(store, slug, agent.task).effort
    except SwarmError:
        return UNKNOWN


def pinned(agent: "AgentRecord", effort: str) -> bool:
    """Whether the launch recorded for the agent is the expert pin at its lineage's effort."""
    return agent.effort == effort and expert_launch.on_pin(agent.harness, agent.model, agent.effort)


def main(store: Fleet | None = None) -> int:
    if store is None:
        from scripts.swarm.store import RedisStore, redis_client  # pyright: ignore[reportUnknownVariableType]

        store = RedisStore(redis_client())
    found = experts(store)
    failed = 0
    for slug, agent in found:
        line = RUNS.format(slug=slug, name=agent.name, harness=agent.harness, model=agent.model, effort=agent.effort)
        effort = saved(store, slug, agent)
        if pinned(agent, effort):
            print(line)
        else:
            failed = 1
            print(OFF.format(line=line, saved=effort))
    if not found:
        print(NONE)
    return failed


if __name__ == "__main__":
    sys.exit(main())

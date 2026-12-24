"""Ends the running session of a master or slave whose record is finished, so a start is never refused because its
predecessor is still running."""

from collections.abc import Sequence
from typing import Any

from scripts.swarm import operator_grace, reaper, retire_watch
from scripts.swarm.store import AgentRecord, RedisStore


def end(store: RedisStore, slug: str, runtime: Any, agents: Sequence[AgentRecord], now_ms: int) -> set[str]:
    """End the session of each finished agent whose seat no unfinished one of ``agents`` holds, unless the operator
    still talks to it, and return the names still running. A session on another hive runs until that hive answers."""
    held = {agent.seat for agent in agents if agent.state != "finished"}
    live: set[str] = runtime.live_names()
    finished = [a for a in agents if a.state == "finished" and a.name in live and a.seat not in held]
    if not finished:
        return set()
    for agent in finished:
        if operator_grace.keeps(store, slug, agent, True, now_ms):
            continue
        if not retire_watch.retire_unless_gone(store, runtime, agent, reaper.scratch_homes(slug, agent.task), now_ms):
            retire_watch.failed(store, slug, agent.name, runtime.refusal(agent), now_ms)  # pyright: ignore[reportUnknownMemberType]
    still: set[str] = runtime.live_names()
    return still & {agent.name for agent in finished}

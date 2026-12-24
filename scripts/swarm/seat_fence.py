"""The masters a start replaced while they were silent, kept by name in one hash per swarm. Every door a master works
through, its ledger writes, inbox, swarm commands and tool calls, asks `refusal` first, so a master whose host comes
back does nothing more as master and is told to end its session."""

import os
from typing import Any, cast

from scripts.swarm.keyspace import ROOT
from scripts.swarm.naming import NameRegistry, lane_of

KEY = "superseded-masters"
SWITCH = "AGENTIHOOKS_MASTER_FENCE"
OFF = "off"
MASTER = "master"
REPLACED = (
    "{name} went silent and another master took the front door seat of swarm {slug}, so its ledger writes, inbox reads "
    "and launches are refused. End this session now: run no other tool and end your turn. Only the operator brings this "
    "master back, with agentihooks swarm {slug} master up --last from another terminal."
)


def key(slug: str) -> str:
    """The hash of the swarm's replaced masters: name to the time each one lost its seat."""
    return f"{ROOT}:swarm:{slug}:{KEY}"


def mark(redis: Any, slug: str, name: str, at: int) -> None:
    """Record that ``name`` lost the front door seat of ``slug`` at ``at``."""
    redis.hset(key(slug), name, at)


def lift(redis: Any, slug: str, name: str) -> bool:
    """Forget that ``name`` was replaced; whether it was."""
    return bool(redis.hdel(key(slug), name))


def replaced(redis: Any, slug: str, name: str) -> bool:
    """Whether another master took the front door seat of ``slug`` from ``name``."""
    return bool(redis.hexists(key(slug), name))


def refusal(redis: Any, name: str, slug: str = "") -> str:
    """The text that refuses a replaced master and tells it to end, empty for every other caller. The swarm is the one
    that named the master, whichever swarm its command is for; ``slug`` stands in for a name no swarm registered."""
    if lane_of(name) != MASTER or os.environ.get(SWITCH) == OFF:
        return ""
    names: Any = cast(Any, NameRegistry)(redis)
    current: str = names.resolve(name)
    own: str = names.slug_of(current) or slug
    if not own or not replaced(redis, own, current):
        return ""
    return REPLACED.format(name=current, slug=own)

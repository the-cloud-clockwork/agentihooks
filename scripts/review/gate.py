import argparse
from collections.abc import Callable
from typing import cast

from scripts.swarm import queue_exit
from scripts.swarm.store import AgentRecord, RedisStore


def queue_admit(
    store: RedisStore,
    args: argparse.Namespace,
    agent: AgentRecord | None,
    head: str,
    intent: Callable[[RedisStore, argparse.Namespace, AgentRecord, str], None],
) -> None:
    """Admit a head to the merge queue: the claimant's intent check, then a fresh last group run."""
    if agent is not None:
        intent(store, args, agent, head)
    require_fresh = cast(Callable[[str, str], None], queue_exit.require_fresh)
    return require_fresh(args.url, head)

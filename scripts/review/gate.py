import argparse
import os
from collections.abc import Callable
from typing import cast

from scripts.gates import log as gate_log
from scripts.gates.base import Who
from scripts.review import record
from scripts.swarm import queue_exit
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError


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


def require_author(store: RedisStore, slug: str, agent: AgentRecord, commit: str) -> None:
    if not record.commit_of(commit):
        return
    if reason := record.author_refusal(store, slug, commit, agent.name):
        enforced = os.environ.get("AGENTIHOOKS_REVIEW_AUTHOR_MODE", "observe") == "enforce"
        who = Who(name=agent.name, swarm=slug, task=agent.task)
        gate_log.append(slug, gate_log.Row.of("author-read", "deny" if enforced else "observe", who, "Bash", reason))
        if enforced:
            raise SwarmError(reason)

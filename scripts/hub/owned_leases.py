"""Claim lease renewal for the agents the hub owns, which the tick reap pass leaves out of its judging."""

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

from scripts.events.config import BusConfig
from scripts.swarm.store import AgentRecord

RENEW_INTERVAL_MS = 2 * 60 * 1000


def renew(store: Any, slug: str, legacy: Sequence[AgentRecord], lease_ms: int) -> None:
    """Renew the claim lease of every agent of the swarm outside ``legacy``.

    Its hive published its execution start, so the reap pass leaves it to the hub and only this renewal keeps its claim
    past the first lease. A finished agent is left out so its claim lapses and its task can be claimed again. A claim
    naming another agent, or one already lapsed, is left alone; the memory bus backend owns no agent.
    """
    if BusConfig.from_environ().backend == "memory":
        return
    judged = {agent.name for agent in legacy}
    for agent in store.agents(slug):
        if agent.name not in judged and agent.state != "finished":
            store.refresh(slug, agent.task, agent.name, lease_ms)


@dataclass
class Renewal:
    """Keep every unfinished agent's claim lease fresh on its own timer, at most once every ``RENEW_INTERVAL_MS``.

    Called from the pass's step hook, so it runs whether or not the reap step this pass ever starts: a step an
    earlier lane left still queued when its lane ended never judges anything, and its claim would otherwise only
    outlive one lease. Unlike ``renew``, it tells a hub owned agent from a legacy one by its execution id, never by
    asking the hive's bus for each agent, so it costs one store read and no per agent lookup; a legacy agent reap
    has not yet judged keeps its claim a little longer under it, same as a hub owned one, until reap drops it,
    which releases the claim itself rather than waiting on its lease. A failed renewal is logged and left for the
    next call, never raised into the step that triggered it. ``revoke`` stops every later call once the pass gives
    up its tick lock, including one still queued on a worker thread that outlives the pass.
    """

    store: Any
    slug: str
    lease_ms: int
    clock: Callable[[], int]
    lock: Lock = field(default_factory=Lock)
    revoked: bool = False
    renewed: int | None = None

    def __call__(self) -> None:
        with self.lock:
            if self.revoked:
                return
            at = self.clock()
            if self.renewed is not None and 0 <= at - self.renewed < RENEW_INTERVAL_MS:
                return
            self.renewed = at
        try:
            self._renew()
        except Exception as exc:
            print(f"owned claim lease renewal failed, retrying next call: {exc}", file=sys.stderr)

    def _renew(self) -> None:
        if BusConfig.from_environ().backend == "memory":
            return
        for agent in self.store.agents(self.slug):
            if agent.execution_id and agent.state != "finished":
                self.store.refresh(self.slug, agent.task, agent.name, self.lease_ms)

    def revoke(self) -> None:
        """Stop every later call from renewing."""
        with self.lock:
            self.revoked = True

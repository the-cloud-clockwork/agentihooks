"""Claim lease renewal for the agents the hub owns, which the tick reap pass leaves out of its judging."""

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from scripts.events.config import BusConfig
from scripts.swarm import agent_reads
from scripts.swarm.store import AgentRecord

RENEW_INTERVAL_S = 2 * 60.0


def renew(store: Any, slug: str, legacy: Sequence[AgentRecord], lease_ms: int) -> None:
    """Renew the claim lease of every agent of the swarm outside ``legacy`` whose claim has under half a lease left.

    Its hive published its execution start, so the reap pass leaves it to the hub and only this renewal and the pass's
    own ``Renewal`` keep its claim past the first lease. A finished agent is left out so its claim lapses and its task
    can be claimed again. A claim naming another agent, or one already lapsed, is left alone; the memory bus backend
    owns no agent.
    """
    if BusConfig.from_environ().backend == "memory":
        return
    judged = {agent.name for agent in legacy}
    listed = agent_reads.listed(store, slug)
    owned = [agent for agent in listed if agent.name not in judged and agent.state != "finished"]
    for agent in _due(store, slug, owned, lease_ms):
        store.refresh(slug, agent.task, agent.name, lease_ms)


def _due(store: Any, slug: str, owned: list[AgentRecord], lease_ms: int) -> list[AgentRecord]:
    """Those of ``owned`` whose claim names them and has under half of ``lease_ms`` left, read in one round trip."""
    if not owned:
        return []
    with store.redis.pipeline(transaction=False) as pipe:
        for agent in owned:
            pipe.get(store.key(slug, "claim", agent.task))
            pipe.pttl(store.key(slug, "claim", agent.task))
        found = pipe.execute()
    claims = zip(owned, found[::2], found[1::2], strict=True)
    return [agent for agent, holder, left_ms in claims if holder == agent.name and left_ms < lease_ms // 2]


@dataclass
class Renewal:
    """Renew every unfinished agent's claim lease, told apart from a finished one by its own state, and a hub owned
    agent from a legacy one only by whether it carries an execution id, never by asking the hive's bus for each
    agent: one store read, no per agent lookup. A legacy agent reap has not yet judged keeps its claim a little
    longer under it, same as a hub owned one, until reap drops it, which releases the claim itself rather than
    waiting on its lease. Meant to run on its own thread, independent of every pass step, so a step's own budget clock
    never runs while a renewal is in progress. A failed renewal is logged and left for its next call, never raised.
    ``revoke`` stops it before its next agent, and keeps every later call from starting at all.
    """

    store: Any
    slug: str
    lease_ms: int
    revoked: bool = False

    def __call__(self) -> None:
        if self.revoked:
            return
        try:
            self._renew()
        except Exception as exc:
            print(f"owned claim lease renewal failed, retrying next call: {exc}", file=sys.stderr)

    def _renew(self) -> None:
        if BusConfig.from_environ().backend == "memory":
            return
        for agent in self.store.agents(self.slug):
            if self.revoked:
                return
            if agent.execution_id and agent.state != "finished":
                self.store.refresh(self.slug, agent.task, agent.name, self.lease_ms)

    def revoke(self) -> None:
        """Stop this call before its next agent, and keep every later call from starting at all."""
        self.revoked = True


@dataclass
class Running:
    """A ``Renewal`` renewing on a thread of its own, started by ``start``, until ``stop`` ends it.

    ``stop`` only signals: it never joins a thread and never raises, so ending a pass never waits for a renewal
    and never fails because of one. A refresh already sent when ``stop`` runs lands late if at all; it only extends
    a claim its own agent still holds (``RedisStore.refresh``'s own holder check), so a late one is harmless, and
    every thread here is a daemon that runs out on its own once it next wakes or returns from a slow call.
    """

    renewal: Renewal
    interval: Any

    def stop(self) -> None:
        """Signal the renewal and its interval to stop; returns at once, whether or not either has."""
        self.renewal.revoke()
        self.interval.signal_stop()


def start(store: Any, slug: str, lease_ms: int) -> Running:
    """Renew every unfinished agent's claim lease of ``slug`` now, on its own short daemon thread, then every
    ``RENEW_INTERVAL_S`` on the thread of the ``Interval`` that calls it, until ``Running.stop`` ends it. Starting
    this never waits on a renewal, slow or not, and neither does any pass step.
    """
    from threading import Thread

    from scripts.scheduler.process_interval import Interval

    renewal = Renewal(store, slug, lease_ms)
    Thread(target=renewal, daemon=True).start()
    interval = Interval(renewal, every=RENEW_INTERVAL_S)
    interval.start()
    return Running(renewal, interval)

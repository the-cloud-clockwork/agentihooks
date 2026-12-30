from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

from scripts.inbox import exits
from scripts.inbox.seats import seat_address
from scripts.inbox.store import InboxStore
from scripts.swarm import master_retire, operator_grace, outage, reaper
from scripts.swarm.store import MASTER, RedisStore

if TYPE_CHECKING:
    from scripts.swarm.tick import Ledger, Runtime

IDLE_LIMIT = "the swarm idle limit"


def retire_idle_master(
    slug: str, store: RedisStore, ledger: Ledger, runtime: Runtime, rows: dict, now_ms: int
) -> list[str]:
    agents = store.agents(slug)
    if not agents or any(a.lane != MASTER for a in agents) or outage.open_records(slug):
        return []
    inbox = InboxStore(store.redis)
    events = ledger.events(slug)
    last_event = max((e.get("at", 0) for e in events), default=0)
    limit = float(os.environ.get("AGENTIHOOKS_MASTER_IDLE_HOURS", "6")) * 60 * 60 * 1000
    actions = []
    for agent in agents:
        seat = agent.seat or seat_address(slug, MASTER)
        held_for = master_retire.reason(store, slug, agent.name)
        if held_for not in {"", IDLE_LIMIT}:
            continue
        if held_for != IDLE_LIMIT and (
            now_ms - max(agent.launched_at or agent.started_at, last_event) <= limit
            or runtime.status(agent) not in {"idle", "done"}
            or _mail_waits(store, seat, agent.name)
        ):
            continue
        live = agent.name in runtime.live_names()
        if operator_grace.keeps(store, slug, agent, live, now_ms):
            continue
        if held := master_retire.hold(store, slug, agent, IDLE_LIMIT, live, now_ms):
            store.redis.set(store.key(slug, "master-retired-tasks"), json.dumps(list(rows)))
            actions.append(held)
            continue
        if not runtime.retire(agent, homes=reaper.scratch_homes(slug, agent.task)):
            actions.append(f"could not retire {agent.name}, retrying next tick")
            continue
        store.memory.add_recap(
            seat,
            agent.name,
            MASTER,
            "Master retired after the swarm idle limit; no workers or pending messages remained.",
            now_ms,
        )
        exits.settle(inbox, agent.name, seat, "retired after the swarm idle limit")
        store.drop_agent(slug, agent.name)
        store.redis.set(store.key(slug, "master-retired-tasks"), json.dumps(list(rows)))
        actions.append(f"retired {agent.name} after the swarm idle limit")
    return actions


def _mail_waits(store: RedisStore, *addresses: str) -> bool:
    worlds = InboxStore(store.redis).worlds()
    return any(world.pending_items(address) for world in worlds for address in addresses)


def sleeping(slug: str, store: RedisStore, rows: dict, write: bool = True) -> bool:
    previous = store.redis.get(store.key(slug, "master-retired-tasks"))
    if previous is None:
        return False
    if set(rows).difference(json.loads(previous)):
        if write:
            store.redis.delete(store.key(slug, "master-retired-tasks"))
        return False
    return not _mail_waits(store, seat_address(slug, MASTER))

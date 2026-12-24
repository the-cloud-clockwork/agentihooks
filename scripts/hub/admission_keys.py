"""The store keys each step of a hub admission reads or writes, so a step asks for all of them in one read. A key left out
here is read when it is needed, which costs the claim one more request."""

from collections.abc import Iterable
from typing import Any

from scripts.codex_session.binding import PUBLISHING
from scripts.events.redis_state import RedisStateStore
from scripts.hive import registry
from scripts.inbox import seats
from scripts.swarm import expert_lineage, fencing, preempt
from scripts.swarm.store import PREFIX
from scripts.tick.adapters.records_redis import META, fence_key

CLAIM_REFUSED = "claim-refused"
REFUSAL_HOLD = "spawn-refusal-hold"
INDEX = f"{PREFIX}:index"
AGENTS = ("config", "agents", "desired-routes")
CLAIMED = ("hosts", "state-since", "launch-assignments", "launch-checks", fencing.LEASE_CACHE, PUBLISHING)
PRIMED = ("history", "launch-assignments", "launch-failure-harness")


def claiming(offer: str) -> str:
    """The key naming the hive whose admission of the offer is still claiming."""
    return f"{offer}:claiming"


def _state(store: Any, bucket: str) -> list[str]:
    return RedisStateStore(store.redis, bucket).keys


def _agents(store: Any, slug: str) -> list[str]:
    """What the list of a swarm's agents with their executions is read from."""
    fenced = [fence_key(slug, part) for part in (META, "executions")]
    return [*(store.key(slug, part) for part in AGENTS), *fenced]


def _hive(store: Any, hive: str) -> list[str]:
    return [registry.key(hive), *_state(store, f"hive-{hive}")]


def judged(store: Any, slug: str, request: dict[str, Any], offer: str) -> list[str]:
    """What the checks of an offer before the hive's turn read."""
    task, hive = request["task"], request["hive"]
    held = [store.key(slug, "claim", task), store.key(slug, REFUSAL_HOLD, task, hive)]
    refused = store.key(slug, CLAIM_REFUSED, task)
    return [offer, *_hive(store, hive), *_agents(store, slug), *held, refused, INDEX]


def counted(store: Any, slugs: Iterable[str], request: dict[str, Any], offer: str) -> list[str]:
    """What the count of a hive's agents over every swarm reads."""
    experts = (expert_lineage.ACTIVE, expert_lineage.LINEAGES)
    swarms = [key for slug in slugs for key in (*_agents(store, slug), *(store.key(slug, part) for part in experts))]
    return [offer, claiming(offer), INDEX, *_hive(store, request["hive"]), *_state(store, fencing.BUCKET), *swarms]


def claimed(store: Any, slug: str, task: str, offer: str) -> list[str]:
    """What a claim with its execution and launch check reads, and so what must not move before it is stored."""
    claim = store.key(slug, "claim", task)
    fenced = [fence_key(slug, part) for part in (*fencing.LOADED, "revision", "log")]
    own = [store.key(slug, part) for part in (*AGENTS, *CLAIMED)]
    seat = store.key(slug, "handoff-seat", task)
    return [claim, f"{claim}:generation", claiming(offer), seat, *own, *fenced, *_state(store, fencing.BUCKET)]


def primed(store: Any, slug: str, task: str) -> list[str]:
    """What the task of a claimed agent is primed from."""
    handoff = [store.key(slug, part, task) for part in ("handoff", "handoff-envelope")]
    return [*handoff, *_agents(store, slug), *(store.key(slug, part) for part in PRIMED), store.culture.key(slug)]


def kept(store: Any, slug: str, task: str, seat: str, name: str, offer: str) -> list[str]:
    """What the last write of an admission reads and changes."""
    held: seats.SeatRegistry = store.seats
    taken = [held.key(seat), f"{held.key(seat)}:history", f"{seats.PREFIX}-of:{name}"]
    listed = [held.seat_index(slug), held.unsettled_key(slug)]
    moved = [store.key(slug, *part, "transfers") for part in ((), ("at",), (f"task:{task}",))]
    waits = [store.key(slug, part, task) for part in (preempt.EPISODE, preempt.LANE, CLAIM_REFUSED)]
    return [offer, claiming(offer), store.key(slug, "pending-lives"), *taken, *listed, *moved, *waits]

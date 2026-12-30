"""The store keys each step of a hub admission reads or writes, so a step asks for all of them in one read. A key left out
here is read when it is needed, which costs the claim one more request."""

from collections.abc import Iterable
from typing import Any

from scripts.codex_session.binding import PUBLISHING
from scripts.events.redis_state import RedisStateStore
from scripts.hive import hive_state, lane_places, registry
from scripts.inbox import seats
from scripts.swarm import expert_lineage, fencing, name_state, preempt
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import PREFIX
from scripts.swarm_v2 import masters
from scripts.tick.adapters.records_redis import META, fence_key

CLAIM_REFUSED = "claim-refused"
REFUSAL_HOLD = "spawn-refusal-hold"
INDEX = f"{PREFIX}:index"
LAUNCHES = f"{ROOT}:launch-slots"
AGENTS = ("config", "agents", "desired-routes")
CLAIMED = ("hosts", "state-since", "launch-assignments", "launch-checks", fencing.LEASE_CACHE, PUBLISHING)
PRIMED = ("history", "launch-assignments", "launch-failure-harness")
LANE_PLACES = (lane_places.DECISION, lane_places.HISTORY, preempt.WAITING)


def claiming(offer: str) -> str:
    """The key naming the hive whose admission of the offer is still claiming."""
    return f"{offer}:claiming"


def _state(store: Any, bucket: str) -> list[str]:
    return RedisStateStore(store.redis, bucket).keys


def _agents(store: Any, slug: str) -> list[str]:
    """What the list of a swarm's agents with their executions is read from."""
    fenced = [fence_key(slug, part) for part in (META, "executions")]
    return [*(store.key(slug, part) for part in AGENTS), *fenced]


def listed(store: Any, slug: str) -> list[str]:
    """The lists a swarm's agents are read whole from."""
    return [store.key(slug, "agents"), store.key(slug, "desired-routes"), fence_key(slug, "executions")]


def hive(store: Any, asking: str) -> list[str]:
    """What the record of a hive is read from."""
    return [registry.key(asking), *_state(store, f"hive-{asking}")]


def judged(store: Any, slug: str, request: dict[str, Any], offer: str) -> list[str]:
    """What the checks of an offer before the hive's turn read."""
    task, asking = request["task"], request["hive"]
    held = [store.key(slug, "claim", task), store.key(slug, REFUSAL_HOLD, task, asking)]
    refused, sessions = store.key(slug, CLAIM_REFUSED, task), f"{registry.key(asking)}:sessions"
    ended = [store.key(slug, "handoff-envelope", task), store.key(slug, "history")]
    ended += [fence_key(slug, part) for part in (fencing.BY_NAME, fencing.ARCHIVED_NAMES, fencing.ARCHIVE)]
    return [offer, *hive(store, asking), sessions, *_agents(store, slug), *held, refused, *ended, INDEX]


def counted(store: Any, slugs: Iterable[str], request: dict[str, Any], offer: str) -> list[str]:
    """What the count of a hive's agents over every swarm reads."""
    swarms = [key for slug in slugs for key in (*_agents(store, slug), *expert_lineage.running_keys(store, slug))]
    return [offer, claiming(offer), INDEX, *hive(store, request["hive"]), *_state(store, fencing.BUCKET), *swarms]


def accounts(store: Any, slugs: Iterable[str]) -> list[str]:
    """What the account rows with the live masters of the swarms are read from. The lists of hives and of started
    launches, which name most of it, are read here."""
    hives, launches = hive_state.index(store.redis), store.redis.smembers(LAUNCHES)
    reports = [f"{registry.key(each)}:{part}" for each in hives for part in ("sessions", "quota")]
    recorded = [key for each in hives for key in hive(store, each)]
    started = [f"{ROOT}:launch-slot:{execution}" for execution in launches]
    listed = [INDEX, LAUNCHES, *_state(store, f"hive-{hive_state.INDEX}"), *_state(store, fencing.BUCKET)]
    swarms = [key for slug in slugs for key in (*_agents(store, slug), *_masters(store, slug))]
    return [*listed, *reports, *recorded, *started, *swarms]


def _masters(store: Any, slug: str) -> list[str]:
    """What the names in a swarm's first master seats are read from."""
    seated = [store.seats.key(address) for address in masters.seats(slug, masters.DEFAULT_COUNT)]
    return [masters.MasterSeats(store.redis).key(slug), store.key(slug, "master-retire-requests"), *seated]


def claimed(store: Any, slug: str, task: str, offer: str) -> list[str]:
    """What a claim with its execution and launch check reads, and so what must not move before it is stored."""
    claim = store.key(slug, "claim", task)
    fenced = [fence_key(slug, part) for part in (*fencing.LOADED, "revision", "log")]
    own = [store.key(slug, part) for part in (*AGENTS, *CLAIMED, "successor-admission:total")]
    seat = store.key(slug, "handoff-seat", task)
    lane = [store.key(slug, part) for part in LANE_PLACES]
    states = [*_state(store, fencing.BUCKET), *_state(store, name_state.BUCKET)]
    return [claim, f"{claim}:generation", claiming(offer), seat, *own, *lane, *fenced, *states]


def handed(store: Any, slug: str, task: str, seat: str, name: str, offer: str) -> list[str]:
    """What the task of a claimed agent is primed from, and what the last write of its admission changes."""
    primed = [store.key(slug, part, task) for part in ("handoff", "handoff-envelope")]
    primed += [*_agents(store, slug), *(store.key(slug, part) for part in PRIMED), store.culture.key(slug)]
    held: Any = store.seats
    taken = [held.key(seat), f"{held.key(seat)}:history", f"{seats.PREFIX}-of:{name}"]
    listed = [held.seat_index(slug), held.unsettled_key(slug), store.key(slug, "pending-lives")]
    moved = [store.key(slug, *part, "transfers") for part in ((), ("at",), (f"task:{task}",))]
    waits = [store.key(slug, part, task) for part in (preempt.EPISODE, preempt.LANE, CLAIM_REFUSED)]
    return [offer, claiming(offer), *primed, *taken, *listed, *moved, *waits]

import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

from hooks.context import profile_chain
from scripts import claude_quota_balancer as balancer
from scripts.events.redis_state import RedisStateStore
from scripts.hive import (
    admission,
    agent_hives,
    ceiling,
    headroom,
    hive_state,
    orders,
    placement,
    placement_waits,
    pod_identity,
    registry,
    reports,
    starts,
)
from scripts.hive import config as hive_config
from scripts.hive.auth import HiveError
from scripts.hive.orders import STALE_EPOCH, Ack, CommandOrder, Orders, Start
from scripts.inbox.record_step import as_one
from scripts.quota_state import CLOSED
from scripts.routing.reservation import LaunchSlots, master_leaves, master_week_floor
from scripts.routing.slots import account_key
from scripts.swarm import (
    affinity,
    agent_lists,
    capacity,
    launch_endings,
    lease,
    profile_choice,
    readiness,
    seat_classes,
    slave_login,
)
from scripts.swarm.store import PREFIX, ROUND_ROBIN, SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm.tick import Placed
from scripts.swarm_ledger import ledger_workspace
from scripts.swarm_v2 import front_door, stand_in
from scripts.swarm_v2.kubernetes import approved
from scripts.swarm_v2.runtime.base import Capability, Outcome, SpawnRequest, Status

HIVE = "hive"
ROLE_PROFILES = {"engineer": "eng", "cicd": "ci", "reviewer": "review", "planner": "plan", "dispatcher": "dispatch"}
TTL_MS = 300000
ENDINGS = "launch-endings"
PENDING = "hive start placed, waiting for its acknowledgement"
EXPIRED = "hive launch acknowledgement expired"
LATE = "hive launch reservation expired"
ACCOUNT_FULL = "account reservation is full"
MASTER_FLOOR = "{account} is at the master floor with {left:.0f}% of its week left"
CLAUDE = placement.CLAUDE
LANE_ONLY = "; the master lane is set to {harness} and takes no other account"


@dataclass(frozen=True)
class Selection:
    profile: profile_choice.ProfileDecision
    hive: str
    account: capacity.Account
    route_kind: str
    master_placement: placement.MasterPlacement | None = None
    fallback: str = ""
    origin: str = ""
    first: bool = False
    spill: placement.Spill | None = None


@dataclass(frozen=True)
class _Placing:
    config: SwarmConfig
    task: dict
    saved: dict
    decision: profile_choice.ProfileDecision
    role: str
    rows: list[capacity.Account]
    hives: list[dict]
    now: int
    listed: tuple[dict, ...] = ()
    aliases: tuple[str, ...] = ()


ROOM_DETAILS = {"reason": "", "detail": ""}


def loaded_hives(
    store: RedisStore, reservations: Callable[[Any, str], int] = admission.pending
) -> list[dict[str, Any]]:
    """Every registered hive with the worker agents it runs or is launching.

    A hive counts a running agent in its slot's processes even when it lists no execution for it, and never fewer
    agents than the live worker records any swarm places on it. ``reservations`` reads a hive's pending admission
    count. A swarm with no readable list counts by the processes the hive reports beside the listed agents. A hive whose
    own report cannot be read is full, and the others are listed beside it."""
    listed = agent_lists.everywhere(store.slugs(), store.agents)
    agents = listed.agents
    seated = {agent.execution_id for agent in agents if agent.lane in (placement.MASTER, SLAVE)}
    hives, now = registry.hives(store.redis), lease.now_ms(store)
    for hive in hives:
        report, readable = agent_lists.processes(store.redis, hive["id"])
        counts = report or {}
        executions = counts.get("_executions", {})
        seen = {execution for ids in executions.values() for execution in ids}
        reported = {
            key: max(0, count - max(counts.get(f"interactive:{key}", 0), len(set(executions.get(key, [])) & seated)))
            for key, count in counts.items()
            if key != "_executions" and not key.startswith("interactive:")
        }
        spellings = {account_key(key): key for key in reported}
        pending: dict[str, int] = {}
        recorded = 0
        for agent in agents:
            if (
                agent.hive == hive["id"]
                and agent.lane not in (placement.MASTER, SLAVE)
                and agent.state not in ("finished", "ended")
            ):
                recorded += 1
                if agent.state in ("launching", "working", "suspect") and agent.execution_id not in seen:
                    slot = f"{agent.harness}:{agent.account}"
                    slot = spellings.get(account_key(slot), slot)
                    pending[slot] = pending.get(slot, 0) + 1
        unclaimed = {
            slot: max(0, reported.get(slot, 0) - sum(execution not in seated for execution in executions.get(slot, [])))
            for slot in pending
        }
        hive["agents"] = sum(reported.values()) + sum(
            max(0, count - unclaimed[slot]) for slot, count in pending.items()
        )
        recorded += agent_lists.unlisted(store.redis, hive["id"], listed, hive["max_agents"] or 0)
        hive["agents"] = max(hive["agents"], recorded)
        from scripts.swarm import local_slots
        from scripts.swarm.commands import hive_id

        held = reservations(store.redis, hive["id"])
        used = hive["agents"]
        if hive["id"] == hive_id():
            running, taken = local_slots.occupancy(store, hive["id"])
            hive["agents"] = max(hive["agents"], running)
            used = max(hive["agents"], taken)
            held = max(held, used - hive["agents"])
        reading = headroom.read(store.redis, hive["id"], now)
        hive[placement.MEMORY_ROOM] = admission.memory_room(reading, held)
        hive["cap"] = hive["max_agents"]
        hive["max_agents"] = ceiling.ceiling(hive["cap"], reading)
        if not readable:
            hive["agents"] = max(hive["agents"], hive["max_agents"])
            used = max(used, hive["agents"])
        hive["unread"] = hive["cap"] is None and reading is None
        hive.update(_rooms(reading, held, used, hive))
        if hive["id"] == readiness.ROOT:
            counted = reports.sessions_on(store, hive["id"], reading)
            hive[placement.SEAT_ROOMS] = _rooms(reading, held, used, {**hive, "max_agents": None})
            hive["agents"] = max(hive["agents"], counted)
            hive.update(_rooms(reading, held, max(used, counted), hive))
    return hives


def _rooms(reading: dict[str, Any] | None, held: int, used: int, hive: dict[str, Any]) -> dict[str, Any]:
    def fit(first: bool) -> admission.Room:
        found = admission.room(reading, pending=held, first=first)
        return found if hive["max_agents"] is None else admission.capped(found, used, hive["max_agents"])

    found = fit(False)
    rooms = {"room": found.room, "refusal": admission.refusal(found), "limit": f"{found.reason}: {found.detail}"}
    if hive["prefer"]:
        ranked = fit(True)
        rooms[placement.FIRST_ROOM] = ranked.room
        rooms[placement.FIRST_REFUSAL] = admission.refusal(ranked)
    return rooms


def live_hives(store: RedisStore, reservations: Callable[[Any, str], int] = admission.pending) -> list[dict[str, Any]]:
    """The loaded hives whose heartbeat is live."""
    loaded = loaded_hives(store, reservations)
    now = lease.now_ms(store)
    return [hive for hive in loaded if registry.live(hive, now)]


def pending_reader(refused: dict[str, str]) -> Callable[[Any, str], int]:
    """A pending admission count reader that reads zero for each hive whose count the Redis role refuses and records
    that hive's refusal in ``refused``, so one refused count never fails a reader of every hive."""
    from scripts.storage.errors import NotPermitted

    def count(redis: Any, machine: str) -> int:
        try:
            return admission.pending(redis, machine)
        except NotPermitted as exc:
            refused[machine] = str(exc)
            return 0

    return count


def in_few_rounds[T](store: RedisStore, refused: dict[str, str], listed: Callable[[Callable[[Any, str], int]], T]) -> T:
    """The answer of ``listed``, which only reads the hives and is given their pending admission counts. The agents of
    every swarm and those counts are read side by side first, each refused count kept in ``refused``, and then the small
    records of all hives in one request, so a slow store is waited on a few times and not once for each record.
    ``listed`` finds the agents already read only inside ``agent_reads.one_listing``."""
    from scripts.swarm.status import at_once

    redis: Any = store.redis  # pyright: ignore[reportUnknownMemberType]
    slugs, ids = at_once(store.slugs, partial(hive_state.index, redis))
    count = pending_reader(refused)
    reads = [
        *(partial(count, redis, each) for each in ids),
        *(partial(agent_lists.everywhere, [slug], store.agents) for slug in slugs),
    ]
    counts: dict[str, int] = dict(zip(ids, at_once(*reads) if reads else []))
    states = [key for each in (hive_state.INDEX, *ids) for key in RedisStateStore(redis, f"hive-{each}").keys]
    reports = [key for each in ids for key in (f"{registry.key(each)}:sessions", headroom.key(each))]

    def counted(_: Any, machine: str) -> int:
        return counts[machine] if machine in counts else count(redis, machine)

    return as_one(redis, partial(listed, counted), [f"{PREFIX}:index", *states, *reports], checked=False)


def hosted_profiles(redis: Any, hives: list[dict[str, Any]]) -> dict[str, frozenset[str]]:
    """The profiles each given hive advertises in its configuration snapshot, bundle profiles included."""
    advertised: dict[str, frozenset[str]] = {}
    for hive in hives:
        snapshot: dict[str, list[str]] = hive_config.read(redis, str(hive["id"])) or {}
        advertised[str(hive["id"])] = frozenset(snapshot.get("profiles", []))
    return advertised


def hosting(hives: list[dict[str, Any]], profile: str, advertised: dict[str, frozenset[str]]) -> list[dict[str, Any]]:
    """The hives that can launch a profile this host cannot resolve: only those advertising it."""
    if profile_choice.installed(profile) or not any(profile in names for names in advertised.values()):
        return hives
    return [hive for hive in hives if profile in advertised.get(hive["id"], frozenset())]


def _master_logins(hives: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The hives a Claude master may be placed on, without the logins the last probe rejected."""
    rejected = {
        placement.account_key(result.account)
        for _, result in balancer.cached_observations()
        if result.provider_status in ("revoked", "rejected")
    }
    kept = []
    for hive in hives:
        accounts = placement.master_accounts(hive, "claude")
        allowed = [account for account in accounts if placement.account_key(account) not in rejected]
        if accounts and not allowed:
            continue
        if hive.get("master_logins"):
            hive = {
                **hive,
                "master_logins": [
                    item
                    for item in hive["master_logins"]
                    if item["harness"] != "claude" or placement.account_key(item["account"]) not in rejected
                ],
            }
        kept.append(hive)
    return kept


def _master_harness(config: SwarmConfig) -> str:
    """The harness the master lane is set to, Claude when it is not set."""
    return affinity.desired(config) or CLAUDE


def _master_closed(row: capacity.Account) -> bool:
    """Whether ``row`` refuses a master: at the master floor, or closed for a reason the worker drain floor does not
    explain."""
    drained = approved.draining(row.week_left)
    return row.state == CLOSED and (_master_floor(row) is not None or not drained)


def _master_floor(row: capacity.Account) -> float | None:
    """The percent of its week left at which ``row`` sits at or under the master week floor."""
    at_floor = row.week_left is not None and row.week_left <= master_week_floor(os.environ)
    return row.week_left if at_floor else None


def _floored(waited: placement.Wait, rows: list[capacity.Account], hives: list[dict[str, Any]]) -> placement.Wait:
    """``waited`` naming each hosting hive's Claude master login the master floor closed, when no hive offered the
    master a login."""
    if waited.reason != placement.NO_MASTER_LOGIN:
        return waited
    logins = {placement.account_key(account) for hive in hives for account in placement.master_accounts(hive, "claude")}
    floored = [
        MASTER_FLOOR.format(account=row.name, left=floor)
        for row in rows
        if row.harness == "claude"
        and row.state == CLOSED
        and placement.account_key(row.name) in logins
        and (floor := _master_floor(row)) is not None
    ]
    return replace(waited, reason="; ".join([waited.reason, *floored]))


def _open_rows(rows: list, harness: str = "claude") -> list:
    return [row for row in rows if row.harness == harness and capacity.free_seats(row) > 0]


def seat_text(row: capacity.Account) -> str:
    """One account's seats in a placement wait, naming a missing quota reading instead of a cap of None."""
    if row.cap is None:
        return f"{row.name} {row.sessions} sessions, no fresh quota reading"
    return f"{row.name} {row.sessions} sessions of {row.cap}"


def _slot_cap(hives: list[dict], selected: placement.MasterPlacement, fallback: int | None) -> int | None:
    """A master on a hive is held to the session cap that hive reports for the account, not the cloud worker cap."""
    caps = [
        slot["cap"]
        for hive in hives
        if hive["id"] == selected.hive
        for slot in hive["slots"]
        if slot["account"] == selected.account and "cap" in slot
    ]
    return caps[0] if caps else fallback


def _by_origin(hives: list[dict], repo: str) -> list[dict]:
    """A hive that lists the origin of the swarm's checkout lists the swarm's repo, whatever path it keeps it at."""
    from scripts.hive.daemon import origin

    identity = origin(Path(repo))
    return [
        {**hive, "repos": [*hive["repos"], repo], orders.ORIGIN: identity}
        if identity and identity in hive["repos"] and repo not in hive["repos"]
        else hive
        for hive in hives
    ]


def _pinned(hives: list[dict], task: dict, role: str) -> tuple[list[dict], placement.Wait | None]:
    from scripts.swarm.commands import hive_id

    if task.get("hive"):
        hives = [hive for hive in hives if hive["id"] == task["hive"]]
    if task.get("needs"):
        equipped = [hive for hive in hives if placement.equipped(task, hive)]
        if not equipped:
            return equipped, placement.Wait(placement.needs_refusal(task, hives), role)
        hives = equipped
    if not task.get("workstation"):
        return hives, None
    kept = placement.workstation_hives(hives, hive_id())
    return kept, None if kept else placement.Wait(placement.NEEDS_WORKSTATION, role)


def _by_mode(config: SwarmConfig, hives: list[dict], role: str, now: int) -> list[dict]:
    if config.placement_mode != ROUND_ROBIN or role in registry.UI_ROLES:
        return hives
    return placement.round_robin(hives, config.placement_nodes, config.repo, now)


def _matched_origin(hives: list[dict[str, Any]], hive: str, repo: str) -> str | placement.Wait:
    from scripts.hive.daemon import origin

    found = next((found for found in hives if found["id"] == hive), None)
    if found is None:
        return placement.Wait(f"hive {hive} is not in the hive listing for {origin(Path(repo)) or repo}")
    matched = found.get(orders.ORIGIN) or placement.repository(found, repo)
    return matched if matched != repo else ""


def _local_capped(hive: dict, taken: int, bound: int) -> dict:
    capped = dict(hive)
    for room, refusal in (("room", "refusal"), (placement.FIRST_ROOM, placement.FIRST_REFUSAL)):
        if room in hive:
            limited = admission.capped(admission.Room(hive[room], **ROOM_DETAILS), taken, bound)
            if limited.room < hive[room]:
                capped.update({room: limited.room, refusal: admission.refusal(limited)})
    return capped


def _first_choice(
    candidates: list[capacity.Account], choose: Callable[[str], placement.Choice | placement.Wait]
) -> tuple[capacity.Account, placement.Choice] | placement.Wait:
    """An account a hive takes outright wins over an earlier account that only a fallback takes."""
    reason, fallen = placement.Wait("no advertised Claude account has room"), None
    for row in sorted(candidates, key=lambda row: (row.sessions, row.name)):
        choice = choose(row.name)
        if isinstance(choice, placement.Wait):
            reason = choice
        elif not choice.fallback:
            return row, choice
        else:
            fallen = fallen or (row, choice)
    return fallen or reason


def _account_full(outcome: object) -> bool:
    """Whether a launch answer is the refusal of an account whose reservation is full."""
    return (
        isinstance(outcome, Outcome)
        and outcome.status is Status.UNAVAILABLE
        and outcome.detail.startswith(ACCOUNT_FULL)
    )


def _launched(outcome: object) -> bool:
    """Whether a launch answer placed the order, so the hive admitted the launch."""
    return isinstance(outcome, Outcome) and outcome.status in (Status.OK, Status.PENDING)


def _match(check: str, expected: object, actual: object) -> None:
    if expected != actual:
        raise SwarmError(
            f"hive launch acknowledgement does not match the live execution: "
            f"{check} expected {expected!r}, got {actual!r}"
        )


def _unbound(agent: AgentRecord, order: Start) -> bool:
    """Whether a watch marked the agent of a start before its acknowledgement binds it: the master start watch marks a
    master working on its own beat, and the tick marks an agent of any lane suspect while its hive reports no pane for
    it, then working."""
    return agent.state in ("working", "suspect") and agent.runtime_target == {"host_id": order.hive}


def reap_id(slug: str, execution_id: str, generation: int) -> str:
    """The id of the order that ends one execution on its hive, under which the hive's answer is kept."""
    return f"reap:{slug}:{execution_id}:{generation}"


def _ttl(route_kind: str) -> int:
    """The milliseconds a start has from its placing to its answer; a master login takes longer."""
    from scripts.master_login_chain import BUDGET

    return BUDGET.order_ttl_ms if route_kind == placement.MASTER_LOGIN else TTL_MS


def release(store: RedisStore, slug: str, agent: AgentRecord) -> None:
    from scripts.swarm import local_slots

    LaunchSlots(store.redis).release(agent.execution_id)
    admission.release(store.redis, agent.hive, f"{slug}/{agent.name}")
    local_slots.release(store, agent.hive, slug, agent.name)


def class_accounts(
    hives: list[dict[str, Any]], held: seat_classes.Settings, rows: list[capacity.Account]
) -> tuple[list[dict[str, Any]], list[capacity.Account]]:
    """The hives that start a class on a login and the stored logins open to it. The hold of an account for a live master
    keeps workers off it, and no class that runs on the login itself."""
    hives = [hive for hive in _master_logins(hives) if placement.starts_class_logins(hive)]
    unheld = [row for row in capacity.unreserved(rows) if row.harness == CLAUDE]
    closed = frozenset(placement.account_key(row.name) for row in unheld if _master_closed(row))
    floor = 100.0 - master_leaves()
    logins = [
        capacity.Account(CLAUDE, name, "room", index, None, None, kind=placement.MASTER_LOGIN)
        for index, name in enumerate(placement.class_logins(hives, seat_classes.slot(held.login), closed, floor))
    ]
    return hives, logins


class HiveLaunch:
    backend = HIVE
    capabilities = frozenset((Capability.SPAWN,))

    def __init__(self, store: RedisStore, slug: str, held: lease.Lease, herdr: object) -> None:
        self.store, self.slug, self.held, self.herdr = store, slug, held, herdr
        self.orders, self.slots = Orders(store.redis), LaunchSlots(store.redis)
        self.sleep = time.sleep
        self.opening = orders.build_opening
        self.placement_cache: dict[tuple[str, str], Selection | placement.Wait] | None = None
        self._pass_hives: tuple[dict, list[dict]] | None = None
        self._quota_accounts = None

    def hives(self) -> list[dict]:
        if self.placement_cache is None:
            return placement.for_swarm(loaded_hives(self.store), self.slug)
        if self._pass_hives is None or self._pass_hives[0] is not self.placement_cache:
            self._pass_hives = (self.placement_cache, placement.for_swarm(loaded_hives(self.store), self.slug))
        return self._pass_hives[1]

    def _record_wait(
        self, lane: str, task: dict[str, Any], selected: Selection | placement.Wait
    ) -> Selection | placement.Wait:
        reason = selected.reason if isinstance(selected, placement.Wait) else ""
        from scripts.swarm.commands import hive_id

        machine = hive_id() if task.get("workstation") else ""
        placement_waits.observe(self.store, self.slug, lane, task["id"], reason, lease.now_ms(self.store), machine)
        return selected

    def select(self, config: SwarmConfig, lane: str, task: dict) -> Selection | placement.Wait:
        if self.placement_cache is None:
            return self._select(config, lane, task)
        key = (lane, task["id"])
        if key not in self.placement_cache:
            self.placement_cache[key] = self._spend(self._select(config, lane, task))
        return self.placement_cache[key]

    def _spend(self, selected: Selection | placement.Wait) -> Selection | placement.Wait:
        if isinstance(selected, Selection):
            for hive in self._pass_hives[1]:
                if hive["id"] == selected.hive and hive.get(placement.MEMORY_ROOM) is not None:
                    hive[placement.MEMORY_ROOM] -= 1
        if isinstance(selected, Selection) and selected.master_placement is None:
            for hive in self._pass_hives[1]:
                if hive["id"] == selected.hive:
                    hive["room"] -= 1
                    hive[placement.PLACED] = hive.get(placement.PLACED, 0) + 1
                    if placement.FIRST_ROOM in hive:
                        hive[placement.FIRST_ROOM] -= 1
                        hive[placement.FIRST_REFUSAL] = (
                            f"{admission.PLACEMENT}: {hive[placement.PLACED]} launches placed on it this pass "
                            "took its room"
                        )
        return selected

    def _withdraw(self, request: SpawnRequest, selected: Selection, refused: str) -> placement.Wait:
        waited = placement.Wait(refused, ROLE_PROFILES.get(selected.profile.profile, selected.profile.profile))
        if self.placement_cache is not None:
            self.placement_cache[(request.lane, request.task["id"])] = waited
            for hive in self.hives():
                if hive["id"] == selected.hive and placement.LOCAL_FULL not in refused:
                    hive["room"] = 0
                    hive.pop(placement.FIRST_ROOM, None)
        return waited

    def _placeable(
        self, config: SwarmConfig, lane: str, task: dict[str, Any], now: int
    ) -> tuple[list[dict[str, Any]], placement.Wait | None]:
        """The hives a lane may place on, with the wait when the swarm's master hive list has no live hive.

        The front door may place only on the first open hive of the master hive list, every other master on the next
        one, and a slave pinned to a listed hive only on that one, because its master runs there. A Claude master
        passes a listed hive that offers no claude ai login while another listed hive offers one."""
        hives, listed = self.hives(), config.master_hives
        if lane in (placement.MASTER, SLAVE):
            hives = [{**hive, **hive.get(placement.SEAT_ROOMS, {})} for hive in hives]
        if lane == SLAVE and task.get("hive") in listed:
            listed = [task["hive"]]
        elif lane == placement.MASTER and _master_harness(config) == CLAUDE:
            signed_in = {hive["id"] for hive in hives if placement.live(hive, now) and placement.hosts_login(hive)}
            listed = [name for name in listed if name in signed_in] or listed
        front = lane != placement.MASTER or front_door.holds(self.slug, task.get("seat", ""))
        home = stand_in.front_home(self.store.redis, self.slug) if lane == placement.MASTER and front else None
        hosts = placement.master_hosts(hives, listed, now, front, home) if lane in (placement.MASTER, SLAVE) else hives
        return ([], hosts) if isinstance(hosts, placement.Wait) else (hosts, None)

    def _priority_hives(
        self, lane: str, profile: str, task: dict[str, Any], hives: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], placement.Wait | None]:
        from scripts import seat_priority
        from scripts.hub.admission import Admission

        admitter = Admission(self.store)
        member = f"{self.slug}/{task['id']}"
        request = seat_priority.Request(member, lane, profile, task.get("hive", ""), member)
        available: list[dict[str, Any]] = []
        refused: list[str] = []
        for hive in hives:
            result = seat_priority.check(
                self.store.redis,
                request,
                seat_priority.Room(f"hive:{hive['id']}", 1, 0, waits=admitter._priority_waits(hive["id"])),
            )
            if result.allowed:
                available.append(hive)
            else:
                refused.append(result.reason)
        waiting = placement.Wait("; ".join(refused), profile) if refused and not available else None
        return available, waiting

    def _select(
        self,
        config: SwarmConfig,
        lane: str,
        task: dict[str, Any],
        excluded: set[str] | None = None,
        accounts: frozenset[str] = frozenset(),
    ) -> Selection | placement.Wait:
        chosen = config.lanes.get(lane, {})
        saved = task.get("launch_assignment") or profile_choice.transfer(task)
        now = lease.now_ms(self.store)
        hosts, waiting = self._placeable(config, lane, task, now)
        hives = [hive for hive in hosts if hive["id"] not in (excluded or ())]
        advertised = hosted_profiles(self.store.redis, hives)
        hosted: frozenset[str] = frozenset().union(*advertised.values())
        decision = self.herdr._profile_decision(config, lane, task, saved, saved, dict(os.environ), hosted)
        profile: str = decision.profile
        role = ROLE_PROFILES.get(profile, profile)
        hives, refused = _pinned(_by_origin(hives, config.repo), task, role) if waiting is None else ([], waiting)
        if refused:
            return self._record_wait(lane, task, refused)
        listed = tuple(hives)
        held = seat_classes.settings(config, lane, profile)
        hives = placement.of_class(hosting(hives, profile, advertised), seat_classes.tied(held))
        hives = [hive for hive in hives if placement.hosts(lane, hive, (profile,))]
        hives, priority_wait = self._priority_hives(lane, profile, task, hives)
        if priority_wait is not None:
            return self._record_wait(lane, task, priority_wait)
        required: str | None = task.get("requires_harness")
        pinned: str = chosen.get("agent") or "auto"
        if required and pinned not in ("auto", required):
            wait = placement.Wait(f"lane harness {pinned} cannot run a task that requires {required}", role)
            return self._record_wait(lane, task, wait)
        lane_set = lane == placement.MASTER and pinned != "auto"
        harness = required or ("" if lane_set else saved.get("harness")) or pinned
        auto = harness == "auto"
        if auto:
            harness = getattr(self.herdr, "_quota_tasks", {}).get(task["id"]) or "claude"
        if harness not in ("claude", "codex"):
            return self._record_wait(lane, task, placement.Wait(f"unsupported hive harness: {harness}", role))
        rows = self._account_rows(now)
        rows = [row for row in rows if f"{row.harness}:{row.name}" not in accounts]
        rows = capacity.unreserved(rows) if lane in (placement.MASTER, SLAVE) else rows
        if lane == "master" and (_master_harness(config) == CLAUDE or not task.get("route_kind")):
            selected = self._master_selection(config, decision, hives, now, rows, task, accounts)
            return self._record_wait(lane, task, selected)
        if lane == SLAVE and harness == CLAUDE:
            live = slave_login.master_account(self.store, self.slug, task.get("seat", ""))
            account = live or (task.get("launch_assignment") or {}).get("account", "")
            shared = self._slave_selection(config, decision, hives, now, rows, account)
            return self._record_wait(lane, task, shared)
        from scripts.swarm import local_slots
        from scripts.swarm.commands import hive_id

        hives = _by_mode(config, hives, role, now)
        if lane != placement.MASTER:
            for index, hive in enumerate(hives):
                if hive["id"] == hive_id() and not local_slots.uncapped(hive["id"], lane):
                    bound = local_slots.maximum(self.store, self.slug, hive["max_agents"])
                    taken = local_slots.held(self.store, hive["id"], self.slug, task["id"])
                    hives[index] = _local_capped(hive, taken, bound)
        placing = _Placing(config, task, saved, decision, role, rows, hives, now, listed, (lane, decision.profile))
        found = self._class_selection(placing, held, harness) or self._account_selection(placing, harness)
        if auto and harness == "codex" and isinstance(found, placement.Wait):
            claude = self._account_selection(placing, "claude")
            found = claude if isinstance(claude, Selection) else found
        return self._record_wait(lane, task, found)

    def _account_selection(self, placing: _Placing, harness: str) -> Selection | placement.Wait:
        task, rows, role = placing.task, placing.rows, placing.role
        account = placing.saved.get("account") or self.herdr.planned_account(task["id"], harness)
        open_rows = _open_rows(rows, harness)
        candidates = [row for row in open_rows if not account or row.name == account]
        if not candidates:
            candidates = open_rows
        if not candidates:
            seats = ", ".join(seat_text(row) for row in rows if row.harness == harness)
            pinned = f"; pinned to {account}" if account else ""
            return placement.Wait(
                f"no {harness.capitalize()} account has room after hive sessions: {seats}{pinned}", role
            )
        return self._first_selection(placing, harness, candidates, task.get("route_kind", "subscription"))

    def _class_selection(
        self, placing: _Placing, held: seat_classes.Settings, harness: str
    ) -> Selection | placement.Wait | None:
        """Place a seat of a class on a login slot on a hive that stores a claude ai login with quota left and says it
        starts such a class, or make it wait; None for a master, a slave, a class on the pool and another harness."""
        if harness != CLAUDE or not seat_classes.starts_on_slot(held):
            return None
        hives, logins = class_accounts(placing.hives, held, placing.rows)
        if not logins:
            return placement.Wait(seat_classes.NO_HIVE, placing.role)
        return self._first_selection(replace(placing, hives=hives), CLAUDE, logins, placement.MASTER_LOGIN)

    def _first_selection(
        self, placing: _Placing, harness: str, candidates: list[capacity.Account], route_kind: str
    ) -> Selection | placement.Wait:
        task, role = placing.task, placing.role
        repo, hives = placing.config.repo, placing.hives
        found = _first_choice(
            candidates, lambda name: placement.choose(role, harness, name, route_kind, repo, hives, placing.now)
        )
        if isinstance(found, placement.Wait):
            return replace(found, role=role)
        row, choice = found
        fallback = f"the task is pinned to {task['hive']}" if choice.fallback and task.get("hive") else choice.fallback
        matched = _matched_origin(hives, choice.hive, repo)
        if isinstance(matched, placement.Wait):
            return replace(matched, role=role)
        ranked = any(placement.first(role, hive) for hive in hives if hive["id"] == choice.hive)
        return Selection(
            placing.decision,
            choice.hive,
            row,
            route_kind,
            fallback=fallback,
            origin=matched,
            first=ranked,
            spill=choice.spill or placement.unhosted(role, list(placing.listed), placing.now, placing.aliases),
        )

    def _account_rows(self, now: int) -> list[capacity.Account]:
        rows: list[capacity.Account] | None = getattr(self.herdr, "_quota_accounts", None)
        if rows is not None:
            return rows
        if self._quota_accounts is None:
            read: Callable[..., list[capacity.Account]] = getattr(
                self.herdr, "quota_accounts", None
            ) or capacity.hive_accounts(self.store)
            self._quota_accounts = read(dict(os.environ), now / 1000, refresh=False)
        return self._quota_accounts

    def _slave_selection(
        self,
        config: SwarmConfig,
        decision: Any,
        hives: list[dict[str, Any]],
        now: int,
        rows: list[capacity.Account],
        account: str,
    ) -> Selection | placement.Wait:
        """Place a Claude slave only on the stored claude ai login of its master's ``account``, or make it wait."""
        key = placement.account_key(account)
        closed = frozenset(
            placement.account_key(row.name) for row in rows if row.harness == CLAUDE and _master_closed(row)
        )
        shared = [
            {**hive, "master_login": {CLAUDE: login}, "master_logins": []}
            for hive in _master_logins(hives)
            for login in placement.master_accounts(hive, CLAUDE)
            if placement.account_key(login) == key
        ]
        found = placement.place_master(CLAUDE, "", config.repo, shared, now, closed=closed)
        if not shared or found == placement.Wait(placement.NO_MASTER_LOGIN):
            return placement.Wait(placement.slave_wait(account))
        if isinstance(found, placement.Wait):
            return found
        matched = _matched_origin(hives, found.hive, config.repo)
        if isinstance(matched, placement.Wait):
            return matched
        login = capacity.Account(CLAUDE, found.account, "room", 0, None, None, kind=placement.MASTER_LOGIN)
        return Selection(decision, found.hive, login, found.route_kind, origin=matched)

    def _master_selection(
        self,
        config: SwarmConfig,
        decision: Any,
        hives: list[dict[str, Any]],
        now: int,
        rows: list[capacity.Account],
        task: dict[str, Any],
        refused: frozenset[str] = frozenset(),
    ) -> Selection | placement.Wait:
        """Place the master ``task`` on a hive, only on an account of the master lane's harness, refusing every such
        account closed for a master, at the master floor or for a reason the worker drain floor does not explain, unless
        the task is a forced start, and every ``harness:account`` key in ``refused`` whose reservation already turned
        this launch away. A Claude master takes a claude ai login only. A Codex one takes a slot on an account with a
        free seat, and a forced start any such account's slot when no account has one."""
        front = front_door.holds(self.slug, task.get("seat", ""))
        harness = _master_harness(config)
        claude = harness == CLAUDE
        rows = [row for row in rows if row.harness == harness]
        closed = frozenset(
            placement.account_key(row.name) for row in rows if _master_closed(row) and not task.get("forced")
        ) | frozenset(placement.account_key(key.removeprefix(f"{harness}:")) for key in refused)
        accounts = {placement.account_key(row.name): row for row in rows if capacity.free_seats(row)}
        if not accounts and task.get("forced"):
            accounts = {placement.account_key(row.name): row for row in rows}
        available = [
            {
                **hive,
                "slots": [
                    slot
                    for slot in hive["slots"]
                    if slot["harness"] == harness and placement.account_key(slot["account"]) in accounts
                ],
            }
            for hive in (_master_logins(hives) if claude else hives)
        ]
        if claude and task.get(placement.LOGIN_ONLY) and not task.get("forced"):
            available = [hive for hive in available if placement.hosts_login(hive)]
        selected = placement.place_master(harness, "", config.repo, available, now, front, closed)
        if isinstance(selected, placement.Wait):
            if not hives:
                return placement.Wait(f"no live hive takes {placement.MASTER}")
            if claude and not available:
                return placement.Wait(placement.NO_MASTER_LOGIN)
            if not claude:
                return replace(selected, reason=selected.reason + LANE_ONLY.format(harness=harness))
            return _floored(selected, rows, hives)
        if selected.route_kind == placement.MASTER_LOGIN:
            account = capacity.Account(harness, selected.account, "room", 0, None, None, kind=placement.MASTER_LOGIN)
        elif selected.route_kind == "interactive":
            account = capacity.Account(harness, selected.account, "room", 0, None, None, 1, kind="interactive")
        else:
            row = accounts[placement.account_key(selected.account)]
            account = replace(row, name=selected.account, cap=_slot_cap(available, selected, row.cap))
        matched = _matched_origin(hives, selected.hive, config.repo)
        if isinstance(matched, placement.Wait):
            return matched
        return Selection(decision, selected.hive, account, selected.route_kind, selected, origin=matched)

    def start_for(self, task: str) -> Start | None:
        raw = self.store.redis.hget(self.store.key(self.slug, starts.STARTS), task)
        return Start(**json.loads(raw)) if raw else None

    def abandoned(self, order: Start, previous: AgentRecord) -> bool:
        return lease.now_ms(self.store) >= order.expires_at and all(
            agent.name != previous.name for agent in self.store.agents(self.slug)
        )

    def unacknowledged(self, order: Start) -> bool:
        return lease.now_ms(self.store) >= order.expires_at and self.orders.ack(order) is None

    def stale(self, order: Start) -> bool:
        """True when the order carries a controller epoch other than this pass's, or the hive refused it as stale."""
        if order.epoch != self.held.epoch:
            return True
        ack = self.orders.ack(order)
        return ack is not None and ack.failure == STALE_EPOCH

    def retire(self, previous: AgentRecord) -> None:
        self.reap(previous)
        self.end(previous, "hive start expired without an acknowledgement")

    def end_leftover(self, seat: str) -> None:
        """Ends the seat's launch once its deadline passed, such as one a former controller ordered; its record would
        refuse every later start of the seat."""
        left = self.store.execution_occupants(self.slug).get(seat)
        if left is None or left.state != "launching":
            return
        start = self.start_for(left.task)
        if lease.now_ms(self.store) >= (start.expires_at if start else left.started_at + _ttl(left.route_kind)):
            self.retire(left)
            self.unplace(left.task)

    def unplace(self, task: str) -> None:
        self.store.redis.hdel(self.store.key(self.slug, starts.STARTS), task)

    def reap(self, agent: AgentRecord) -> None:
        command = CommandOrder(f"reap:{agent.name}:{agent.execution_id}", "reap", name=agent.name)
        ack = self.orders.command(agent.hive, command)
        if ack in (orders.EXPIRED, orders.RECORDED):
            self.orders.forget(agent.hive, command.id)

    def reap_execution(self, order: Start) -> None:
        lease.require_epoch(self.store, self.slug, self.held.epoch)
        self.orders.command(
            order.hive,
            CommandOrder(
                reap_id(order.slug, order.execution_id, order.generation),
                "reap_execution",
                slug=order.slug,
                execution_id=order.execution_id,
                generation=order.generation,
            ),
        )

    def hive_refusal(self, selected: Selection) -> str:
        hive: Any = registry.show(self.store.redis, selected.hive)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType, reportUnknownArgumentType]
        if hive is None:
            return f"hive {selected.hive} is no longer registered"
        if hive.get("draining") == placement.YES:
            return f"hive {selected.hive} is draining"
        if lease.now_ms(self.store) - hive.get(starts.FIELD, 0) > registry.LIVE_MS:
            return f"hive {selected.hive} does not claim starts"
        if not starts.lists(hive, self.slug):
            return f"hive {selected.hive} does not claim starts of swarm {self.slug}"
        return ""

    def _admitted_selection(
        self, request: SpawnRequest, accounts: frozenset[str] = frozenset()
    ) -> Selection | placement.Wait:
        selected = (
            self._reselect(request, accounts) if accounts else self.select(request.config, request.lane, request.task)
        )
        excluded = set()
        while isinstance(selected, Selection):
            if self.user_bundle_refusal(selected):
                return selected
            refused = self.hive_refusal(selected) or self.reserve_room(request, selected)
            if not refused:
                self._journal_spill(request, selected)
                return selected
            print(
                json.dumps(
                    {
                        "event": "hive_admission_refused",
                        "slug": self.slug,
                        "task": request.task["id"],
                        "name": request.name,
                        "hive": selected.hive,
                        "reason": refused,
                    }
                ),
                file=sys.stderr,
            )
            waited = self._withdraw(request, selected, refused)
            excluded.add(selected.hive)
            previous = selected
            selected = self._select(request.config, request.lane, request.task, excluded, accounts)
            if isinstance(selected, placement.Wait):
                return self._record_wait(request.lane, request.task, waited)
            refusal = placement.Spill(previous.hive, refused) if previous.first else None
            spill = previous.spill or refusal or selected.spill
            selected = replace(selected, spill=None if spill and spill.preferred == selected.hive else spill)
            if self.placement_cache is not None:
                selected = self._spend(selected)
                self.placement_cache[(request.lane, request.task["id"])] = selected
        return selected

    def _journal_spill(self, request: SpawnRequest, selected: Selection) -> None:
        if selected.spill is None:
            return
        print(
            json.dumps(
                {
                    "event": "hive_placement_spill",
                    "slug": self.slug,
                    "task": request.task["id"],
                    "name": request.name,
                    "hive": selected.hive,
                    **selected.spill.record(),
                }
            ),
            file=sys.stderr,
        )

    def spawn(self, request: SpawnRequest) -> Outcome:
        lease.require_epoch(self.store, self.slug, request.task["controller_epoch"])
        if order := self.start_for(request.task["id"]):
            previous = self.store.execution_registry.get(self.slug, order.execution_id)
            if previous.state in ("ended", "finished"):
                pass
            elif self.stale(order):
                if (ack := self.orders.ack(order)) is not None and ack.status == "live":
                    self.reap_execution(order)
                else:
                    self.reap(previous)
                self.end(previous, f"hive launch failed: {STALE_EPOCH}")
            elif self.abandoned(order, previous):
                self.reap(previous)
                self.end(previous, "hive start abandoned")
            elif self.unacknowledged(order):
                self.retire(previous)
            elif previous.name != request.name or previous.seat != request.task["seat"]:
                return Outcome("spawn", Status.REFUSED, HIVE, detail="another claimant owns the hive start")
            else:
                return self.wait(order)
            self.unplace(order.task)
        else:
            self.end_leftover(request.task["seat"])
        return self._placed(request)

    def _placed(self, request: SpawnRequest) -> Outcome:
        """Orders the launch on the selected account, moving to the next account while reservations are full."""
        accounts: frozenset[str] = frozenset()
        selected = self._admitted_selection(request)
        if isinstance(selected, placement.Wait):
            return Outcome("spawn", Status.UNAVAILABLE, HIVE, detail=selected.reason)
        while True:
            if refused := self.user_bundle_refusal(selected):
                return Outcome("spawn", Status.REFUSED, HIVE, detail=refused)
            outcome = self._ordered(request, selected)
            if not _account_full(outcome):
                if _launched(outcome):
                    placement_waits.admitted(self.store, self.slug)
                return outcome
            self._release_room(request, selected)
            accounts = accounts | {f"{selected.account.harness}:{selected.account.name}"}
            selected = self._admitted_selection(request, accounts)
            if isinstance(selected, placement.Wait):
                return outcome

    def _reselect(self, request: SpawnRequest, accounts: frozenset[str]) -> Selection | placement.Wait:
        """Selects again without the accounts whose reservation refused this launch, charging a newly chosen hive."""
        task: dict[str, Any] = request.task
        selected = self._select(request.config, request.lane, task, accounts=accounts)
        if self.placement_cache is not None:
            key = (request.lane, task["id"])
            charged = self.placement_cache.get(key)
            if not (
                isinstance(charged, Selection) and isinstance(selected, Selection) and charged.hive == selected.hive
            ):
                self._spend(selected)
            self.placement_cache[key] = selected
        return selected

    def _release_room(self, request: SpawnRequest, selected: Selection) -> None:
        from scripts.swarm import local_slots

        admission.release(self.store.redis, selected.hive, f"{self.slug}/{request.name}")
        local_slots.release(self.store, selected.hive, self.slug, request.name)

    def _ordered(self, request: SpawnRequest, selected: Selection) -> Outcome:
        try:
            named = replace(
                request,
                config=replace(request.config, repo=selected.origin) if selected.origin else request.config,
                task={**request.task, "harness": selected.account.harness},
            )
            task = orders.carried(
                self.slug,
                {
                    **request.task,
                    "profile_decision": selected.profile.record(),
                    **({orders.ORIGIN: selected.origin} if selected.origin else {}),
                },
                self.opening(named),
            )
            return self.start(request, selected, task)
        except BaseException:
            self._release_room(request, selected)
            raise

    def user_bundle_refusal(self, selected: Selection) -> str:
        from scripts.swarm.commands import hive_id

        user = profile_chain.registered_user_bundle(profile_chain.read_state(), os.environ)
        if user is None or selected.hive == hive_id():
            return ""
        return (
            f"hive {selected.hive} cannot run this seat: the user bundle at {user} is registered on this host and a "
            "remote hive carries only the root bundle; run agentihooks bundle unlink --user to place it remotely"
        )

    def start(self, request: SpawnRequest, selected: Selection, task: dict[str, Any]) -> Outcome:
        """Admits the launch, reserves its account and places its start for the selected hive to claim."""
        ttl = _ttl(selected.route_kind)
        admitted = self.admit(request, selected)
        if selected.route_kind != placement.MASTER_LOGIN:
            account = selected.account
            reading = self.slots.reserve_reading(
                f"{account.harness}:{account.name}", admitted.execution_id, account.cap, TTL_MS
            )
            if not reading.accepted and not request.task.get("forced"):
                refused = (
                    f"{ACCOUNT_FULL}: account={account.harness}:{account.name} "
                    f"sessions={reading.sessions} cap={account.cap} "
                    f"five_left={account.five_left} week_left={account.week_left}"
                )
                self.end(admitted, refused)
                return Outcome("spawn", Status.UNAVAILABLE, HIVE, {"harness": account.harness}, detail=refused)
        placed = Start(
            self.slug,
            admitted.execution_id,
            admitted.generation,
            admitted.profile,
            request.lane,
            request.task["id"],
            selected.account.name,
            selected.account.harness,
            selected.route_kind,
            self.store.key(self.slug, f"launch-prompt:{admitted.execution_id}"),
            self.held.epoch,
            lease.now_ms(self.store) + ttl,
            selected.hive,
        )
        with self.store.redis.pipeline() as pipe:
            pipe.set(placed.prompt_ref, json.dumps(task), px=ttl)
            pipe.hset(self.store.key(self.slug, starts.STARTS), placed.task, json.dumps(asdict(placed)))
            pipe.execute()
        return self.wait(placed)

    def _hive_limit(
        self, request: SpawnRequest, selected: Selection, reading: dict[str, Any] | None, limit: int
    ) -> int:
        from scripts.swarm import agent_lists
        from scripts.swarm.execution import TERMINAL_STATES

        cap = (registry.show(self.store.redis, selected.hive) or {}).get("max_agents")
        if cap is None:
            return limit
        listed = agent_lists.everywhere(self.store.slugs(), self.store.agents)
        taken = reports.sessions_among(listed.agents, selected.hive, reading)
        now = lease.now_ms(self.store)
        own = 0
        for slug, agents in listed.rows.items():
            for agent in agents:
                if agent.hive not in (selected.hive, "") or agent.state in TERMINAL_STATES:
                    continue
                score = self.store.redis.zscore(admission.key(selected.hive), f"{slug}/{agent.name}")
                pending = score is not None and float(score) > now
                taken -= int(pending)
                own += int(slug == self.slug and agent.name == request.name and not pending)
        return min(limit, max(0, cap - taken + own))

    def reserve_room(self, request: SpawnRequest, selected: Selection) -> str:
        from scripts import seat_priority

        profile = getattr(getattr(selected, "profile", None), "profile", "")
        member = f"{self.slug}/{request.name}"
        identity = seat_priority.Request(
            member, request.lane, profile, request.task.get("hive", ""), f"{self.slug}/{request.task['id']}"
        )
        from scripts.hub.admission import Admission

        resource = f"hive:{selected.hive}"
        waits = Admission(self.store)._priority_waits(selected.hive)
        waiting = seat_priority.check(self.store.redis, identity, seat_priority.Room(resource, 1, 0, waits=waits))
        if not waiting.allowed:
            return waiting.reason
        from scripts.swarm import local_slots
        from scripts.swarm.commands import hive_id

        reading = headroom.read(self.store.redis, selected.hive, lease.now_ms(self.store))
        local = selected.hive == hive_id() and request.lane not in (placement.MASTER, SLAVE)
        limit = self._hive_limit(request, selected, reading, admission.room(reading, first=selected.first).room)
        if local:
            running = local_slots.running(self.store, self.slug, request.task["id"])
            bound = local_slots.maximum(self.store, self.slug, running + limit, request.lane)
            bound = local_slots.workstation_bound(self.store, selected.hive, request.lane, bound, running, reading)
            taken = local_slots.claim(self.store, selected.hive, self.slug, request.task["id"], identity, bound)
            if taken >= bound:
                refused = f"no hive has room{placement.LOCAL_FULL}{taken} of its {bound} agents"
                return refused  # nosemgrep: python.flask.security.audit.directly-returned-format-string.directly-returned-format-string
        reserved, held = admission.reserve(self.store.redis, selected.hive, identity, limit, waits=waits)
        if reserved:
            return ""
        if local:
            local_slots.release(self.store, selected.hive, self.slug, request.name)
        result = seat_priority.check(self.store.redis, identity, seat_priority.Room(resource, limit, held, waits=waits))
        refused = admission.refusal(admission.room(reading, pending=held, first=selected.first)) or result.reason
        return f"no hive for {request.lane} {placement.HAS_ROOM}: {selected.hive} {refused}"

    def admit(self, request: SpawnRequest, selected: Selection) -> AgentRecord:
        from scripts.swarm_v2.runtime import codex

        raw = self.store.redis.hget(self.store.key(self.slug, "agents"), request.name)
        started_at = json.loads(raw)["started_at"] if raw else lease.now_ms(self.store)
        agent = AgentRecord(
            request.name,
            request.lane,
            request.task["id"],
            seat=request.task["seat"],
            state="launching",
            started_at=started_at,
            profile=selected.profile.profile,
            profile_decision={
                **selected.profile.record(),
                **(
                    {"master_placement": {"hive": selected.hive, "headless": selected.master_placement.headless}}
                    if selected.master_placement is not None
                    else {}
                ),
                **({"placement_fallback": selected.fallback} if selected.fallback else {}),
                **({"placement_spill": selected.spill.record()} if selected.spill else {}),
            },
            harness=selected.account.harness,
            transport=codex.transport(request.config, selected.account.harness),
            account=selected.account.name,
            hive=selected.hive,
            runtime_target={"host_id": selected.hive},
            route_kind=selected.route_kind,
            desired_route_kind=(
                "interactive" if selected.master_placement is not None and selected.account.harness == CLAUDE else ""
            ),
        )
        previous = self.store.execution_occupants(self.slug).get(agent.seat)
        ended = previous and (
            previous.state in ("ended", "finished")
            or launch_endings.terminal(self.store, self.slug, previous.execution_id)
        )
        with lease.fencing(self.held.epoch):
            admitted = self.store.start_execution(self.slug, agent, previous.execution_id if ended else "")
        try:
            agent_hives.place(self.store, self.slug, admitted.name, admitted.hive)
        except HiveError as exc:
            self.end(admitted, str(exc))
            raise SwarmError(str(exc)) from exc
        return admitted

    def wait(self, order: Start) -> Outcome:
        while (outcome := self.poll(order)).status is Status.PENDING:
            self.sleep(1)
        return outcome

    def poll(self, order: Start) -> Outcome:
        lease.require_epoch(self.store, self.slug, order.epoch)
        if ack := self.orders.ack(order):
            return self.complete(order, ack)
        if lease.now_ms(self.store) >= order.expires_at:
            release(self.store, self.slug, self.store.execution_registry.get(self.slug, order.execution_id))
            return Outcome("spawn", Status.AMBIGUOUS, HIVE, detail=EXPIRED)
        return Outcome("spawn", Status.PENDING, HIVE, detail=PENDING)

    def complete(self, order: Start, ack: Ack) -> Outcome:
        agent = self.store.execution_registry.get(self.slug, order.execution_id)
        admission.release(self.store.redis, order.hive, f"{self.slug}/{agent.name}")
        if ack.status != "live":
            if ack.failure in ("expired", orders.RESTARTED):
                self.reap(agent)
            if ack.failure != "ambiguous":
                self.end(agent, ack.failure)
                self.unplace(order.task)
            status = Status.AMBIGUOUS if ack.failure == "ambiguous" else Status.REFUSED
            return Outcome("spawn", status, HIVE, detail=f"hive launch failed: {ack.failure}")
        try:
            current = self.store.execution_occupants(self.slug).get(agent.seat)
            _match("seat occupant", order.execution_id, current.execution_id if current else None)
            _match("generation", order.generation, agent.generation)
            if agent.state == "launching" or _unbound(agent, order):
                agent = self.record(agent, order, ack)
            _match("runtime target", agent.runtime_target, ack.target)
            _match("pane", agent.pane_id, ack.execution.get("pane_id", agent.pane_id))
            _match("state", "working", agent.state)
        except SwarmError:
            self.reap_execution(order)
            raise
        if agent.route_kind != placement.MASTER_LOGIN and not self.slots.acknowledge(
            agent.execution_id, f"{agent.harness}:{agent.account}"
        ):
            self.reap(agent)
            self.end(agent, LATE)
            self.unplace(order.task)
            return Outcome("spawn", Status.REFUSED, HIVE, detail=LATE)
        from scripts import seat_priority

        for resource in (f"hive:{order.hive}", f"slots:{order.hive}"):
            seat_priority.forget(self.store.redis, resource, f"{self.slug}/{order.task}")
        ledger_workspace.launched_on(self.store, self.slug, order.task, order.hive)
        placed = Placed(
            agent.pane_id,
            agent.harness,
            agent.account,
            model=agent.model,
            effort=agent.effort,
            profile=agent.profile,
            profile_decision=agent.profile_decision,
            execution=agent,
            route_kind=agent.route_kind,
            desired_route_kind=agent.desired_route_kind if agent.lane == "master" else None,
            launched_at=agent.launched_at,
            overlays=agent.overlays,
            launch_timings=agent.launch_timings,
            remote_control=agent.remote_control,
        )
        return Outcome("spawn", Status.OK, HIVE, placed)

    def record(self, agent: AgentRecord, order: Start, ack: Ack) -> AgentRecord:
        """A joined hive cannot write the swarm keyspace, so the controller records what it acknowledged."""
        decision = ack.execution.get("profile_decision", {})
        _match("ack host", order.hive, ack.target.get("host_id"))
        _match("profile decision type", "dict", type(decision).__name__)
        account = ack.execution.get("account", agent.account)
        if account != agent.account and not orders.resolved_master_login(
            order, account, ack.execution.get("placement", ""), decision
        ):
            _match("ack account", agent.account, account)
        kept = {
            key: agent.profile_decision[key]
            for key in ("master_placement", "placement_fallback", "placement_spill")
            if key in agent.profile_decision
        }
        live = replace(
            agent,
            account=account,
            placement=ack.execution.get("placement", agent.placement),
            runtime_target=ack.target,
            state="working",
            pane_id=ack.execution.get("pane_id", agent.pane_id),
            model=ack.execution.get("model", agent.model),
            effort=ack.execution.get("effort", agent.effort),
            profile_decision={**decision, **kept},
            launched_at=ack.execution.get("launched_at", agent.launched_at),
            launch_timings=ack.execution.get("launch_timings", agent.launch_timings),
            overlays=ack.execution.get("overlays", agent.overlays),
            remote_control=ack.execution.get("remote_control", agent.remote_control),
            member=pod_identity.named(ack.execution),
        )
        lease.require_epoch(self.store, self.slug, self.held.epoch)
        self.store.execution_registry.update(self.slug, live)
        return live

    def end(self, agent: AgentRecord, reason: str) -> None:
        lease.require_epoch(self.store, self.slug, self.held.epoch)
        release(self.store, self.slug, agent)
        self.store.redis.hset(
            self.store.key(self.slug, ENDINGS),
            agent.execution_id,
            json.dumps({"reason": reason, "generation": agent.generation}),
        )
        self.store.execution_registry.update(self.slug, replace(agent, state="ended"))

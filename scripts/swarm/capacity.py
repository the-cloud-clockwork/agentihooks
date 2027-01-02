import json
import sys
from collections.abc import Callable, Collection, Iterable, Mapping
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from hooks.context import account_sessions
from scripts import claude_quota_balancer as balancer
from scripts import codex_router, quota_state, session_bands
from scripts.routing import claude_api, codex_api, master_account, place
from scripts.routing.slots import API, INTERACTIVE, SUBSCRIPTION, account_key
from scripts.swarm import autoscale, freeze, host_budget, master_pin, plan_cap_floor, preempt, quota_pace, quota_samples
from scripts.swarm.ledger_client import pass_state
from scripts.swarm.store import AUTOMATIC, QUOTA_SCALING, AgentRecord, RedisStore, SwarmConfig

if TYPE_CHECKING:
    from scripts.routing.reservation import SlotGate

LANES = ("eng", "ci", "plan", "review")
SCALED_LANES = ("eng", "ci", "plan")
LABELS = {"claude": "Claude", "codex": "Codex"}
CODEX_SHARE = 0.3
SHARED_LANES = ("eng", "ci")
COMMENTS_LATER: ContextVar[list[Callable[[], None]] | None] = ContextVar("quota_comments_later", default=None)


@dataclass(frozen=True)
class Account:
    harness: str
    name: str
    state: str
    sessions: int
    five_left: float | None
    week_left: float | None
    cap: int | None = None
    week_resets_at: int | None = None
    kind: str = SUBSCRIPTION
    weight: int | None = None
    five_resets_at: int | None = None
    reserved: str = ""
    observed_at: float | None = field(default=None, compare=False)
    unreserved_cap: int | None = None
    unanswered: bool = False


def _left(window: balancer.QuotaWindow, now: float) -> float | None:
    return session_bands.left(window.used, window.resets_at, now)


def _state(cap: int | None, left: float | None) -> str:
    return quota_state.state(cap, left)


def _master_snapshot(environ: dict, now: float) -> dict[str, tuple[float, balancer.ProbeResult]]:
    from hooks.context import quota_usage
    from scripts.storage.errors import StoreError

    try:
        master = master_account.load(environ).get("claude")
    except (OSError, StoreError):
        return {}
    if master is None or master.kind != INTERACTIVE:
        return {}
    found = quota_usage.account_snapshot(master.slug, now)
    if found is None:
        return {}
    at, limits = found
    five, week = (
        balancer.QuotaWindow(window.get("used_percentage"), window.get("resets_at"))
        for window in (limits.get("five_hour") or {}, limits.get("seven_day") or {})
    )
    state, margin = balancer._state("allowed", week)
    return {master.slug: (at, balancer.ProbeResult(master.slug, "allowed", state, margin, five, week))}


def _known(environ: dict) -> set[str]:
    filed = {name.removeprefix(balancer.TOKEN_PREFIX) for name in balancer._current_tokens(environ)}
    return filed | set(account_sessions.token_accounts(environ).values())


def _claude(environ: dict, now: float, refresh: bool = True, worker: bool = False) -> list[Account]:
    tokens = balancer.ClaudeTokenSource()
    observed = {result.account: (at, result) for at, result in balancer.cached_observations(environ=environ)}
    if refresh:
        fresh, _ = tokens.results(environ, now)
        observed.update({result.account: (now, result) for result in fresh})
    observed.update(_master_snapshot(environ, now))
    counts = account_sessions.sessions_by_account(environ=environ)
    routed = _known(environ)
    rows = []
    for at, result in observed.values():
        token = environ.get(f"{balancer.TOKEN_PREFIX}{result.account}")
        listed = result.account in routed
        if not listed and (token or not counts.get(result.account)):
            continue
        cap = tokens.cap(result, now, environ if worker else None) if listed and session_bands.fresh(at, now) else None
        five, week = _left(result.five_hour, now), _left(result.seven_day, now)
        reset = session_bands.upcoming(result.seven_day.resets_at, now)
        five_reset = session_bands.upcoming(result.five_hour.resets_at, now)
        rows.append(
            Account(
                "claude",
                result.account,
                _state(cap, week),
                counts.get(result.account, 0),
                five,
                week,
                cap,
                reset,
                five_resets_at=five_reset,
                observed_at=at,
            )
        )
    rows += [
        Account("claude", name, "UNKNOWN", count, None, None)
        for name, count in counts.items()
        if name not in observed and name != account_sessions.API_ACCOUNT
    ]
    return rows + _api(claude_api.ClaudeApiSource(counts), "claude", environ, now)


def _api(source, harness: str, environ: dict, now: float) -> list[Account]:
    found, weight = place.api_side(source, harness, environ, now)
    live = source.sessions.get(account_sessions.API_ACCOUNT)
    if not found:
        return [Account(harness, account_sessions.API_ACCOUNT, "CLOSED", live, None, None, 0, kind=API)] if live else []
    return [
        Account(
            harness,
            slot.account,
            _state(slot.cap, None),
            slot.sessions,
            None,
            None,
            slot.cap,
            kind=API,
            weight=weight,
        )
        for slot in found
    ]


def _codex(environ: dict, now: float, refresh: bool) -> list[Account]:
    source = codex_router.CodexAccountSource(refresh=refresh)
    pool = source.pool(environ)
    counts = account_sessions.codex_sessions_by_account()
    found = source.readings(pool, environ, now)
    known = {account.name for account in pool}
    live = codex_router.routed_live(pool, counts, environ)
    found.update(codex_router.quotas(live, environ))
    rows = []
    for account in pool + live:
        quota = found.get(account.name)
        cap = codex_router.account_cap(quota, now, environ) if account.name in known else None
        observed_at = quota.observed_at if quota else None
        quota = None if quota and quota.expired else quota
        five = _left(quota.five_hour, now) if quota else None
        week = _left(quota.seven_day, now) if quota else None
        reset = session_bands.upcoming(quota.seven_day.resets_at, now) if quota else None
        five_reset = session_bands.upcoming(quota.five_hour.resets_at, now) if quota else None
        rows.append(
            Account(
                "codex",
                account.name,
                _state(cap, week),
                counts.get(account.name, 0),
                five,
                week,
                cap,
                reset,
                five_resets_at=five_reset,
                observed_at=observed_at,
            )
        )
    return rows + _api(codex_api.CodexApiSource(counts), "codex", environ, now)


def _global(environ: dict, now: float, redis: Any = None) -> list[Account]:
    from scripts.routing import aggregate

    refused = _refused(environ)
    rows = []
    reports: dict[str, dict[str, Any]] = aggregate.current(now) if redis is None else aggregate.read(redis, now)
    for row in reports.values():
        quota = row["quota"]
        five = session_bands.left(quota["five_hour"]["used"], quota["five_hour"]["resets_at"], now) if quota else None
        week = session_bands.left(quota["seven_day"]["used"], quota["seven_day"]["resets_at"], now) if quota else None
        cap = None
        if quota and session_bands.fresh(quota["observed_at"], now):
            cap = session_bands.week_cap(week) if row["harness"] == "codex" else session_bands.worker_cap(week, environ)
        weight = None
        if row["kind"] == API:
            policy = place.policy(row["harness"], environ)
            cap, weight = policy.cap, policy.weight
        if (quota and (quota.get("refused") or quota.get("expired"))) or (
            row["harness"],
            account_key(f"{row['account']}"),
        ) in refused:
            cap = 0
        rows.append(
            Account(
                row["harness"],
                row["account"],
                _state(cap, week),
                row["sessions"],
                five,
                week,
                cap,
                session_bands.upcoming(quota["seven_day"]["resets_at"], now) if quota else None,
                kind=row["kind"],
                weight=weight,
                five_resets_at=session_bands.upcoming(quota["five_hour"]["resets_at"], now) if quota else None,
                observed_at=quota["observed_at"] if quota else None,
            )
        )
    return rows


def _refused(environ: dict) -> set[tuple[str, str]]:
    """Claude accounts whose latest local probe the provider refused; a hive reading carries its own refusal."""
    latest = {
        result.account: result
        for _, result in sorted(balancer.cached_observations(environ=environ), key=lambda seen: seen[0])
    }
    return {(balancer.HARNESS, account_key(account)) for account, result in latest.items() if balancer.refused(result)}


def probe(environ: dict[str, str], now: float) -> list[Account]:
    """Probe stale Claude credentials and Codex readings, writing the caches a pass reads without ``refresh``."""
    return _claude(environ, now, True) + _codex(environ, now, True)


def accounts(environ: dict, now: float, refresh: bool = True, redis: Any = None) -> list[Account]:
    """Every account with its band cap; ``refresh`` probes stale Claude and Codex readings, which runs their CLIs.

    A ``redis`` client reads the hive quota reports on it, whatever the runtime backend setting says.
    """
    from scripts.routing import aggregate

    rows = (
        _global(environ, now, redis)
        if redis is not None or aggregate.enabled(environ)
        else _claude(environ, now, refresh) + _codex(environ, now, refresh)
    )
    return reserved_accounts(rows, environ)


def reserved_accounts(rows: list[Account], environ: Mapping[str, str]) -> list[Account]:
    from scripts.routing import reservation

    for harness in LABELS:
        rows = reserve(rows, reservation.slot_gate(harness, environ))
    return rows


def hive_accounts(store: RedisStore) -> Callable[..., list[Account]]:
    """A quota reader over the hive quota reports in ``store``, which a restarted hive controller reads at once."""

    def read(environ: dict[str, str], now: float, refresh: bool) -> list[Account]:
        """Every account with its band cap from the hive reports; ``refresh`` is ignored, hives probe their own."""
        return accounts(environ, now, refresh=refresh, redis=store.redis)

    return read


def worker_accounts(environ: dict[str, str], now: float, refresh: bool = True) -> list[Account]:
    """The quota reader of a hive spawn: every account with the Claude cap the hub admits that hive's workers by."""
    from scripts.routing import aggregate

    def rows() -> list[Account]:
        with master_account.one_reading():
            if aggregate.enabled(environ):
                return accounts(environ, now, refresh)
            return reserved_accounts(
                _claude(environ, now, refresh, worker=True) + _codex(environ, now, refresh), environ
            )

    return rows() if refresh else _asked_together(environ, rows)


def _asked_together(environ: dict[str, str], rows: Callable[[], list[Account]]) -> list[Account]:
    """ROWS with the records it reads asked for in one round, or read one by one when the store does not answer."""
    from scripts.events import state
    from scripts.hub import admission_keys
    from scripts.inbox.record_step import Moved, as_one
    from scripts.storage.errors import StoreError
    from scripts.swarm import store

    try:
        swarms = store.connect(environ)
        return as_one(swarms.redis, rows, admission_keys.accounts(swarms, swarms.slugs()), checked=False)
    except (store.Unreachable, StoreError, Moved, OSError, *state.unavailable(environ)):
        return rows()


def reserve(rows: list[Account], held: "SlotGate | None") -> list[Account]:
    if held is None:
        return rows
    return [
        replace(
            row,
            state=quota_state.CLOSED,
            cap=0,
            reserved=held.reason,
            unreserved_cap=row.cap,
            unanswered=not held.answered,
        )
        if held.closes_row(row.harness, row.kind, row.name, row.week_left)
        else row
        for row in rows
    ]


def unreserved(rows: list[Account]) -> list[Account]:
    return [
        replace(
            row,
            state=_state(row.unreserved_cap, row.week_left),
            cap=row.unreserved_cap,
            reserved="",
            unanswered=False,
        )
        if row.reserved
        else row
        for row in rows
    ]


def _seat(row: Account, cap: int) -> session_bands.Seat:
    return session_bands.Seat(
        row.harness,
        row.name,
        cap,
        row.sessions,
        row.week_resets_at,
        kind=row.kind,
        weight=row.weight,
    )


def offered(rows: list[Account], closed: Collection[tuple[str, str]] = ()) -> list[session_bands.Seat]:
    """Every row as a seat, closed and unknown rows at cap 0, so their live sessions weigh in the api share."""
    return [_seat(row, 0 if row.cap is None or (row.harness, row.name) in closed else row.cap) for row in rows]


def _side(
    offered_seats: list[session_bands.Seat], harness: str, allowed: Callable[[session_bands.Seat], bool]
) -> session_bands.Seat | None:
    api = [seat for seat in offered_seats if seat.harness == harness and seat.kind == API and allowed(seat)]
    pool = [seat for seat in offered_seats if seat.harness == harness and seat.kind != API]
    weight = sum(seat.weight for seat in api if seat.weight)
    pool_live = sum(seat.sessions for seat in pool)
    return place.place(api, [seat for seat in pool if allowed(seat)], weight, pool_live)


def pick(
    offered_seats: Iterable[session_bands.Seat], allowed: Callable[[session_bands.Seat], bool] = lambda seat: True
) -> session_bands.Seat | None:
    """The split side of each harness over every offered seat, then the allowed free seat with the fewest sessions."""
    offered_seats = list(offered_seats)
    harnesses = dict.fromkeys(seat.harness for seat in offered_seats)
    return session_bands.pick(seat for harness in harnesses if (seat := _side(offered_seats, harness, allowed)))


def free_seats(account: Account) -> int:
    return max(0, (account.cap or 0) - account.sessions)


def warning(window: str) -> str:
    return f"is at its {window} quota warning"


def _harnesses(config: SwarmConfig, lane: str) -> tuple[str, ...]:
    requested = config.lanes.get(lane, {}).get("agent")
    if requested in {"claude", "codex"}:
        return (requested,)
    return ("claude", "codex")


def _ready_indices(effective: dict, limits: dict, options: dict, cursors: dict, room) -> dict:
    ready = {}
    for lane in LANES:
        if effective[lane] >= limits[lane]:
            continue
        index = next(
            (i for i in range(cursors[lane], len(options[lane])) if any(room(lane, i, h) for h in options[lane][i])),
            None,
        )
        if index is not None:
            ready[lane] = index
    return ready


def _reserved(limits: dict, effective: dict, options: dict, cursors: dict) -> dict:
    result = {"claude": 0, "codex": 0}
    for lane in LANES:
        future = options[lane][cursors[lane] : cursors[lane] + limits[lane] - effective[lane]]
        for harness in result:
            result[harness] += sum(choice == (harness,) for choice in future)
    return result


def _shared(agents: Iterable[AgentRecord]) -> dict[str, int]:
    """The live eng and ci agents of each harness, the base the Codex share counts from."""
    return {
        harness: sum(a.lane in SHARED_LANES and a.state != "finished" and a.harness == harness for a in agents)
        for harness in ("claude", "codex")
    }


def _share(lane: str, free: list[str], eligible: list[str], shared: dict[str, int]) -> list[str]:
    """Codex alone for an eng or ci slot while Codex holds under its share and has an unreserved seat, else the free
    harnesses, or every eligible one when pinned work reserves them all."""
    short = shared["codex"] < CODEX_SHARE * (shared["claude"] + shared["codex"] + 1)
    return ["codex"] if lane in SHARED_LANES and "codex" in free and short else free or eligible


@dataclass(frozen=True)
class LaneCounts:
    """The agents each lane holds, the most it may hold this pass, and its ready urgent tasks, seated first."""

    effective: dict[str, int]
    limits: dict[str, int]
    urgent: dict[str, int]


def _allocate(
    config: SwarmConfig | None,
    lanes: LaneCounts,
    open_seats: list[session_bands.Seat],
    requirements: dict[str, Any] | None,
    accounts: dict[str, Any] | None = None,
    *,
    shared: dict[str, int],
) -> tuple[dict[str, dict[str, int]], dict[str, list[dict[str, Any]]]]:
    effective, limits = lanes.effective, lanes.limits
    allocation = {lane: {"claude": 0, "codex": 0} for lane in LANES}
    placements = {lane: [] for lane in LANES}
    options = (
        {lane: requirements.get(lane, []) for lane in LANES}
        if requirements
        else {lane: [_harnesses(config, lane)] * limits[lane] for lane in LANES}
    )
    cursors = dict.fromkeys(LANES, 0)
    held = {(seat.harness, seat.account): seat for seat in open_seats}

    def usable(lane, index, seat):
        allowed = (accounts or {}).get(lane, {}).get(index)
        return allowed is None or (seat.harness, seat.account) in allowed

    def room(lane, index, harness):
        return sum(s.free for s in held.values() if s.harness == harness and usable(lane, index, s))

    while True:
        remaining = {h: sum(s.free for s in held.values() if s.harness == h) for h in ("claude", "codex")}
        ready = _ready_indices(effective, limits, options, cursors, room)
        if not ready:
            return allocation, placements
        lane = min(ready, key=lambda name: (len(placements[name]) >= lanes.urgent.get(name, 0), effective[name]))
        index = ready[lane]
        cursors[lane] = index
        reserved = _reserved(limits, effective, options, cursors)
        eligible = [h for h in options[lane][index] if room(lane, index, h)]
        spare = _share(lane, [h for h in eligible if remaining[h] > reserved[h]], eligible, shared)
        seat = pick(held.values(), lambda s: s.harness in spare and usable(lane, index, s))
        held[(seat.harness, seat.account)] = replace(seat, sessions=seat.sessions + 1)
        allocation[lane][seat.harness] += 1
        placements[lane].append({"index": index, "harness": seat.harness, "account": seat.account})
        if lane in SHARED_LANES:
            shared[seat.harness] += 1
        cursors[lane] += 1
        effective[lane] += 1


def _configured(config: SwarmConfig) -> dict[str, int]:
    return dict(zip(LANES, (config.max_eng, config.max_ci, config.max_plan, config.max_review), strict=True))


def _capped(config: SwarmConfig, live: Mapping[str, int], demand: Mapping[str, int]) -> SwarmConfig:
    """The config with its lane caps cut to a total of max agents; a second cut changes nothing."""
    caps = autoscale.trimmed(_configured(config), live, demand, config.max_agents)
    return replace(config, max_eng=caps["eng"], max_ci=caps["ci"], max_plan=caps["plan"], max_review=caps["review"])


def _scaled(counts: dict[str, int]) -> dict[str, int]:
    """The counts of the eng, ci and plan lanes, the ceilings autoscale starts from before its first decision."""
    return {lane: counts.get(lane, 0) for lane in SCALED_LANES}


def _busy(agents: list[Any]) -> dict[str, int]:
    return {lane: sum(a.lane == lane and a.state != "finished" for a in agents) for lane in LANES}


def _open(observations: list[Account], warned: dict[tuple[str, str], str]) -> list[Account]:
    return [row for row in observations if (row.harness, row.name) not in warned]


def _placeable(rows: list[Account]) -> dict[str, int]:
    return {
        h: sum(free_seats(row) for row in rows if row.harness == h and row.kind != API) for h in ("claude", "codex")
    }


def no_spawns(since_ms: int) -> int:
    return 0


Pace = Mapping[tuple[str, str], float | None]


def no_pace(observations: Iterable[Account] = ()) -> Pace:
    """No burn estimate for any account, so every paced cap stays the band cap."""
    return {}


def no_reserved(slug: str, now_ms: int) -> frozenset[str]:
    return frozenset()


def pace_estimates(redis: Any, observations: Iterable[Account]) -> dict[tuple[str, str], float | None]:
    """The burn estimate of each subscription account from the quota samples stored for it."""
    return {
        (row.harness, row.name): quota_pace.estimate(
            [quota_samples.decode(raw) for raw in redis.lrange(quota_samples.key(row.harness, row.name), 0, -1)]
        )
        for row in observations
        if row.kind != API
    }


def paced(rows: list[Account], pace: Pace, now: float) -> list[Account]:
    """Each subscription account with its cap taken from its paced budget; api accounts keep theirs."""
    return [
        row if row.kind == API else replace(row, cap=quota_pace.paced_cap(row, pace.get((row.harness, row.name)), now))
        for row in rows
    ]


def pace_view(rows: list[Account], pace: Pace, now: float) -> dict[str, dict[str, Any]]:
    """Per harness: the paced session budget, the mean burn of the accounts with an estimate and the hours to the
    nearest weekly reset still ahead."""
    view: dict[str, dict[str, Any]] = {}
    for harness in ("claude", "codex"):
        own = [row for row in rows if row.harness == harness and row.kind != API]
        burns = [b for b in (pace.get((row.harness, row.name)) for row in own) if b is not None]
        resets = [row.week_resets_at for row in own if row.week_resets_at is not None and row.week_resets_at > now]
        view[harness] = {
            "budget": sum(row.cap or 0 for row in own),
            "burn": round(sum(burns) / len(burns), 2) if burns else None,
            "hours": round((min(resets) - now) / 3600, 1) if resets else None,
        }
    return view


@dataclass(frozen=True)
class ScaleInputs:
    observations: list[Account]
    agents: list
    demand: dict | None
    host: Callable[[], host_budget.HostSample | host_budget.Room | None]
    previous: dict
    warned: dict = field(default_factory=dict)
    spent: Callable[[int], int] = no_spawns
    now_ms: int = 0
    reserved: frozenset[str] = frozenset()
    pace: Callable[[], Pace] = field(default=no_pace, compare=False)


def host_room(config: SwarmConfig, inputs: ScaleInputs) -> dict:
    stored = inputs.previous.get("host") or (inputs.previous.get("autoscale") or {}).get("host") or {}
    previous = stored["room"] if stored.get("room") is not None else stored.get("last")
    found = host_budget.spawn_room(config, inputs.host(), previous)
    host = {"room": found.room, "reason": found.reason, "limit": found.limit, "held": found.held}
    return host if found.room is not None else {**host, "last": previous}


def granted(host: dict, previous: dict, now_ms: int) -> dict:
    """A held room keeps the time it was first granted, so spawns since then still count against it."""
    since = (previous.get("host") or {}).get("granted_at", now_ms) if host["held"] else now_ms
    return {**host, "granted_at": since}


def unspent(host: dict, spent: Callable[[int], int]) -> int | None:
    """The room less the spawns since it was granted, counted as the spawn gate counts them."""
    if host["room"] is None:
        return None
    return max(0, host["room"] - spent(host["granted_at"]))


def quota_seats(observations: list[Account], warned: dict[tuple[str, str], Any]) -> int:
    """The free quota seats autoscale places against, warned accounts and API keys left out."""
    return sum(_placeable(_open(observations, warned)).values())


def inputs_seats(inputs: ScaleInputs) -> int:
    """The free quota seats of the autoscale inputs, their warned accounts left out."""
    return quota_seats(inputs.observations, inputs.warned)


def warned_accounts(observations: list[Account], environ: dict[str, str]) -> dict[tuple[str, str], Any]:
    """Each observed account past its quota handoff threshold, keyed by harness and name, with the window it crossed."""
    from scripts.swarm import quota_handoff

    thresholds = quota_handoff.Thresholds.from_env(environ)
    return {
        (row.harness, row.name): window for row in observations if (window := quota_handoff.trigger(row, thresholds))
    }


def _quota_rows(config: SwarmConfig, inputs: ScaleInputs) -> tuple[list[Account], dict[str, dict[str, Any]] | None]:
    rows = _open(inputs.observations, inputs.warned)
    if config.scaling != QUOTA_SCALING:
        return rows, None
    now, estimates = inputs.now_ms / 1000, inputs.pace()
    rows = paced(rows, estimates, now)
    return rows, pace_view(rows, estimates, now)


def autoscaled(
    config: SwarmConfig, inputs: ScaleInputs, host: dict | None = None
) -> tuple[SwarmConfig, dict[str, Any] | None]:
    demand: dict[str, int] = inputs.demand or dict.fromkeys(LANES, 0)
    if config.scaling not in AUTOMATIC:
        return _capped(plan_cap_floor.manual(config, demand), _busy(inputs.agents), demand), None
    host = host or granted(host_room(config, inputs), inputs.previous, inputs.now_ms)
    stored = inputs.previous.get("autoscale") or {}
    previous = {
        "ceilings": stored.get("ceilings") or _scaled(_configured(config)),
        "pending_raise": stored.get("pending_raise") or {"target": None, "ticks": 0},
    }
    demand = autoscale.Demand(
        {lane: demand.get(lane, 0) for lane in LANES},
        autoscale.urgent_counts(demand),
        inputs.reserved,
        config.max_agents,
    )
    rows, pace = _quota_rows(config, inputs)
    free = _placeable(rows)
    live = _busy(inputs.agents)
    ready = plan_cap_floor.within(config, demand, live)
    decision = autoscale.calculate(
        live,
        free,
        unspent(host, inputs.spent),
        ready,
        previous,
        now_ms=inputs.now_ms,
        review=autoscale.Review(config.review_share, _harnesses(config, autoscale.REVIEW)),
    )
    decision["reason"] += plan_cap_floor.bounded(config, demand, ready)
    caps = plan_cap_floor.held(config, plan_cap_floor.ceilings(decision["ceilings"], demand), demand)
    reviewers = caps.get(autoscale.REVIEW, config.max_review)
    scaled = replace(config, max_eng=caps["eng"], max_ci=caps["ci"], max_plan=caps["plan"], max_review=reviewers)
    scaled = _capped(scaled, live, demand)
    decision["ceilings"] = {lane: _configured(scaled)[lane] for lane in caps}
    return scaled, {**decision, "host": host, **({"pace": pace} if pace else {})}


def ready_work(
    slug: str, store: RedisStore, doc: dict[str, Any]
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    from scripts.swarm import dispatcher, swarm_lanes
    from scripts.swarm.tick import ready_by_lane

    rows = {task["id"]: task for task in doc["tasks"]}
    dispatched = dispatcher.claim_key(store.config(slug), doc, swarm_lanes.held_tasks(store.agents(slug)))
    return rows, ready_by_lane(slug, store, rows, doc, LANES, dispatched)  # pyright: ignore[reportUnknownArgumentType]


def ready_demand(ready: dict[str, list[dict[str, Any]]]) -> autoscale.Demand:
    """Each lane's ready task count, carrying how many of those ready tasks are urgent."""
    return autoscale.Demand(
        {lane: len(tasks) for lane, tasks in ready.items()},
        {lane: sum(task.get("rank") == "urgent" for task in tasks) for lane, tasks in ready.items()},
    )


def live_inputs(slug: str, store: RedisStore, ledger: Any, environ: dict[str, str], now_ms: int) -> ScaleInputs:
    """The tick's own scale inputs: ready work less fresh placement refusals, quota without a refresh, live agents."""
    from scripts.swarm.tick import _ended

    rows, ready = ready_work(slug, store, freeze.watched(slug, store, ledger, pass_state(ledger, slug)))
    ready, _ = placement_ready(store, slug, ready, now_ms)
    observations = accounts(environ, now_ms / 1000, refresh=False)
    warned = warned_accounts(observations, environ)
    agents = [agent for agent in store.agents(slug) if not _ended(agent, rows)]
    demand = ready_demand(ready)
    spent = spawn_counter(store, now_ms)
    reserved = preempt.reserved_lanes(store, slug, now_ms)
    host = host_budget.read_host
    if host_budget.deployed(environ):
        from scripts.swarm_v2 import deployed

        host = deployed.worker_host(environ, slug, store)
    pace = partial(pace_estimates, store.redis, observations)
    return ScaleInputs(observations, agents, demand, host, read(store, slug), warned, spent, now_ms, reserved, pace)


def tick_host(inputs: ScaleInputs) -> dict[str, Any] | None:
    """The host room the tick last granted, so a preview autoscales on the room the tick spawns against."""
    stored = inputs.previous.get("host") or {}
    return stored if stored.get("room") is not None and "granted_at" in stored else None


def spawn_counter(store: RedisStore, now_ms: int) -> Callable[[int], int]:
    from scripts.swarm.tick import host_spent

    return lambda since_ms: host_spent(store, since_ms, now_ms)


def feed_spent(runtime: Any, store: RedisStore, now_ms: int) -> None:
    if hasattr(runtime, "quota_spent"):
        runtime.quota_spent(spawn_counter(store, now_ms))
    if hasattr(runtime, "quota_paced"):
        runtime.quota_paced(partial(pace_estimates, store.redis))
    if hasattr(runtime, "quota_reserved"):
        runtime.quota_reserved(partial(preempt.reserved_lanes, store))


def fixture_inputs(readings: dict) -> ScaleInputs:
    from scripts.swarm.store import AgentRecord

    agents = [
        AgentRecord(f"{lane}-{n}", lane, "") for lane, count in readings.get("live", {}).items() for n in range(count)
    ]
    sample = host_budget.HostSample(**readings["host"])
    return ScaleInputs(
        [Account(**row) for row in readings["accounts"]],
        agents,
        readings.get("demand"),
        lambda: sample,
        readings.get("previous", {}),
    )


def record(row: Account) -> dict[str, Any]:
    """The stored row; pool rows keep their pre-api fields so decisions without an api stay byte identical."""
    dropped = set() if row.kind == API else {"kind", "weight"}
    dropped |= {"unreserved_cap"}
    dropped |= set() if row.reserved else {"reserved"}
    dropped |= set() if row.unanswered else {"unanswered"}
    dropped |= set() if row.observed_at is not None else {"observed_at"}
    return {key: value for key, value in row.__dict__.items() if key not in dropped}


def _api_reason(row: Account) -> str:
    weight = "" if row.weight is None else f" at weight {row.weight}"
    return f"; {LABELS[row.harness]} api is {row.state.lower()}{weight}"


def _without_work(lanes: list[str]) -> str:
    if not lanes:
        return ""
    if len(lanes) == 1:
        return f"{lanes[0]} has no more ready tasks; "
    return f"{', '.join(lanes[:-1])} and {lanes[-1]} have no more ready tasks; "


def _worker_seats(
    config: SwarmConfig, observations: list[Account], agents: list[Any], warned: dict[tuple[str, str], str]
) -> list[session_bands.Seat]:
    seats = offered(observations, warned)
    master = master_pin.lane(config)
    if master is None or master.get("agent") == "codex":
        return seats
    if master_pin.pinned(master, observations, agents, config.slug):
        return seats
    if any(
        agent.lane == "master" and agent.state != "finished" and (agent.harness, agent.account) not in warned
        for agent in agents
    ):
        return seats
    reserved = pick(seats, lambda seat: seat.harness == "claude" and seat.kind == SUBSCRIPTION)
    return [replace(seat, cap=seat.cap - 1) if seat == reserved else seat for seat in seats]


def numeric_inputs(
    config: SwarmConfig,
    observations: list[Account],
    agents: list[Any],
    demand: dict[str, Any] | None,
    requirements: dict[str, Any] | None,
    accounts: dict[str, Any] | None,
    warned: dict[tuple[str, str], str],
) -> dict[str, Any]:
    busy = _busy(agents)
    return {
        "configured": _configured(_capped(config, busy, demand or {})),
        "busy": busy,
        "shared": _shared(agents),
        "observations": [record(row) for row in observations],
        "seats": [asdict(seat) for seat in _worker_seats(config, observations, agents, warned)],
        "harnesses": {lane: list(_harnesses(config, lane)) for lane in LANES},
        "demand": None if demand is None else {lane: demand.get(lane, 0) for lane in LANES},
        "urgent": autoscale.urgent_counts(demand),
        "requirements": None
        if requirements is None
        else {lane: [list(option) for option in options] for lane, options in requirements.items() if lane in LANES},
        "accounts": None
        if accounts is None
        else {
            lane: {index: [list(pair) for pair in sorted(allowed)] for index, allowed in indices.items()}
            for lane, indices in accounts.items()
            if lane in LANES
        },
        "warned": [[harness, name, window] for (harness, name), window in warned.items()],
    }


def _decision_reason(
    configured: dict[str, int],
    effective: dict[str, int],
    limits: dict[str, int],
    observations: list[Account],
    warned: dict[tuple[str, str], str],
    placeable: dict[str, int],
) -> str:
    restricted = sorted({row.state.lower() for row in observations if row.state != "OPEN" and row.kind != API})
    idle = [lane for lane in LANES if effective[lane] == limits[lane] < configured[lane]]
    reason = _without_work(idle)
    reason += "accounts have quota" if not restricted else "accounts are " + ", ".join(restricted)
    reason += f"; Claude has {placeable['claude']} free seats and Codex has {placeable['codex']} free seats"
    reason += "".join(f", {harness} {name} {warning(window)}" for (harness, name), window in warned.items())
    reason += "".join(_api_reason(row) for row in observations if row.kind == API)
    return reason


def numeric_decision(found: dict[str, Any]) -> dict[str, Any]:
    configured, busy, demand = found["configured"], found["busy"], found["demand"]
    effective = {lane: min(configured[lane], busy[lane]) for lane in LANES}
    limits = {
        lane: min(configured[lane], busy[lane] + demand.get(lane, 0)) if demand is not None else configured[lane]
        for lane in LANES
    }
    observations = [Account(**row) for row in found["observations"]]
    warned = {(harness, name): window for harness, name, window in found["warned"]}
    placeable = _placeable(_open(observations, warned))
    options = (
        {lane: found["requirements"].get(lane, []) for lane in LANES}
        if found["requirements"]
        else {lane: [found["harnesses"][lane]] * limits[lane] for lane in LANES}
    )
    accounts = (
        None
        if found["accounts"] is None
        else {
            lane: {index: {tuple(pair) for pair in allowed} for index, allowed in indices.items()}
            for lane, indices in found["accounts"].items()
        }
    )
    allocation, placements = _allocate(
        None,
        LaneCounts(effective, limits, found["urgent"]),
        [session_bands.Seat(**seat) for seat in found["seats"]],
        options,
        accounts,
        shared=dict(found["shared"]),
    )
    reason = _decision_reason(configured, effective, limits, observations, warned, placeable)
    return {
        "configured": configured,
        "effective": effective,
        "placeable": placeable,
        "reason": reason,
        "accounts": [record(row) for row in observations],
        "allocation": allocation,
        "placements": placements,
    }


def calculate(
    config: SwarmConfig,
    observations: list[Account],
    agents: list,
    demand: dict | None = None,
    requirements: dict | None = None,
    accounts: dict | None = None,
    warned: dict | None = None,
) -> dict:
    busy = _busy(agents)
    configured = _configured(_capped(config, busy, demand or {}))
    effective = {lane: min(configured[lane], busy[lane]) for lane in LANES}
    limits = {
        lane: min(configured[lane], busy[lane] + demand.get(lane, 0)) if demand is not None else configured[lane]
        for lane in LANES
    }
    warned = warned or {}
    open_rows = _open(observations, warned)
    placeable = _placeable(open_rows)
    allocation, placements = _allocate(
        config,
        LaneCounts(effective, limits, autoscale.urgent_counts(demand)),
        _worker_seats(config, observations, agents, warned),
        requirements,
        accounts,
        shared=_shared(agents),
    )
    reason = _decision_reason(configured, effective, limits, observations, warned, placeable)
    return {
        "configured": configured,
        "effective": effective,
        "placeable": placeable,
        "reason": reason,
        "accounts": [record(row) for row in observations],
        "allocation": allocation,
        "placements": placements,
    }


def read(store: Any, slug: str) -> dict[str, Any]:
    value = store.redis.get(store.key(slug, "quota-capacity"))
    return json.loads(value) if value else {}


def _current(decision: dict[str, Any], config: SwarmConfig) -> bool:
    return config.scaling in AUTOMATIC and "autoscale" in decision


def caps(decision: dict[str, Any], config: SwarmConfig, demand: dict[str, int] | None = None) -> dict[str, int]:
    if _current(decision, config):
        return decision["effective"]
    return _configured(plan_cap_floor.manual(config, demand or {}))


def shown(decision: dict[str, Any], config: SwarmConfig, demand: dict[str, int]) -> dict[str, Any]:
    if not decision or _current(decision, config):
        return decision
    stored = caps(decision, config, demand)
    split = decision.get("configured", {})
    last = {lane: min(cap, split.get(lane, 0)) for lane, cap in stored.items()}
    held = autoscale.trimmed(stored, last, demand, config.max_agents)
    cut = f" cut to max agents {config.max_agents}" if held != stored else ""
    reason = f"the configured caps{cut} are in force under {config.scaling} scaling; {decision['reason']}"
    return {**decision, "configured": held, "effective": held, "reason": reason}


def status_line(decision: dict) -> str:
    if not decision:
        return "quota capacity has not been observed"
    caps = decision["effective"]
    return f"quota capacity eng {caps['eng']} ci {caps['ci']} plan {caps['plan']} because {decision['reason']}"


def with_launches(store: Any, slug: str, ready: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """Each ready task with its handoff envelope and launch assignment, those of all tasks read in two requests."""
    ids = [task["id"] for tasks in ready.values() for task in tasks]
    if not ids:
        return {lane: [] for lane in ready}
    envelopes = store.handoff_envelopes(slug, ids)
    saved = dict(zip(ids, store.redis.hmget(store.key(slug, "launch-assignments"), ids), strict=True))
    return {
        lane: [
            {
                **task,
                "handoff_envelope": envelopes[task["id"]],
                "launch_assignment": json.loads(saved[task["id"]] or "{}"),
            }
            for task in tasks
        ]
        for lane, tasks in ready.items()
    }


def placement_ready(
    store: RedisStore, slug: str, ready: dict[str, list[dict[str, Any]]], now_ms: int
) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    from scripts.hive import placement_waits

    refused: dict[str, dict[str, Any]] = placement_waits.read(store, slug)
    eligible, actions = {}, []
    for lane, tasks in ready.items():
        eligible[lane] = []
        for task in tasks:
            wait = refused.get(task["id"])
            if (
                wait
                and wait["lane"] == lane
                and now_ms - wait.get("seen_at", wait["started_at"]) < placement_waits.FRESH_MS
            ):
                actions.append(f"capacity skipped {lane} task {task['id']}: fresh placement refusal: {wait['reason']}")
            else:
                eligible[lane].append(task)
    return eligible, actions


def pins(
    config: SwarmConfig,
    decision: Mapping[str, Any],
    ready: Mapping[str, list[dict[str, Any]]],
    previous: Mapping[str, Any],
    now_ms: int,
) -> dict[str, Any]:
    """Each lane offered only one harness, under the decision's ``pins`` key: the pin, when a capacity pass first saw
    it, the other harness's free quota seats and the ready lane tasks this pass placed nowhere while the lane sat below
    its ceiling. No key when no lane is pinned, so a pin that clears or changes starts its age again."""
    seen = previous.get("pins", {})
    found = {}
    for lane in LANES:
        offered = _harnesses(config, lane)
        if len(offered) != 1:
            continue
        pin, other = offered[0], next(harness for harness in LABELS if harness not in offered)
        before = seen.get(lane, {})
        room = decision["effective"][lane] < decision["configured"][lane]
        found[lane] = {
            "agent": pin,
            "since": before["since"] if before.get("agent") == pin else now_ms,
            "other": other,
            "free": decision["placeable"][other],
            "waiting": [task["id"] for task in ready.get(lane, []) if room and task["id"] not in decision["tasks"]],
        }
    return {"pins": found} if found else {}


def prepare(slug: str, config: Any, store: Any, ledger: Any, runtime: Any, now_ms: int) -> dict[str, Any]:
    from scripts.swarm.tick import _ended

    rows, ready = ready_work(slug, store, freeze.watched(slug, store, ledger, pass_state(ledger, slug)))
    ready, skipped = placement_ready(store, slug, ready, now_ms)
    demand = ready_demand(ready)
    requirements = None
    if hasattr(runtime, "quota_requirements"):
        requirements = runtime.quota_requirements(config, with_launches(store, slug, ready))
    agents = [agent for agent in store.agents(slug) if not _ended(agent, rows)]
    previous = read(store, slug)
    if hasattr(runtime, "quota_previous"):
        runtime.quota_previous(previous)
    feed_spent(runtime, store, now_ms)
    return {
        "rows": rows,
        "ready": ready,
        "demand": demand,
        "requirements": requirements,
        "agents": agents,
        "previous": previous,
        "skipped": skipped,
    }


def apply(
    slug: str,
    config: Any,
    store: Any,
    ledger: Any,
    runtime: Any,
    now_ms: int,
    prepared: dict[str, Any] | None = None,
) -> list[str]:
    reader = getattr(runtime, "quota_capacity", None)
    if reader is None:
        return []
    from scripts.swarm.ledger_client import LedgerRefused

    found = prepared if prepared is not None else prepare(slug, config, store, ledger, runtime, now_ms)
    rows, ready, previous = found["rows"], found["ready"], found["previous"]
    decision = found.get("decision")
    if decision is None:
        decision = reader(config, found["agents"], now_ms / 1000, found["demand"], found["requirements"])
    decision["tasks"] = {
        ready[lane][slot["index"]]["id"]: slot["harness"]
        for lane, slots in decision["placements"].items()
        for slot in slots
    }
    decision |= pins(config, decision, ready, previous, now_ms)
    changed = any(previous.get(key) != decision[key] for key in ("configured", "effective", "reason"))
    decision["at"] = now_ms if changed else previous["at"]
    decision["observed_at"] = now_ms
    text = status_line(decision)
    store.redis.set(store.key(slug, "quota-capacity"), json.dumps(decision))
    if changed and rows:
        task = next((row for row in rows.values() if not row.get("done")), next(iter(rows.values())))

        def comment() -> None:
            try:
                if hasattr(ledger, "capacity_comment"):
                    ledger.capacity_comment(slug, task["id"], text, now_ms)
                else:
                    ledger.comment(slug, task["id"], text, by="swarm")
            except LedgerRefused as exc:
                print(f"swarm notice dropped, the ledger refused it: {exc}", file=sys.stderr)

        later = COMMENTS_LATER.get()
        if later is None:
            comment()
        else:
            later.append(comment)
    return found["skipped"] + ([text] if changed else [])

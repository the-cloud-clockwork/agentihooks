"""Fleet quota observations: one newest provider-window reading per account and harness, published under a launch
grant so the account and source execution come from the grant. A stale report never replaces a newer one, and a
missing, failed or aged reading is unknown, never full capacity. Infrastructure and operator budgets stay out."""

import json
import math
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from functools import cache
from typing import TYPE_CHECKING, Any

from scripts import session_bands
from scripts.claude_quota_balancer import ProbeResult, QuotaWindow
from scripts.swarm import lease
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import RedisStore, SwarmError
from scripts.swarm_v2.auth_context import Registration

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

FLAG = "AGENTIHOOKS_FLEET_QUOTA"
HARNESSES = frozenset({"claude", "codex"})
STATUSES = frozenset({"allowed", "allowed_warning", "rejected", "error"})
REPORT_FIELDS = ("observed_ms", "provider_status", "five_used", "week_used", "five_reset", "week_reset")
REQUIRED = frozenset({"observed_ms", "provider_status"})
OBSERVED, UNKNOWN, EXPIRED = "observed", "unknown", "expired"
ADMIT, WAIT, HANDOFF = "admit", "wait", "handoff"
FRESH_SECONDS = session_bands.FRESH_SECONDS
MIN_ROUTING_LEFT = 5.0
SKEW_MS = 60_000
WAIT_MS = 5 * 60 * 1000
HISTORY = 50
WRITE_ATTEMPTS = 5
STALE = f"{ROOT}:quota-stale"


@dataclass(frozen=True)
class Observation:
    account: str
    harness: str
    execution_id: str
    generation: int
    observed_ms: int
    provider_status: str
    five_used: float | None = None
    week_used: float | None = None
    five_reset: float | None = None
    week_reset: float | None = None

    def probe(self, known: bool = True) -> ProbeResult:
        failed = not known or self.provider_status == "error"
        five = QuotaWindow() if failed else QuotaWindow(self.five_used, self.five_reset)
        week = QuotaWindow() if failed else QuotaWindow(self.week_used, self.week_reset)
        return ProbeResult(self.account, self.provider_status, "FLEET", None, five, week)


@dataclass(frozen=True)
class Reading:
    account: str
    harness: str
    state: str
    age_seconds: float | None = None
    routing_left: float | None = None
    five_left: float | None = None
    week_left: float | None = None


@dataclass(frozen=True)
class Admission:
    action: str
    account: str
    until_ms: int = 0
    reason: str = ""


def encode(observation: Observation) -> str:
    return json.dumps(asdict(observation))


def decode(raw: str) -> Observation:
    return Observation(**json.loads(raw))


def latest_key(harness: str) -> str:
    return f"{ROOT}:quota:{harness}"


def history_key(account: str, harness: str) -> str:
    return f"{ROOT}:quota-history:{harness}:{account}"


def wait_key(account: str, harness: str) -> str:
    return f"{ROOT}:quota-waits:{harness}:{account}"


def latest_all(redis: "StoreClient", harness: str) -> dict[str, Observation]:
    found = {}
    for account, raw in redis.hgetall(latest_key(harness)).items():
        try:
            observed = decode(raw)
            _report({field: getattr(observed, field) for field in REPORT_FIELDS}, math.inf)
        except (ValueError, TypeError, SwarmError):
            continue
        found[account] = observed
    return found


def _number(value: object, low: float, high: float) -> bool:
    return value is None or (type(value) in (int, float) and low <= value <= high)


def _report(report: object, now: int) -> dict:
    if not isinstance(report, dict) or not REQUIRED <= set(report) <= set(REPORT_FIELDS):
        raise SwarmError("invalid_request")
    observed = report["observed_ms"]
    if type(observed) is not int or not 0 < observed <= now + SKEW_MS:
        raise SwarmError("invalid_request")
    if not isinstance(report["provider_status"], str) or report["provider_status"] not in STATUSES:
        raise SwarmError("invalid_request")
    used = (report.get("five_used"), report.get("week_used"))
    resets = (report.get("five_reset"), report.get("week_reset"))
    if not all(_number(value, 0, 100) for value in used) or not all(_number(value, 1, math.inf) for value in resets):
        raise SwarmError("invalid_request")
    return {field: report.get(field) for field in REPORT_FIELDS}


def _hive_reading(account: str, harness: str, reading: Any, now_ms: int) -> Observation | None:
    """One hive quota entry as an observation, or None when it fails the fleet report checks."""
    try:
        five, week = reading["five_hour"], reading["seven_day"]
        observed = Observation(
            account,
            harness,
            "",
            0,
            int(reading["observed_at"] * 1000),
            "allowed",
            five["used"],
            week["used"],
            five["resets_at"],
            week["resets_at"],
        )
        _report({field: getattr(observed, field) for field in REPORT_FIELDS}, now_ms)
    except (KeyError, TypeError, ValueError, SwarmError):
        return None
    return replace(observed, provider_status=EXPIRED) if reading.get("expired") else observed


HiveReadings = Callable[["StoreClient", int], list[dict[str, Any]]]


def hive_readings(redis: "StoreClient", now_ms: int) -> list[dict[str, Any]]:
    """The quota readings each live hive published, by harness and account."""
    from scripts.hive import registry

    found: list[dict[str, Any]] = []
    for hive in registry.hives(redis):  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        live = registry.live(hive, now_ms)  # pyright: ignore[reportUnknownArgumentType]
        raw = redis.get(f"{registry.key(hive['id'])}:quota") if live else None  # pyright: ignore[reportUnknownArgumentType]
        if not isinstance(raw, str):
            continue
        try:
            found.append(dict(json.loads(raw)))
        except (ValueError, TypeError):
            continue
    return found


def hive_observation(
    redis: "StoreClient", account: str, harness: str, now_ms: int, read: HiveReadings = hive_readings
) -> Observation | None:
    """The newest valid reading a live hive published for the account, matched whatever its name separators."""
    from scripts.routing.slots import account_key

    wanted = account_key(f"{harness}:{account}")
    found = [
        observed
        for readings in read(redis, now_ms)
        for slot, reading in readings.items()
        if account_key(slot) == wanted and (observed := _hive_reading(account, harness, reading, now_ms))
    ]
    return max(found, key=lambda observed: observed.observed_ms, default=None)


class QuotaObservations:
    """The authorization callback must validate a scoped launch grant on every publish; the account comes from it."""

    def __init__(
        self,
        store: RedisStore,
        slug: str,
        authorize: Callable[[str], Registration],
        clock: Callable[[], int] | None = None,
        hives: HiveReadings = hive_readings,
        published: Callable[[str], dict[str, str]] | None = None,
    ) -> None:
        self.store, self.slug, self.authorize = store, slug, authorize
        self._hives, self._published = hives, published or self._stored
        self.clock = clock or (lambda: lease.now_ms(store))

    def _grant(self, token: str) -> Registration:
        grant = self.authorize(token) if token else None
        if not isinstance(grant, Registration) or grant.swarm_id != self.slug:
            raise SwarmError("forbidden_scope")
        return grant

    def _transact(self, key: str, decide: Callable) -> object:
        from scripts.storage.errors import Changed

        for _ in range(WRITE_ATTEMPTS):
            with self.store.redis.pipeline() as pipe:
                try:
                    pipe.watch(key)
                    writes, result = decide(pipe)
                    if writes:
                        pipe.multi()
                        writes(pipe)
                        pipe.execute()
                    return result
                except Changed:
                    continue
        raise SwarmError("dependency_unavailable")

    def publish(self, token: str, harness: str, report: object) -> Observation:
        """The newest observation stored for the grant's account after this report."""
        if harness not in HARNESSES:
            raise SwarmError("invalid_request")
        fields = _report(report, self.clock())
        grant = self._grant(token)
        observation = Observation(grant.account, harness, grant.execution_id, grant.generation, **fields)
        key = latest_key(harness)

        def decide(pipe):
            raw = pipe.hget(key, grant.account)
            stored = decode(raw) if raw else None
            if stored and stored.observed_ms >= observation.observed_ms:
                return None, stored

            def writes(pipe):
                pipe.hset(key, grant.account, encode(observation))
                pipe.lpush(history_key(grant.account, harness), encode(observation))
                pipe.ltrim(history_key(grant.account, harness), 0, HISTORY - 1)

            return writes, observation

        kept = self._transact(key, decide)
        if kept != observation:
            self.store.redis.hincrby(STALE, f"{harness}:{grant.account}")
        return kept

    def latest(self, account: str, harness: str) -> Observation | None:
        """The newer of the published fleet observation and the newest live hive reading for the account."""
        raw = self._published(harness).get(account)
        published = decode(raw) if raw else None
        hive = hive_observation(self.store.redis, account, harness, self.clock(), self._hives)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        if published is None or (hive is not None and hive.observed_ms > published.observed_ms):
            return hive
        return published

    def _stored(self, harness: str) -> dict[str, str]:
        return self.store.redis.hgetall(latest_key(harness))  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]

    def listing(self) -> "QuotaObservations":
        """These observations with the published and the hive readings each read once, for a listing of accounts."""
        hives = cache(lambda: hive_readings(self.store.redis, self.clock()))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        return QuotaObservations(
            self.store, self.slug, self.authorize, self.clock, lambda redis, now_ms: hives(), cache(self._stored)
        )

    def history(self, account: str, harness: str) -> list[Observation]:
        return [decode(raw) for raw in self.store.redis.lrange(history_key(account, harness), 0, -1)]

    def stale_reports(self, account: str, harness: str) -> int:
        return int(self.store.redis.hget(STALE, f"{harness}:{account}") or 0)

    def quota_observation_age_seconds(self, account: str, harness: str) -> float | None:
        observation = self.latest(account, harness)
        return None if observation is None else (self.clock() - observation.observed_ms) / 1000

    def reading(self, account: str, harness: str) -> Reading:
        observation = self.latest(account, harness)
        if observation is None:
            return Reading(account, harness, UNKNOWN)
        now = self.clock()
        age = (now - observation.observed_ms) / 1000
        if observation.provider_status == EXPIRED:
            return Reading(account, harness, EXPIRED, age)
        five = session_bands.left(observation.five_used, observation.five_reset, now / 1000)
        week = session_bands.left(observation.week_used, observation.week_reset, now / 1000)
        if observation.provider_status == "error" or week is None or age > FRESH_SECONDS:
            return Reading(account, harness, UNKNOWN, age)
        room = (
            0.0
            if observation.provider_status == "rejected"
            else week
            if harness == "codex" or five is None
            else min(five, week)
        )
        return Reading(account, harness, OBSERVED, age, room, five, week)

    def cap(self, account: str, harness: str) -> int:
        reading = self.reading(account, harness)
        if reading.state == UNKNOWN:
            return 0
        if not reading.routing_left:
            return 0
        if harness == "claude":
            from scripts.routing import reservation

            if reservation.primary_reserved(account, reading.week_left, os.environ):
                return 0
        return (
            session_bands.week_cap(reading.week_left)
            if harness == "codex"
            else session_bands.cap(reading.five_left, reading.week_left)
        )

    def _room(self, account: str, harness: str) -> bool:
        reading = self.reading(account, harness)
        if reading.state != OBSERVED or reading.routing_left < MIN_ROUTING_LEFT:
            return False
        if harness == "claude":
            from scripts.routing import reservation

            if reservation.primary_reserved(account, reading.week_left, os.environ):
                return False
        return True

    def admit(self, account: str, harness: str, handoff: str | None = None) -> Admission:
        if self._room(account, harness):
            return Admission(ADMIT, account)
        reason = "unknown" if self.reading(account, harness).state == UNKNOWN else "exhausted"
        if handoff and self._room(handoff, harness):
            return Admission(HANDOFF, handoff, 0, reason)
        key, now = wait_key(account, harness), self.clock()

        def decide(pipe):
            stored = pipe.get(key)
            if stored and int(stored) > now:
                return None, int(stored)
            until = now + WAIT_MS
            return (lambda pipe: pipe.set(key, until)), until

        return Admission(WAIT, account, self._transact(key, decide), reason)


def fleet_observations(environ: Mapping[str, str], harness: str = "claude") -> list[tuple[float, ProbeResult]]:
    """The fleet's newest observations as router cache entries; empty when the path is off or Redis is down."""
    if environ.get(FLAG) != "1":
        return []
    from scripts.storage.errors import StoreError
    from scripts.swarm.store import redis_client

    try:
        found = latest_all(redis_client(environ), harness)
    except StoreError:
        return []
    now = time.time()
    return [
        (observed.observed_ms / 1000, observed.probe(session_bands.fresh(observed.observed_ms / 1000, now)))
        for observed in found.values()
    ]

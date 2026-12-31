import os
from collections.abc import Callable, Collection, Mapping

from scripts import quota_state, session_bands
from scripts.account_names import CODEX_TOKEN_PREFIX, codex_token_env
from scripts.swarm import quota_handoff, seat_classes
from scripts.swarm.capacity import Account, offered, reserved_accounts
from scripts.swarm.store import MASTER
from scripts.swarm_v2.kubernetes.client import ApiRefused, PodApi
from scripts.swarm_v2.kubernetes.spec import KEY
from scripts.swarm_v2.quota import UNKNOWN, QuotaObservations

INDEX = "swarm-claude-accounts"
OPEN, CLOSED = "OPEN", "CLOSED"


class SecretKeys:
    def __init__(self, api: PodApi, harness: str = "claude") -> None:
        self.api, self.harness = api, harness
        self.index = {"claude": INDEX, "codex": "swarm-codex-accounts"}[harness]

    def __call__(self) -> frozenset[str]:
        try:
            secret = self.api.read("secrets", self.index)
        except (ApiRefused, ConnectionError, TimeoutError) as error:
            print(
                f"controller: Secret {self.index} is unreadable ({type(error).__name__}); no account is approved",
                flush=True,
            )
            return frozenset()
        data = (secret or {}).get("data") or {}
        if self.harness == "codex":
            return frozenset(
                account
                for key in data
                if key.startswith(CODEX_TOKEN_PREFIX)
                and KEY.fullmatch(account := key[len(CODEX_TOKEN_PREFIX) :].replace("_", "-"))
                and codex_token_env(account) == key
            )
        return frozenset(key for key in data if KEY.fullmatch(key))


def draining(week: float | None) -> bool:
    """In a swarm an account takes no new hive agent once its week is at or under ten percent left."""
    return quota_state.draining(week)


class AccountRoute:
    """An unobserved key keeps the launch cap; an observed key's quota band can only lower it."""

    def __init__(
        self,
        keys: Callable[[], Collection[str]],
        quota: QuotaObservations,
        held: Callable[[], Mapping[str, int]],
        harness: str,
    ) -> None:
        self.keys, self.quota, self.held, self.harness = keys, quota, held, harness

    def _row(
        self, quota: QuotaObservations, key: str, cap: int, sessions: int, now: float, limit: int | None
    ) -> Account:
        reading = quota.reading(key, self.harness)
        if reading.state == UNKNOWN:
            return Account(self.harness, key, OPEN, sessions, None, None, cap)
        drained = draining(reading.week_left)
        band = quota.cap(key, self.harness)
        banded = 0 if drained else band if limit is None else min(limit, band)
        latest = quota.latest(key, self.harness)
        return Account(
            self.harness,
            key,
            OPEN if banded else CLOSED,
            sessions,
            reading.five_left,
            reading.week_left,
            banded,
            session_bands.upcoming(latest.week_reset, now),
            five_resets_at=session_bands.upcoming(latest.five_reset, now),
        )

    def rows(self, cap: int, now: float) -> list[Account]:
        held, quota = self.held(), self.quota.listing()
        return [self._row(quota, key, cap, held.get(key, 0), now, cap) for key in sorted(self.keys())]

    def banded_rows(self, cap: int, now: float) -> list[Account]:
        """Each observed key at its quota band alone; an unobserved key falls back to ``cap``."""
        held, quota = self.held(), self.quota.listing()
        return [self._row(quota, key, cap, held.get(key, 0), now, None) for key in sorted(self.keys())]

    def seats(self, cap: int, predecessor: tuple[str, str] | None = None, lane: str = "") -> list[session_bands.Seat]:
        """Quota seats for ``lane``; every lane but the master sees the reserved master account closed. A lane whose
        class starts on a claude ai login gets no Claude one, because a pod carries only an account token."""
        if self.harness == "claude" and seat_classes.slotted(seat_classes.settings(None, lane).login):
            return []
        rows = self.rows(cap, self.quota.clock() / 1000)
        rows = rows if lane == MASTER else reserved_accounts(rows, dict(os.environ))
        if predecessor is not None:
            thresholds = quota_handoff.Thresholds.from_env(dict(os.environ))
            rows = [row for row in rows if not quota_handoff.exclusion(row, thresholds, predecessor)]
        return offered(rows)

    def choose(
        self, cap: int, planned: str | None = None, predecessor: tuple[str, str] | None = None, lane: str = ""
    ) -> str | None:
        """A planned account with a free slot is kept; a quota successor never lands on the account handing off or
        on one the handoff thresholds exclude, as the capacity plan for it was made."""
        seats = self.seats(cap, predecessor, lane)
        if any(seat.account == planned and seat.free for seat in seats):
            return planned
        seat = session_bands.pick(seats)
        return None if seat is None else seat.account


class HarnessRoutes:
    """One account route per harness: capacity rows from every harness, a launch account from its own harness."""

    def __init__(self, routes: Mapping[str, AccountRoute]) -> None:
        self.routes = routes

    def rows(self, cap: int, now: float) -> list[Account]:
        return [row for route in self.routes.values() for row in route.rows(cap, now)]

    def banded_rows(self, cap: int, now: float) -> list[Account]:
        return [row for route in self.routes.values() for row in route.banded_rows(cap, now)]

    def choose(
        self, cap: int, planned: str | None, predecessor: tuple[str, str] | None, harness: str, lane: str = ""
    ) -> str | None:
        route = self.routes.get(harness)
        return None if route is None else route.choose(cap, planned, predecessor, lane)


class FleetAccounts:
    """The deployed controller's quota capacity rows, read like ``capacity.accounts`` but from the approved keys, the
    fleet quota observations and the fleet reservations, never from local tokens or the local process table."""

    def __init__(self, route: AccountRoute | HarnessRoutes, cap: int) -> None:
        self.route, self.cap = route, cap

    def __call__(self, environ: Mapping[str, str], now: float, refresh: bool) -> list[Account]:
        """An observed account offers its quota band alone; the launch cap bounds only Kubernetes workers."""
        return reserved_accounts(self.route.banded_rows(self.cap, now), environ)

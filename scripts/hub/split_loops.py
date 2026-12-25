"""Brings split loops back to one hub: when a stall left the reactor leases on two hubs, the one with fewer gives its own
to the other, so it is free of loops again and answers the claims."""

import sys
from collections import Counter, defaultdict, deque
from collections.abc import Mapping
from dataclasses import dataclass

from scripts.events.bus import StateStore
from scripts.hub import lease

STEADY_MS = 30_000
AWAIT_MS = 30_000
AGAIN_MS = 60_000
SELDOM_MS = 600_000
CROWDED_MS = 60_000
TRIES = 3
WATCH_MS = {"hive-loss": 75_000}


@dataclass(frozen=True)
class Found:
    """The loops whose lease names this hub, the other hubs with a live lease, and the one this hub's loops belong to."""

    mine: frozenset[str] = frozenset()
    live: frozenset[str] = frozenset()
    home: str = ""


class SplitLoops:
    """What one hub knows about the leases of all loops. The settler looks at them, and each loop asks before its round
    whether its lease goes. A loop in WATCH_MS judges by what it saw over time and starts anew at each move, so it stays
    that long first and goes once in SELDOM_MS."""

    def __init__(
        self, store: StateStore, leases: Mapping[str, lease.Lease], holder: str, ttl_ms: int, clock: lease.Clock
    ) -> None:
        self._store, self._leases, self._holder, self._clock = store, leases, holder, clock
        self._half_life_ms = ttl_ms // 2
        self._seen = Found()
        self._since_ms = 0
        self._home = ""
        self._crowded_ms: int | None = None
        self._told = False
        self._stays_ms: dict[str, int] = {}
        self._awaited: dict[str, tuple[str, int]] = {}
        self._given: defaultdict[str, deque[int]] = defaultdict(lambda: deque(maxlen=TRIES))
        self._refused: Counter[str] = Counter()

    def look(self, own: frozenset[str], free: bool) -> None:
        """Read the other leases when this hub holds OWN, at most half of the loops, and say when a split stood long
        enough to end. FREE tells whether another hub is free of loops now."""
        if not own or 2 * len(own) > len(self._leases):
            self._seen, self._home = Found(), ""
            self._crowded_ms, self._told = None, False
            return
        found, now = self._read(0), self._clock()
        self._crowd(own, bool(found.live) and not free, now)
        if not found.home or found.home != self._seen.home or not self._steady(found.mine):
            self._seen, self._since_ms, self._home = found, now, ""
        elif not self._home and now - self._since_ms >= STEADY_MS:
            self._home = found.home
            mine = len(found.mine)
            rest = len(self._leases) - mine
            print(
                f"hub: the loops are split, {mine} at {self._holder} and {rest} at {found.home}",
                file=sys.stderr,
            )

    def took(self, name: str, handed: bool) -> None:
        """This hub took the lease NAME, HANDED over by the other hub or run out there."""
        stay = WATCH_MS.get(name, AGAIN_MS if handed else 0)
        if stay:
            self._stays_ms[name] = self._clock() + stay

    def due(self, name: str) -> bool:
        """Whether NAME may go now. It reads no clock and no store unless a split is ready to end."""
        if not self._home:
            return False
        now, times = self._clock(), self._given[name]
        if now < self._stays_ms.get(name, 0):
            return False
        if not times:
            return True
        seldom = name in WATCH_MS or self._refused[name] >= TRIES
        if now - times[-1] < (SELDOM_MS if seldom else AGAIN_MS):
            return False
        return len(times) < TRIES or now - times[0] >= SELDOM_MS

    def home(self, name: str) -> str:
        """The hub NAME goes to by a fresh read, or nothing. The caller holds the turn of that lease."""
        found = self._read(self._half_life_ms)
        return found.home if name in found.mine and found.home == self._home else ""

    def gave(self, name: str, home: str) -> None:
        now = self._clock()
        self._given[name].append(now)
        self._awaited[name] = (home, now)
        print(f"{name}: lease given by {self._holder} to {home}")

    def awaits(self, name: str) -> bool:
        """Whether NAME was given and the other hub, still there, may yet take it. A failing read never keeps the loop
        away longer than AWAIT_MS."""
        if name not in self._awaited:
            return False
        home, since = self._awaited[name]
        late = self._clock() - since >= AWAIT_MS
        if late:
            del self._awaited[name]
        found = self._read(0)
        if name in found.mine and found.home == home and not late:
            return True
        self._awaited.pop(name, None)
        self._refused[name] = self._refused[name] + 1 if name in found.mine else 0
        return False

    def _steady(self, mine: frozenset[str]) -> bool:
        """Before the split is ready any change starts the count anew; after it the loops this hub gave are gone."""
        return mine <= self._seen.mine if self._home else mine == self._seen.mine

    def _crowd(self, own: frozenset[str], crowded: bool, now: int) -> None:
        if not crowded:
            self._crowded_ms, self._told = None, False
        elif self._crowded_ms is None:
            self._crowded_ms = now
        elif not self._told and now - self._crowded_ms >= CROWDED_MS:
            self._told = True
            held = ", ".join(sorted(own))
            print(
                f"hub: no hub was free of loops for a minute, {self._holder} still holds {held}",
                file=sys.stderr,
            )

    def _read(self, life_ms: int) -> Found:
        """Every lease as the store has it. A home is one other hub that holds all the rest, each with more than LIFE_MS
        left, and more loops than this one, or as many and the lesser name."""
        names = list(self._leases)
        entries = self._store.get_many([self._leases[name].name for name in names])
        now = self._clock()
        states = {
            name: lease.LeaseState.decode(entry.value)
            for name, entry in zip(names, entries, strict=True)
            if entry is not None
        }
        mine = frozenset(name for name, state in states.items() if state.holder == self._holder)
        others = [state for name, state in states.items() if name not in mine]
        alive = [state.holder for state in others if state.expires_ms - now > life_ms]
        live = frozenset(alive)
        if not mine or len(states) < len(names) or len(alive) < len(others) or len(live) != 1:
            return Found(mine, live)
        (other,) = live
        smaller = (2 * len(mine), other) < (len(names), self._holder)
        return Found(mine, live, other if smaller else "")

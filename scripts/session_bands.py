from collections.abc import Iterable, Mapping

from scripts.routing.slots import API_UNBOUNDED, Slot

__all__ = [
    "FIVE_HOUR_BANDS",
    "FRESH_SECONDS",
    "HIVE_CEILING",
    "HIVE_CEILING_ENV",
    "OPEN",
    "WEEK_FLOOR",
    "Seat",
    "fresh",
    "hive_ceiling",
    "left",
    "pick",
    "upcoming",
    "week_cap",
    "worker_cap",
]

FRESH_SECONDS = 15 * 60
WEEK_FLOOR = 5.0
FIVE_HOUR_BANDS = ((60.0, 6), (40.0, 4), (10.0, 3), (5.0, 2))
OPEN = API_UNBOUNDED
HIVE_CEILING = 12
HIVE_CEILING_ENV = "AGENTIHOOKS_HIVE_SESSION_CEILING"


Seat = Slot


def left(used: float | None, resets_at: int | None, now: float) -> float | None:
    if resets_at is not None and resets_at <= now:
        return 100.0
    return None if used is None else max(0.0, 100.0 - used)


def fresh(observed_at: float | None, now: float) -> bool:
    return observed_at is not None and now - observed_at <= FRESH_SECONDS


def week_cap(week_left: float | None) -> int | None:
    """No per account session cap: OPEN while the week holds room, 0 under its floor, None without a reading."""
    if week_left is None:
        return None
    return 0 if week_left < WEEK_FLOOR else OPEN


def hive_ceiling(environ: Mapping[str, str]) -> int:
    try:
        return max(0, int(environ.get(HIVE_CEILING_ENV) or HIVE_CEILING))
    except ValueError:
        return HIVE_CEILING


def worker_cap(week_left: float | None, environ: Mapping[str, str]) -> int | None:
    """A worker session runs until its week is exhausted; only the host ceiling still bounds it. None without a
    week reading, 0 under the week floor, else the ceiling."""
    if week_left is None:
        return None
    if week_left < WEEK_FLOOR:
        return 0
    return hive_ceiling(environ)


def upcoming(resets_at: float | None, now: float) -> float | None:
    return resets_at if resets_at is not None and resets_at > now else None


def _order(seat: Seat) -> tuple:
    return (seat.sessions, seat.spend_before is None, seat.spend_before, seat.harness, seat.account)


def pick(seats: Iterable[Seat]) -> Seat | None:
    return min((seat for seat in seats if seat.free), key=_order, default=None)

from collections.abc import Iterable, Mapping, MutableMapping
from typing import cast

from scripts.routing.slots import API_UNBOUNDED, Slot

FRESH_SECONDS = 15 * 60
WEEK_FLOOR = 5.0
FIVE_HOUR_BANDS = ((60.0, 6), (40.0, 4), (10.0, 3), (5.0, 2))
OPEN = API_UNBOUNDED
HANDOFF_FIVE = FIVE_HOUR_BANDS[-1][0]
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


def cap(five_left: float | None, week_left: float | None) -> int | None:
    """An account takes sessions until its quota is exhausted: OPEN above the week floor and the five hour handoff
    floor, 0 under either, None without a week reading."""
    week = week_cap(week_left)
    if week is None or five_left is None:
        return week
    return 0 if five_left < HANDOFF_FIVE else week


def hive_ceiling(environ: Mapping[str, str]) -> int:
    try:
        return max(0, int(environ.get(HIVE_CEILING_ENV) or HIVE_CEILING))
    except ValueError:
        return HIVE_CEILING


def worker_cap(five_left: float | None, week_left: float | None, environ: Mapping[str, str]) -> int | None:
    """A worker session runs until its quota is exhausted; only the host ceiling still bounds it. None without a
    week reading, 0 once the week floor or the five hour handoff margin is crossed, else the ceiling."""
    if week_left is None:
        return None
    if week_left < WEEK_FLOOR:
        return 0
    if five_left is not None and five_left < HANDOFF_FIVE:
        return 0
    return hive_ceiling(environ)


def shared_cap(reported: int, environ: Mapping[str, str]) -> int:
    """The cap every hive shares for a Claude login account: the ceiling of the hub that answers, whatever ceiling the
    reporting hive runs with, and 0 once a hive reports the account spent."""
    return hive_ceiling(environ) if reported > 0 else 0


def ceiling_answer(environ: Mapping[str, str]) -> dict[str, int]:
    return {HIVE_CEILING_ENV: hive_ceiling(environ)}


def adopt_ceiling(environ: MutableMapping[str, str], answer: object) -> None:
    """Takes over the ceiling a hub answered a heartbeat with; an older hub answers none and changes nothing."""
    ceiling = cast(dict[str, object], answer).get(HIVE_CEILING_ENV) if isinstance(answer, dict) else None
    if type(ceiling) is int:
        environ[HIVE_CEILING_ENV] = str(ceiling)


def upcoming(resets_at: float | None, now: float) -> float | None:
    return resets_at if resets_at is not None and resets_at > now else None


def spend_by(five_left: float | None, resets_at: float | None) -> float | None:
    return resets_at if five_left is None or five_left > HANDOFF_FIVE else None


def _order(seat: Seat) -> tuple:
    return (seat.sessions, seat.spend_before is None, seat.spend_before, seat.harness, seat.account)


def pick(seats: Iterable[Seat]) -> Seat | None:
    return min((seat for seat in seats if seat.free), key=_order, default=None)

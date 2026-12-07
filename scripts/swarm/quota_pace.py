from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from math import floor
from typing import TYPE_CHECKING, Protocol

from scripts.routing.slots import API
from scripts.session_bands import WEEK_FLOOR

if TYPE_CHECKING:
    from scripts.swarm.capacity import Account


__all__ = ["estimate", "paced_cap"]


class Sample(Protocol):
    @property
    def observed_at(self) -> float: ...

    @property
    def week_left(self) -> float: ...

    @property
    def week_resets_at(self) -> int | None: ...

    @property
    def sessions(self) -> int: ...


def estimate(samples: Sequence[Sample]) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples, key=lambda sample: sample.observed_at)
    reset = ordered[-1].week_resets_at
    if reset is None:
        return None
    window = [sample for sample in ordered if sample.week_resets_at == reset and sample.observed_at < reset]
    if len(window) < 2 or window[-1].observed_at - window[0].observed_at < 7200:
        return None
    session_hours = 0.0
    for before, after in zip(window, window[1:], strict=False):
        elapsed = after.observed_at - before.observed_at
        if elapsed <= 0 or after.week_left > before.week_left:
            return None
        session_hours += before.sessions * elapsed / 3600
    consumed = window[0].week_left - window[-1].week_left
    return consumed / session_hours if consumed > 0 and session_hours > 0 else None


def paced_cap(account: Account, estimate: float | None, now: float) -> int | None:
    if (
        account.kind == API
        or account.cap is None
        or account.week_left is None
        or account.week_resets_at is None
        or estimate is None
        or estimate <= 0
    ):
        return account.cap
    hours = (account.week_resets_at - now) / 3600
    if hours <= 0:
        return account.cap
    return max(0, min(account.cap, floor((account.week_left - WEEK_FLOOR) / (hours * estimate))))

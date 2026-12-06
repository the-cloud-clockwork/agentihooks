from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from scripts.swarm.capacity import Account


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
    raise NotImplementedError


def paced_cap(account: Account, estimate: float | None, now: float) -> int | None:
    raise NotImplementedError

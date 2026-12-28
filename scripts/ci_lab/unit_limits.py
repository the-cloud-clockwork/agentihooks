"""How long a unit of each kind takes in the CI lab, and past which time one runs too long."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

__all__ = ["TAKES", "Takes", "oldest", "overdue"]


@dataclass(frozen=True)
class Takes:
    """The seconds the middle unit of a kind takes, and the seconds its slowest twentieth starts at."""

    middle: int
    slow: int

    @property
    def limit(self) -> int:
        """The seconds past which a unit of the kind runs too long."""
        return 2 * self.slow

    def labels(self, kind: str) -> dict[str, str]:
        return {"kind": kind, "middle": str(self.middle), "slow": str(self.slow), "limit": str(self.limit)}


TAKES: Mapping[str, Takes] = MappingProxyType(
    {"static": Takes(2, 135), "test": Takes(14, 156), "stats": Takes(51, 154), "mutant": Takes(169, 317)}
)


def overdue(kind: str, leased_ms: int, now_ms: int) -> bool:
    """Whether a unit leased then runs too long now; a lease whose start was never stored does not."""
    return bool(leased_ms) and now_ms - leased_ms > TAKES[kind].limit * 1000


def oldest(leased: Mapping[str, tuple[int, int]], now_ms: int) -> dict[str, float]:
    """The seconds the longest leased unit of each kind has run, from each job's slots and lease start; a lease whose
    start was never stored is left out."""
    ages: dict[str, float] = {}
    for job, (_, leased_ms) in leased.items():
        if leased_ms:
            kind = job.split(":")[1]
            ages[kind] = max(ages.get(kind, 0.0), (now_ms - leased_ms) / 1000)
    return ages

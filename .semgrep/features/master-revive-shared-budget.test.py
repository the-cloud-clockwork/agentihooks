from collections.abc import Callable
from typing import Any


def respawn_seat(slug: str, seat: str) -> list[str]:
    return [f"spawned {seat}"]


def revive(store: Any, slug: str, seat: str, now_ms: int, respawn: Callable[[], list[str]]) -> list[str]:
    return respawn()


def bad_unbudgeted(store: Any, slug: str, seat: str) -> list[str]:
    # ruleid: feature-master-revive-shared-budget
    return respawn_seat(slug, seat)


def good_budgeted(store: Any, slug: str, seat: str, now_ms: int) -> list[str]:
    # ok: feature-master-revive-shared-budget
    return revive(store, slug, seat, now_ms, lambda: respawn_seat(slug, seat))

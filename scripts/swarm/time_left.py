"""Each tick sends the ledger its live slots and CI median, so time left and its refresh age stay current."""

import sqlite3
from collections.abc import Callable
from typing import Any

from scripts.swarm import capacity, ci_speed, freeze, lab_capacity
from scripts.swarm.ledger_client import LedgerRefused, LedgerUnreachable

WATCHED_KEPT = 100
WATCHED_LENGTH = 2000


def slots(decision: dict) -> int | None:
    if not decision:
        return None
    lanes = decision["configured"]
    running = sum(decision["effective"][lane] - sum(decision["allocation"][lane].values()) for lane in lanes)
    return min(sum(lanes.values()), running + sum(decision["placeable"].values()))


def inputs_of(store: Any, slug: str, runtime: Any) -> dict[str, Any]:
    observed = getattr(runtime, "quota_capacity", None) is not None
    cached = ci_speed.get(store.redis, slug) or {}
    held = slots(capacity.read(store, slug)) if observed else None
    return {"slots": held, "ci_minutes": cached.get("minutes"), **lab(store, slug)}


def write(writer: Callable[..., object], slug: str, inputs: dict[str, Any]) -> None:
    """Send every one of ``inputs``: of the ones a time left write leaves out, the ledger keeps only the focus."""
    given = {"slots": None, "ci_minutes": None, **inputs}
    writer(slug, given.pop("slots"), given.pop("ci_minutes"), **given)


def focus(config: Any, doc: dict[str, Any]) -> dict[str, Any]:
    """The fix phase and the watched focus of the pass, both named when empty so the ledger clears a lifted one."""
    watched = [name[:WATCHED_LENGTH] for name in (doc.get(freeze.WATCHED) or [])[:WATCHED_KEPT]]
    return {"fix_phase": freeze.fix_phase(config), "watched": watched}


def lab(store: Any, slug: str) -> dict[str, Any]:
    """The swarm's lab block as the time left write carries it, nothing before the tick has read the lab."""
    block = lab_capacity.status(store, slug)
    return {"lab": block} if block else {}


def refresh(slug: str, store: Any, ledger: Any, runtime: Any, config: Any, doc: dict[str, Any]) -> list[str]:
    writer = getattr(ledger, "time_left", None)
    if writer is not None:
        inputs = inputs_of(store, slug, runtime)
        try:
            write(writer, slug, {**inputs, **focus(config, doc)})
        except sqlite3.DatabaseError as exc:
            raise LedgerRefused(f"time left write failed: {exc}") from exc
        except LedgerUnreachable as exc:
            return [f"skipped the time left write: {exc}"]
    return []

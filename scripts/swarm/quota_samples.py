"""Weekly quota samples per Claude and Codex subscription account, kept in a bounded Redis list per account that a
passed weekly reset clears; the quota pace sample tick step writes them and the pace budget reads them."""

import json
import time
from dataclasses import asdict, dataclass
from typing import Any

from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import PREFIX

BOUND = 288
API = "api"
DECISION = "quota-capacity"


@dataclass(frozen=True)
class Sample:
    """One reading of an account: when it was observed, its week left, its weekly reset and its live sessions."""

    observed_at: float
    week_left: float
    week_resets_at: int | None
    sessions: int


@dataclass(frozen=True)
class Change:
    """What one pass does to an account's list: clear it first, then append the reading when there is one."""

    clear: bool
    append: Sample | None


def now_s() -> float:
    """Return the wall clock in seconds."""
    return time.time()


def key(harness: str, name: str) -> str:
    """Return the Redis list key of the samples of account ``name`` of ``harness``."""
    return f"{ROOT}:quota-pace:{harness}:{name}"


def decision_key(slug: str) -> str:
    """Return the Redis key of the quota decision the swarm ``slug`` stored last, the rows the step samples."""
    return ":".join((PREFIX, slug, DECISION))


def subscription(row: dict[str, Any]) -> bool:
    """Return whether the stored decision row is a Claude or Codex subscription account, not an api one."""
    return row.get("kind") != API and bool(row.get("harness")) and bool(row.get("name"))


def sample(row: dict[str, Any]) -> Sample | None:
    """Return the sample of a stored decision row, or None when it holds no week reading."""
    if row.get("observed_at") is None or row.get("week_left") is None:
        return None
    reset = row.get("week_resets_at")
    return Sample(
        float(row["observed_at"]), float(row["week_left"]), None if reset is None else int(reset), int(row["sessions"])
    )


def encode(found: Sample) -> str:
    """Return the stored form of a sample."""
    return json.dumps(asdict(found), sort_keys=True)


def decode(raw: str) -> Sample:
    """Return the sample a stored entry holds."""
    return Sample(**json.loads(raw))


def change(stored: list[Sample], reading: Sample | None, now: float) -> Change:
    """Return the change one pass makes: clear the list once its weekly reset passed, append a reading newer than
    the newest stored one and still inside its own window."""
    newest = stored[-1] if stored else None
    clear = newest is not None and newest.week_resets_at is not None and newest.week_resets_at <= now
    if reading is None or (reading.week_resets_at is not None and reading.week_resets_at <= now):
        return Change(clear, None)
    if newest is not None and not clear and reading.observed_at <= newest.observed_at:
        return Change(clear, None)
    return Change(clear, reading)

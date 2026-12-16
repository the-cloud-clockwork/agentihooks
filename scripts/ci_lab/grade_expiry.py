"""The expiry of closed lab grades: a grade hash expires `CLOSED_S` after its grade closes or leaves the live set.

`Backfill` gives that expiry once to the grade hashes closed before it existed: the evidence head markers name the
closed runs, since the lab's Redis user may not scan, and `DONE` records that the backfill finished.
"""

import re
from collections.abc import Sequence
from typing import Any

from scripts.ci_lab.evidence import HEADS
from scripts.ci_lab.objects import Objects
from scripts.ci_lab.reconciliation import FRESH_MS
from scripts.ci_lab.store import PREFIX

__all__ = ["CLOSED_S", "DONE", "PER_PASS", "Backfill", "closed_runs", "expire"]

CLOSED_S = 2 * FRESH_MS // 1000
PER_PASS = 500
DONE = f"{PREFIX}grade-expiry:backfilled"
SUFFIXED = re.compile(r"(.+)-[0-9]+")


def closed_runs(objects: Objects) -> list[str]:
    """Return every run an evidence head marker, lab/heads/<head>/<run>, names, and for a run named <run>-<digits>
    also <run>, the grade a frame replacement superseded and dropped without recording evidence."""
    named = {path.rsplit("/", 1)[-1] for path in objects.keys(HEADS)}
    replaced = {match[1] for run in named if (match := SUFFIXED.fullmatch(run))}
    return sorted(named | replaced)


def expire(client: Any, keys: Sequence[str]) -> int:
    """Give each key that has no expiry the closed grade expiry and return how many took it, leaving a key that is
    gone or already expires as it is; the expiries are read in one pipeline and set in another."""
    pipe = client.pipeline(transaction=False)
    for key in keys:
        pipe.ttl(key)
    ttls = pipe.execute()
    pipe = client.pipeline(transaction=False)
    for key, ttl in zip(keys, ttls, strict=True):
        if ttl == -1:
            pipe.expire(key, CLOSED_S)
    return sum(pipe.execute())


class Backfill:
    """The scheduler's one time expiry of the closed grade hashes that have none, `PER_PASS` runs a pass."""

    def __init__(self, client: Any, objects: Objects, grades: str, live: str) -> None:
        self.client = client
        self.objects = objects
        self.grades = grades
        self.live = live
        self.left: list[str] | None = None

    def step(self) -> list[str]:
        """Expire the next batch of the runs the markers name that are not live, listing the markers on the first
        step unless `DONE` is recorded, record `DONE` once the list is spent, and name a batch that expired any."""
        if self.left is None:
            done = self.client.exists(DONE)
            self.left = [] if done else closed_runs(self.objects)
            if not (done or self.left):
                self.client.set(DONE, "1")
        if not self.left:
            return []
        batch = self.left[-PER_PASS:]
        del self.left[-PER_PASS:]
        live = self.client.smembers(self.live)
        given = expire(self.client, [self.grades + run for run in batch if run not in live])
        if not self.left:
            self.client.set(DONE, "1")
        return [f"expired {given} of {len(batch)} closed grades, {len(self.left)} left"] if given else []

"""The seconds the lab measured for each test itself, kept per repository, which cut the next head into test units.

The lab object store holds them as lab/times/<repository>/<save>.json, so a new scheduler goes on with them.
"""

import json
import time
from collections.abc import Mapping

from scripts.ci_lab.objects import ROOT, Objects
from scripts.ci_lab.pass_times import step
from scripts.dep_manifest import node

__all__ = ["MeasuredTimes"]

FACTOR = 2.0
SWING_S = 0.25
SAVES = 2


def _moved(kept: float, newest: float) -> bool:
    """Return whether the newest seconds of a test are far enough from the kept ones to cut its unit anew: a unit cut
    anew has another key and loses its cached verdict, so the small swings of every run may not reach the cut."""
    return abs(newest - kept) > SWING_S and max(kept, newest) > FACTOR * min(kept, newest)


class MeasuredTimes:
    """The kept seconds per test of each repository, read from the store once and saved when a grade completes. One
    process writes them; as long as a second one runs beside it in a rollout, the later save wins."""

    def __init__(self, objects: Objects) -> None:
        self.objects = objects
        self.kept: dict[str, dict[str, float]] = {}
        self.unsaved: set[str] = set()

    def of(self, slug: str) -> Mapping[str, float]:
        """Return the kept seconds of each test of a repository the lab ever measured."""
        if slug not in self.kept:
            saves = self.objects.keys(self._folder(slug))
            self.kept[slug] = json.loads(self.objects.read(saves[-1])) if saves else {}
        return self.kept[slug]

    def note(self, slug: str, measured: Mapping[str, float]) -> None:
        """Take the seconds a passed unit measured for each test that has none kept or whose kept ones it left."""
        known = self.of(slug)
        named = {node(test): seconds for test, seconds in measured.items()}
        moved = {test: s for test, s in named.items() if test not in known or _moved(known[test], s)}
        if moved:
            self.kept[slug].update(moved)
            self.unsaved.add(slug)

    @step("test times")
    def save(self, slug: str) -> None:
        """Store the repository's times when any moved since the last save. The save before it stays, since another
        process may be reading it."""
        if slug not in self.unsaved:
            return
        folder = self._folder(slug)
        self.objects.write_once(f"{folder}{time.time_ns():020d}.json", json.dumps(self.kept[slug]).encode())
        for path in self.objects.keys(folder)[:-SAVES]:
            self.objects.remove(path)
        self.unsaved.discard(slug)

    @staticmethod
    def _folder(slug: str) -> str:
        return f"{ROOT}times/{slug.replace('/', '--')}/"

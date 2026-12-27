"""The seconds the lab measured for each test itself, kept per repository, which cut the next head into test units.

The lab object store holds them as lab/times/<repository>/<save>.json, so a new scheduler goes on with them, and the
ones a grade was cut with as lab/cut-times/<repository>/<copy>.json.gz, so its audit can cut it again.
"""

import gzip
import json
import time
from collections.abc import Mapping
from itertools import pairwise
from pathlib import PurePosixPath
from typing import NamedTuple

from scripts.ci_lab.grade_expiry import CLOSED_S
from scripts.ci_lab.objects import ROOT, Objects
from scripts.ci_lab.pass_times import step
from scripts.dep_manifest import node

__all__ = ["CutTimes", "MeasuredTimes", "copied"]

FACTOR = 2.0
SWING_S = 0.25
SAVES = 2
COPY_KEPT_NS = CLOSED_S * 3 // 2 * 10**9


class CutTimes(NamedTuple):
    """The seconds per test a head is cut into units with and the path of their stored copy."""

    copy: str
    seconds: Mapping[str, float]


def copied(objects: Objects, path: str) -> CutTimes:
    """Return the times stored at the path a grade names."""
    return CutTimes(path, json.loads(gzip.decompress(objects.read(path))))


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
        self.copies: dict[str, str] = {}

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
            self.copies.pop(slug, None)

    def cut(self, slug: str) -> CutTimes:
        """Return the kept seconds with the path of their copy, stored first when they moved since the last one."""
        if slug not in self.copies:
            self.copies[slug] = self._copy(slug)
        return CutTimes(self.copies[slug], self.of(slug))

    @step("test times copy")
    def _copy(self, slug: str) -> str:
        """Store the repository's times as a copy and return its path. A copy goes `COPY_KEPT_NS` after the next one
        took its place, once no closed grade cut with it is kept."""
        folder, now = f"{ROOT}cut-times/{slug.replace('/', '--')}/", time.time_ns()
        path = f"{folder}{now:020d}.json.gz"
        self.objects.write_once(path, gzip.compress(json.dumps(self.of(slug)).encode(), 1))
        for old, newer in pairwise(self.objects.keys(folder)):
            if now - int(PurePosixPath(newer).name.split(".")[0]) > COPY_KEPT_NS:
                self.objects.remove(old)
        return path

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

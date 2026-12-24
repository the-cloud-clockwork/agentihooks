"""The unpacked dependency manifests the lab scheduler keeps between expansions, and the outside notes each one adds.

`Bases` keeps the last used revisions of each repository, so a manifest is parsed once however many heads expand on it.
A kept manifest is shared by every expansion and never written to: `noted` merges the notes of one read into a copy.
"""

import json
from collections.abc import Callable
from typing import Any

from scripts.ci_lab.expand_tests import UNLISTED
from scripts.ci_lab.objects import Objects

__all__ = ["REVISIONS", "Bases", "Manifest", "noted", "shared_values"]

REVISIONS = 2

Manifest = dict[str, Any]


class Bases:
    """The unpacked manifests of the `REVISIONS` last used commits of each repository, oldest use first."""

    def __init__(self) -> None:
        self.found: dict[str, dict[str, Manifest]] = {}

    def __call__(self, slug: str, commit: str, load: Callable[[], Manifest]) -> Manifest:
        """Return the kept manifest of a repository's commit, loading it when none is kept, after the oldest of a full
        repository is dropped, so a load never runs beside `REVISIONS` kept ones."""
        kept = self.found.setdefault(slug, {})
        if commit in kept:
            kept[commit] = kept.pop(commit)
            return kept[commit]
        while len(kept) >= REVISIONS:
            del kept[next(iter(kept))]
        kept[commit] = load()
        return kept[commit]


def shared_values(packed: Manifest) -> Manifest:
    """Return the packed manifest with every mention of a file path and of an escape reason sharing one object, since
    a manifest names each of them in many of its lists."""
    paths: dict[str, str] = {}
    reasons: dict[tuple[Any, ...], list[Any]] = {}
    for files in packed["files"]:
        files[:] = [paths.setdefault(path, path) for path in files]
    for found, _ in packed.get("reasons", ()):
        found[:] = [reasons.setdefault(tuple(reason), reason) for reason in found]
    return packed


def noted(objects: Objects, base: Manifest, folder: str) -> Manifest:
    """Return a copy of the manifest with the files of each note stored under the folder added to the outside list of
    every test record the note names, and of every test module the note names that no record holds to that module's
    list under `expand_tests.UNLISTED`, present only when a note names such a module."""
    records: dict[str, dict[str, Any]] = dict(base["tests"])
    unlisted: dict[str, list[str]] = {}
    for name in objects.keys(folder):
        note = json.loads(objects.read(name))
        for test in note["tests"]:
            if test in records:
                outside = sorted({*records[test].get("outside", ()), *note["outside"]})
                records[test] = {**records[test], "outside": outside}
            elif "::" not in test:
                unlisted[test] = sorted({*unlisted.get(test, ()), *note["outside"]})
    return {**base, "tests": records, **({UNLISTED: unlisted} if unlisted else {})}

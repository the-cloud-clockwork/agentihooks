"""The unpacked dependency manifests the lab scheduler keeps between expansions, and the outside notes each one adds.

`Bases` keeps the last used revisions of each repository, so a manifest is parsed once however many heads expand on it.
A kept manifest is shared by every expansion and never written to: `noted` merges the notes of one read into a copy.
"""

import json
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from scripts.ci_lab.expand_tests import UNLISTED
from scripts.ci_lab.manifests import FetchRefused, Packed
from scripts.ci_lab.objects import Objects, manifest_folder, unit_path
from scripts.ci_lab.units import Unit

__all__ = [
    "NOTES",
    "REVISIONS",
    "Bases",
    "Manifest",
    "Note",
    "keep_manifests",
    "merged",
    "noted",
    "notes",
    "packed",
    "shared_values",
]

NOTES = "outside/"
REVISIONS = 2

Manifest = dict[str, Any]
Note = dict[str, Any]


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


def notes(objects: Objects, folder: str) -> list[Note]:
    """Return every note stored under the folder."""
    return [json.loads(objects.read(name)) for name in objects.keys(folder)]


def merged(base: Manifest, found: Iterable[Note]) -> Manifest:
    """Return a copy of the manifest with the files of each note added to the outside list of every test record the
    note names, and of every test module the note names that no record holds to that module's list under
    `expand_tests.UNLISTED`, present only when a note names such a module."""
    records: dict[str, dict[str, Any]] = dict(base["tests"])
    unlisted: dict[str, list[str]] = {}
    for note in found:
        for test in note["tests"]:
            if test in records:
                outside = sorted({*records[test].get("outside", ()), *note["outside"]})
                records[test] = {**records[test], "outside": outside}
            elif "::" not in test:
                unlisted[test] = sorted({*unlisted.get(test, ()), *note["outside"]})
    return {**base, "tests": records, **({UNLISTED: unlisted} if unlisted else {})}


def noted(objects: Objects, base: Manifest, folder: str) -> Manifest:
    """Return a copy of the manifest with the notes stored under the folder merged into it."""
    return merged(base, notes(objects, folder))


def packed(
    objects: Objects,
    search: Callable[[str, Sequence[str]], tuple[str, bytes] | None],
    slug: str,
    commits: Sequence[str],
) -> tuple[bytes, list[Note]] | None:
    """Return the packed manifest file, not parsed, of the first commit that has one stored, with the notes of its
    commit, or of a nearer one the search finds, which is stored first; None when none has. A search that fails is
    raised only when no commit has one stored. The parse a search made is let go, since the caller reads the bytes in
    a process of its own."""
    folder = manifest_folder(slug)
    stored = next((index for index, commit in enumerate(commits) if objects.exists(f"{folder}{commit}.json")), None)
    try:
        found = None if stored == 0 else search(slug, commits[:stored])
    except FetchRefused:
        if stored is None:
            raise
        found = None
    if found is not None:
        commit, file = found
        objects.write_once(f"{folder}{commit}.json", file)
        if isinstance(file, Packed):
            file.parse = None
        return file, []
    if stored is None:
        return None
    return objects.read(f"{folder}{commits[stored]}.json"), notes(objects, f"{folder}{NOTES}{commits[stored]}/")


def keep_manifests(objects: Objects, units: Iterable[Unit]) -> int:
    """Store the batch manifest of each unit that carries one under its unit key in the object store, once, so its
    job's lease reads it there and no store record holds it; return how many this call wrote."""
    return sum(
        objects.write_once(unit_path(unit.kind, unit.key, "manifest"), unit.manifest.encode())
        for unit in units
        if unit.manifest
    )

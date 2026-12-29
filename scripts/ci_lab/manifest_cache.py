"""The unpacked dependency manifests the lab scheduler keeps between expansions, and the outside notes each one adds.

`Bases` keeps the last used revisions of each repository, so a manifest is parsed once however many heads expand on it.
A kept manifest is shared by every expansion and never written to: `merged` puts the notes of one read into a copy.
"""

import json
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from sys import intern
from threading import Lock
from typing import Any

from scripts.ci_lab import memory_trace
from scripts.ci_lab.expand_tests import UNLISTED
from scripts.ci_lab.manifests import FRESH_S, FetchPending, FetchRefused, Nearest, Packed
from scripts.ci_lab.objects import Objects, manifest_folder, unit_path
from scripts.ci_lab.pass_times import part, step
from scripts.ci_lab.units import Unit

__all__ = [
    "NOTES",
    "REVISIONS",
    "Bases",
    "Manifest",
    "Note",
    "Notes",
    "RecordPlaces",
    "keep_manifests",
    "located",
    "merged",
    "notes",
    "packed",
    "shared_values",
]

NOTES = "outside/"
REVISIONS = 2
FOLDERS = 4
STORERS = 6

Manifest = dict[str, Any]
Note = dict[str, Any]


class Bases:
    """The unpacked manifests of the `REVISIONS` last used commits of each repository, oldest use first. Threads may
    ask at once: one loads a commit, and the others that ask for it wait for that load and get its answer or error."""

    def __init__(self) -> None:
        self.found: dict[str, dict[str, Manifest]] = {}
        self.loading: dict[tuple[str, str], Future[Manifest]] = {}
        self.lock = Lock()

    def __call__(self, slug: str, commit: str, load: Callable[[], Manifest]) -> Manifest:
        """Return the kept manifest of a repository's commit, loading it when none is kept, after the oldest of a full
        repository is dropped, so a load never runs beside `REVISIONS` kept ones."""
        memory_trace.note(memory_trace.NoteStats(commit, 0, 0, 0, 0))
        key = (slug, commit)
        with self.lock:
            kept = self.found.setdefault(slug, {})
            if commit in kept:
                kept[commit] = kept.pop(commit)
                return kept[commit]
            loaded = Future[Manifest]()
            under_way = self.loading.setdefault(key, loaded)
            if under_way is loaded:
                self._make_room(slug)
        if under_way is not loaded:
            return under_way.result()
        try:
            manifest = load()
        except BaseException as error:
            with self.lock:
                del self.loading[key]
            loaded.set_exception(error)
            raise
        with self.lock:
            del self.loading[key]
            kept[commit] = manifest
        loaded.set_result(manifest)
        return manifest

    def _make_room(self, slug: str) -> None:
        """Drop the oldest manifests of a repository until those kept and those loading are at most `REVISIONS`."""
        kept = self.found[slug]
        loading = sum(each == slug for each, _ in self.loading)
        while kept and len(kept) + loading > REVISIONS:
            del kept[next(iter(kept))]


class RecordPlaces:
    """The commit whose stored manifest the last searches of each repository found, by the first commit they were asked
    for, each kept for `kept_s` seconds after it was found. The pass and the builds beside it share one."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, kept_s: float = FRESH_S) -> None:
        self.clock = clock
        self.kept_s = kept_s
        self.lock = Lock()
        self.found: dict[str, dict[str, tuple[float, str]]] = {}
        self.stored: dict[str, str] = {}

    def get(self, slug: str, commits: Sequence[str]) -> str | None:
        """Return the place kept for the first of the commits that has one, or None."""
        with self.lock:
            now = self.clock()
            kept = {base: each for base, each in self.found.get(slug, {}).items() if now - each[0] < self.kept_s}
            self.found[slug] = kept
            return next((kept[commit][1] for commit in commits if commit in kept), None)

    def keep(self, slug: str, base: str, commit: str, before: str | None) -> None:
        """Keep the commit as the place a search from the base found, unless another manifest than it was stored since
        the search began, when the last one stored was `before`."""
        with self.lock:
            if self.stored.get(slug) in (before, commit):
                self.found.setdefault(slug, {})[base] = (self.clock(), commit)

    def forget(self, slug: str, commit: str) -> None:
        """Drop every place of the repository, whose commit's nearer manifest is stored now."""
        with self.lock:
            self.stored[slug] = commit
            self.found.pop(slug, None)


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


def _fold(groups: dict[tuple[str, ...], set[str]], note: Note) -> None:
    outside = tuple(sorted({intern(path) for path in note["outside"]}))
    groups.setdefault(outside, set()).update(intern(test) for test in note["tests"])


def folded(found: Iterable[Note]) -> list[Note]:
    groups: dict[tuple[str, ...], set[str]] = {}
    for note in found:
        _fold(groups, note)
    return [{"tests": sorted(tests), "outside": list(outside)} for outside, tests in groups.items()]


def notes(objects: Objects, folder: str) -> list[Note]:
    return folded(json.loads(objects.read(name)) for name in objects.keys(folder))


class Notes:
    def __init__(self) -> None:
        self.read: dict[str, set[str]] = {}
        self.sizes: dict[str, dict[str, tuple[int, int, int]]] = {}
        self.groups: dict[str, dict[tuple[str, ...], set[str]]] = {}
        self.lock = Lock()

    def __call__(self, objects: Objects, base: Manifest, folder: str) -> Manifest:
        with self.lock:
            names = objects.keys(folder)
            held = self.read[folder] = self.read.pop(folder, set())
            sizes = self.sizes.setdefault(folder, {})
            groups = self.groups.setdefault(folder, {})
            if held.difference(names):
                held.clear()
                sizes.clear()
                groups.clear()
            while len(self.read) > FOLDERS:
                oldest = next(iter(self.read))
                del self.read[oldest]
                del self.sizes[oldest]
                del self.groups[oldest]
            for name in names:
                if name not in held:
                    raw = objects.read(name)
                    note: Note = json.loads(raw)
                    _fold(groups, note)
                    sizes[name] = (len(raw), len(note["outside"]), len(note["tests"]))
                    held.add(name)
                    del raw, note
            memory_trace.note(
                memory_trace.NoteStats(
                    base["commit"],
                    len(names),
                    sum(size[0] for size in sizes.values()),
                    max((size[1] for size in sizes.values()), default=0),
                    max((size[2] for size in sizes.values()), default=0),
                )
            )
            return merged(
                base, ({"tests": sorted(tests), "outside": list(outside)} for outside, tests in groups.items())
            )


def merged(base: Manifest, found: Iterable[Note]) -> Manifest:
    records: dict[str, dict[str, Any]] = dict(base["tests"])
    unlisted: dict[str, list[str]] = {}
    groups = folded(found)
    membership: dict[str, set[int]] = {}
    for index, note in enumerate(groups):
        for test in note["tests"]:
            if test in records or "::" not in test:
                membership.setdefault(test, set()).add(index)
    unions: dict[tuple[tuple[str, ...], tuple[int, ...]], list[str]] = {}
    for test, indices in membership.items():
        existing = tuple(sorted(set(records[test].get("outside", ())))) if test in records else ()
        key = (existing, tuple(sorted(indices)))
        if key not in unions:
            outside = set(existing)
            for index in indices:
                outside.update(groups[index]["outside"])
            unions[key] = sorted(outside)
        if test in records:
            records[test] = {**records[test], "outside": unions[key]}
        else:
            unlisted[test] = unions[key]
    return {**base, "tests": records, **({UNLISTED: unlisted} if unlisted else {})}


@step("keep_manifests")
def keep_manifests(objects: Objects, units: Iterable[Unit]) -> int:
    """Store the batch manifest of each unit that carries one under its unit key in the object store, once, so its
    job's lease reads it there and no store record holds it, `STORERS` at a time; return how many this call wrote once
    all are stored, or raise the error of the first that failed."""

    def keep(unit: Unit) -> bool:
        return objects.write_once(unit_path(unit.kind, unit.key, "manifest"), unit.manifest.encode())

    with ThreadPoolExecutor(STORERS) as pool:
        return sum(pool.map(keep, [unit for unit in units if unit.manifest]))


def located(
    objects: Objects, search: Nearest, slug: str, commits: Sequence[str], places: RecordPlaces, holds: bool = False
) -> tuple[str, bytes | None] | None:
    """Return the first commit that has a manifest stored, with None, or a nearer one the search finds, stored first,
    with its file, which drops the places kept for the repository; None when none has. A search answers an empty file
    once it let a stored one go. A search that fails is raised only when no commit has one stored, and one that still
    runs also when it holds the caller."""
    folder = manifest_folder(slug)
    stored = next((index for index, commit in enumerate(commits) if objects.exists(f"{folder}{commit}.json")), None)
    ahead = commits[:stored]
    try:
        found = search(slug, ahead) if ahead else None
    except FetchRefused as error:
        if stored is None or (holds and isinstance(error, FetchPending)):
            raise
        found = None
    if found is not None and found[1] and found[0] in ahead:
        objects.write_once(f"{folder}{found[0]}.json", found[1])
        places.forget(slug, found[0])
        return found
    return None if stored is None else (commits[stored], None)


def _placed(
    objects: Objects, search: Nearest, slug: str, commits: Sequence[str], places: RecordPlaces
) -> tuple[str, bytes | None] | None:
    """Return the place kept for the commits, with None, or what `located` finds, its commit kept as the place of the
    first of them unless the search failed."""
    place = places.get(slug, commits)
    if place is not None:
        return place, None
    failed: list[FetchRefused] = []

    def asked(repository: str, ahead: Sequence[str]) -> tuple[str, bytes] | None:
        try:
            return search(repository, ahead)
        except FetchRefused as error:
            failed.append(error)
            raise

    before = places.stored.get(slug)
    found = located(objects, asked, slug, commits, places)
    if found is not None and not failed:
        places.keep(slug, commits[0], found[0], before)
    return found


def packed(
    objects: Objects, search: Nearest, slug: str, commits: Sequence[str], places: RecordPlaces
) -> tuple[bytes, list[Note]] | None:
    """Return the packed manifest file of the commit kept in places or else found by `located`, not parsed, with the
    notes of a stored one. The parse a search made is let go, since the caller reads the bytes in a process of its
    own."""
    found = _placed(objects, search, slug, commits, places)
    if found is None:
        return None
    commit, file = found
    if file is None:
        folder = manifest_folder(slug)
        with part("manifest read"):
            return objects.read(f"{folder}{commit}.json"), notes(objects, f"{folder}{NOTES}{commit}/")
    if isinstance(file, Packed):
        file.parse = None
    return file, []

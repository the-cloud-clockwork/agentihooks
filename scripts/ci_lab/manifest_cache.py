"""The unpacked dependency manifests the lab scheduler keeps between expansions, and the outside notes each one adds.

`Bases` keeps the last used revisions of each repository, so a manifest is parsed once however many heads expand on it.
A kept manifest is shared by every expansion and never written to: `merged` puts the notes of one read into a copy.
`Storing` writes the batch manifests of a new grade's units beside the pass.
"""

import json
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from typing import Any

from scripts.ci_lab.expand_tests import UNLISTED
from scripts.ci_lab.manifests import FetchPending, FetchRefused, Nearest, Packed
from scripts.ci_lab.objects import Objects, manifest_folder, unit_path
from scripts.ci_lab.pass_times import step
from scripts.ci_lab.units import Unit

__all__ = [
    "NOTES",
    "REVISIONS",
    "Bases",
    "Manifest",
    "Note",
    "Notes",
    "Storing",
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
        key = (slug, commit)
        with self.lock:
            kept = self.found.setdefault(slug, {})
            if commit in kept:
                kept[commit] = kept.pop(commit)
                return kept[commit]
            under_way = self.loading.get(key)
            if under_way is None:
                loaded = self.loading[key] = Future[Manifest]()
                self._make_room(slug)
        if under_way is not None:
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


class Notes:
    """The notes read from the `FOLDERS` last used note folders. A note is named by its content and written once, so
    each call lists the folder and reads only the notes no call read before."""

    def __init__(self) -> None:
        self.read: dict[str, dict[str, Note]] = {}
        self.lock = Lock()

    def __call__(self, objects: Objects, folder: str) -> list[Note]:
        """Return every note stored under the folder."""
        with self.lock:
            held = self.read[folder] = self.read.pop(folder, {})
            while len(self.read) > FOLDERS:
                del self.read[next(iter(self.read))]
        names = objects.keys(folder)
        for name in names:
            if name not in held:
                held[name] = json.loads(objects.read(name))
        return [held[name] for name in names]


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


class Storing:
    """The manifests units carry, on their way under their unit keys into the object store, `STORERS` at a time beside
    the pass, so each job's lease reads its own there and no store record holds it."""

    def __init__(self, objects: Objects) -> None:
        self.objects = objects
        self.pool = ThreadPoolExecutor(STORERS)
        self.begun: dict[str, Future[bool]] = {}

    def begin(self, units: Iterable[Unit]) -> None:
        """Begin to store the manifest of each unit that carries one. A manifest stays as first written, so only units
        a new grade is about to hold may be named."""
        self.begun = {path: each for path, each in self.begun.items() if not each.done()}
        self._send(units)

    @step("keep_manifests")
    def keep(self, units: Iterable[Unit]) -> int:
        """Return once the manifest of each unit that carries one is stored, with how many of them this store wrote, or
        raise the error of the first that failed."""
        return sum([self.begun.pop(path).result() for path in self._send(units)])

    def _send(self, units: Iterable[Unit]) -> list[str]:
        """Hand the manifests not on their way to the threads and return the path of each manifest, named once."""
        manifests = {unit_path(unit.kind, unit.key, "manifest"): unit.manifest for unit in units if unit.manifest}
        for path, manifest in manifests.items():
            if path not in self.begun:
                self.begun[path] = self.pool.submit(self.objects.write_once, path, manifest.encode())
        return list(manifests)


def located(
    objects: Objects, search: Nearest, slug: str, commits: Sequence[str], holds: bool = False
) -> tuple[str, bytes | None] | None:
    """Return the first commit that has a manifest stored, with None, or a nearer one the search finds, stored first,
    with its file; None when none has. A search answers an empty file once it let a stored one go. A search that fails
    is raised only when no commit has one stored, and one that still runs also when it holds the caller."""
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
        return found
    return None if stored is None else (commits[stored], None)


def packed(objects: Objects, search: Nearest, slug: str, commits: Sequence[str]) -> tuple[bytes, list[Note]] | None:
    """Return the packed manifest file of the commit `located` finds, not parsed, with the notes of a stored one. The
    parse a search made is let go, since the caller reads the bytes in a process of its own."""
    found = located(objects, search, slug, commits)
    if found is None:
        return None
    commit, file = found
    if file is None:
        folder = manifest_folder(slug)
        return objects.read(f"{folder}{commit}.json"), notes(objects, f"{folder}{NOTES}{commit}/")
    if isinstance(file, Packed):
        file.parse = None
    return file, []

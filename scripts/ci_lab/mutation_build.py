"""The mutation units of a hotfix or pull request head, prepared beside the lab scheduler's pass.

One agent branch's units took about 70 seconds on the only pass thread, and release gates waited behind them.
`Builds` prepares them on a thread of its own, one head at a time, while the pass holds the head. The work itself runs in
child processes, one after the other: `python -m scripts.ci_lab.mutation_build changed ROOT SINCE HEAD` tells whether
there is anything to mutate, before any manifest is searched, `... mutants ROOT` parses the packed dependency manifest
and names the mutant units, and `... stats ROOT WALKS` computes the stats keys, the last two asked in JSON on standard
input. So the pass keeps the interpreter to itself and each child's memory is given back when it ends.
"""

import io
import itertools
import json
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from threading import Lock
from typing import Any, BinaryIO

from scripts import dep_manifest
from scripts.ci_lab import expand_tests, pass_times, sources
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.manifest_cache import Note, merged, shared_values
from scripts.ci_lab.manifests import FetchPending, load
from scripts.ci_lab.units import Unit
from scripts.ci_test_helpers import is_test_file

__all__ = [
    "KEPT_S",
    "Builds",
    "Gates",
    "Preparing",
    "Stats",
    "apart",
    "contents",
    "in_place",
    "kept",
    "may_mutate",
    "mutants",
    "mutates_apart",
    "placeless",
    "spent",
    "units",
    "units_apart",
]

KEPT_S = 300.0
STATS, MUTANTS, CHANGED = "stats", "mutants", "changed"

Gates = dict[str, list[Unit]]
Stats = Callable[[Path, Sequence[str], Sequence[str]], tuple[Unit, ...]]


class Preparing(FetchPending):
    """The mutation units of a head are still prepared beside the pass, so a later pass reads them. `begun` tells the
    call that asked for them first from the ones that found them under way."""

    def __init__(self, head: str, begun: bool) -> None:
        super().__init__(f"the mutation units of {head} are still prepared")
        self.begun = begun


def kept(error: Exception, held: Mapping[str, Any], raw: str) -> str:
    """Return the waiting entry a held head goes back with: as it was, or with one more unfinished start when this
    start began its build, so a build that kills the process still counts toward the head's refusal."""
    if isinstance(error, Preparing) and error.begun:
        return json.dumps({**held, "starts": held.get("starts", 0) + 1})
    return raw


def placeless(error: Exception) -> bool:
    """Whether a held head takes no place among those a pass looks at: its build was already under way."""
    return isinstance(error, Preparing) and not error.begun


def spent(error: Exception, began: float) -> str:
    """Return what the pass spent on a head held for its mutation units since began, a monotonic time, for its log
    line; nothing for a head held for another reason."""
    return f", {time.monotonic() - began:.1f} s of this pass" if isinstance(error, Preparing) else ""


def in_place(root: Path, files: Sequence[str], options: Sequence[str], walks: Path | None = None) -> tuple[Unit, ...]:
    """Return the stats units of the test files, computed in this process, with the walk over every module kept in
    walks when it names a folder, made when it is missing."""
    from scripts.ci_lab import expand_mutation

    if walks is not None:
        walks.mkdir(parents=True, exist_ok=True)
    return expand_mutation.stats_units(root, files, options, walks)


def _child(argv: Sequence[str], given: bytes) -> Any:
    """Return what this module finds for argv in a child process given those bytes on standard input, and count the
    child and the steps it counted in the preparation of this thread."""
    with pass_times.part(f"{argv[0]} child"):
        done = subprocess.run(
            [sys.executable, "-m", "scripts.ci_lab.mutation_build", *argv],
            input=given,
            stdout=subprocess.PIPE,
            check=True,
        )
        answer, steps = json.loads(done.stdout)
    pass_times.add(steps)
    return answer


def apart(root: Path, files: Sequence[str], options: Sequence[str], walks: Path | None = None) -> tuple[Unit, ...]:
    """Return the same stats units, computed in a child process; a child that fails raises CalledProcessError."""
    folder = [] if walks is None else [str(walks)]
    rows = _child([STATS, str(root), *folder], json.dumps({"files": list(files), "options": list(options)}).encode())
    return tuple(Unit(kind, key, tuple(members)) for kind, key, members in rows)


def may_mutate(store: Path, since: str, reading: str) -> bool:
    """Whether the commit reading changes a Python file the mutation may read against since, its ancestor, told from
    the file names alone: any but a test module or conftest under tests. A change git cannot list counts as one."""
    argv = ["git", "-C", str(store), "diff", "--name-only", "--no-renames", "-z", since, reading]
    done = subprocess.run(argv, capture_output=True, text=True)
    names = done.stdout.split("\0")
    return done.returncode != 0 or any(
        name.endswith(".py") and not (name.startswith("tests/") and is_test_file(name)) for name in names
    )


def mutates_apart(root: Path, since: str, reading: str) -> bool:
    """Whether the commit checked out at root changes a function mutants come from against since, asked of a child
    process. A question the child cannot answer counts as one."""
    try:
        return _child([CHANGED, str(root), since, reading], b"")
    except subprocess.CalledProcessError:
        return True


def contents(store: Path, files: Mapping[str, str]) -> dict[str, bytes]:
    """Return each file's bytes by path, read in one git cat-file batch keyed by the object ids it prints."""
    blobs = list(dict.fromkeys(files.values()))
    listing = "".join(f"{blob}\n" for blob in blobs).encode()
    stream = io.BytesIO(subprocess.check_output(["git", "-C", str(store), "cat-file", "--batch"], input=listing))
    found: dict[str, bytes] = {}
    for _ in blobs:
        name, _kind, size = stream.readline().split()
        found[name.decode()] = stream.read(int(size))
        stream.read(1)
    return {path: found[blob] for path, blob in files.items()}


def _running(manifest: Mapping[str, Any], paths: Iterable[str], files: Iterable[str] = ()) -> dict[str, Any]:
    prefixes = tuple(f"{path}::" for path in paths)
    units = {index for index, name in enumerate(manifest["units"]) if name.startswith(prefixes)}
    selected = frozenset(files)
    tests = {
        test: record
        for test, record in manifest["tests"].items()
        if test.partition("::")[0] in selected or not units.isdisjoint(record["units"])
    }
    return {**manifest, "tests": tests}


def mutants(
    root: Path, manifest: dict[str, Any], contents: Mapping[str, bytes], since: str, reading: str
) -> tuple[list[str], list[Unit]]:
    """Return the test files the mutant units of the commit checked out at root trace and those units, one per
    function it changes against since; neither when it changes no function of a measured Python file."""
    from scripts.ci_lab import executors, expand_mutation
    from scripts.ci_mutation import scope

    changes = scope.changes_since(root, since, reading)
    if not changes:
        return [], []
    unmeasured = {
        test
        for path in changes
        if path.startswith("tests/") and not any(unit.startswith(f"{path}::") for unit in manifest["units"])
        for test in scope.select_tests(root, Path(path))
    }
    with pass_times.part("fingerprints"):
        ran = _running(manifest, changes, unmeasured)
        keys = expand_tests.fingerprints(ran, contents)
    with pass_times.part("covering"):
        covering = expand_mutation.covering(root, ran, keys, changes)
    changed = expand_mutation.changed_tests(root, since, reading)
    with pass_times.part("unlisted tests"):
        keyed = expand_tests.unlisted_test_hashes(manifest, contents)
    keyed.update({path: expand_mutation.file_digest(root / path) for path in changed})
    keyed.update({test: key for test, key in keys.items() if test.partition("::")[0] in unmeasured})
    with pass_times.part("mutant units"):
        named = expand_mutation.mutant_units(root, changes, covering, keyed, timeout=executors.UNIT_TIMEOUT_S)
    if not named:
        return [], []
    owners = {executors.function_of(unit.members[0]) for unit in named}
    tests = {test.partition("::")[0] for name in owners for test in covering.get(name, {})}
    tests.update(expand_tests.unlisted_modules(manifest, contents))
    tests.update(changed)
    tests.update(unmeasured)
    return sorted(path for path in tests if (root / path).is_file()), list(named)


def _both(root: Path, files: list[str], named: list[Unit], stats: Stats) -> tuple[Sequence[Unit], Sequence[Unit]]:
    """Return the stats units of the traced files and the mutant units naming those files; neither without a mutant."""
    from scripts.ci_lab import executors

    if not named:
        return (), ()
    traced = json.dumps(files)
    return stats(root, files, executors.OPTIONS), [replace(unit, manifest=traced) for unit in named]


def units(
    root: Path, manifest: dict[str, Any], contents: Mapping[str, bytes], since: str, reading: str, stats: Stats
) -> tuple[Sequence[Unit], Sequence[Unit]]:
    """Return the stats and the mutant units of the commit checked out at root against since: one mutant unit per
    function it changes and one stats unit, from stats, per test file those trace; neither when it changes no function
    of a measured Python file."""
    return _both(root, *mutants(root, manifest, contents, since, reading), stats)


def units_apart(
    root: Path,
    store: Path,
    files: Mapping[str, str],
    held: tuple[bytes, list[Note]],
    since: str,
    reading: str,
    stats: Stats,
) -> tuple[Sequence[Unit], Sequence[Unit]]:
    """Return the same units from the packed manifest file and its notes, which a child process parses, with the file
    contents it reads from the store by blob id, so this process neither parses the manifest nor holds it. That child
    ended before the stats are asked for, so the memory of the two never adds up."""
    packed, notes = held
    head = {
        "store": str(store),
        "files": dict(files),
        "notes": notes,
        "since": since,
        "reading": reading,
        "walks": str(sources.folder() or ""),
    }
    with tempfile.NamedTemporaryFile("w", dir=root.parent) as asked:
        json.dump(head, asked)
        asked.flush()
        traced, rows = _child([MUTANTS, str(root), asked.name], packed)
    return _both(root, traced, [Unit(kind, key, tuple(members)) for kind, key, members in rows], stats)


@dataclass
class _Build:
    request: GradeRequest
    build: Callable[[Stats], Gates]
    order: int
    asked: float
    begun: bool = False
    future: Future[Gates] = field(default_factory=Future[Gates])


def _key(request: GradeRequest) -> GradeRequest:
    """Return what names a head's build: its request without the merge it resolved, which moves while dev does, and
    without the time it was asked."""
    return replace(request, graded_commit="", asked_ms=0)


class Builds:
    """The mutation units of the heads being started: prepared in place while the caller waits, with nothing kept, or,
    with `beside`, one head at a time on one thread, the most urgent class first and the first asked first within a
    class. A head's build is then begun once, with the merge its request named, and its units answer every call until
    the head drops them. The builds keep their walks over every module in `walks` when it names a folder, so the next
    build parses only the files that changed. A build no pass asked for in `kept_s`, as after a newer head took the
    lane, is forgotten: one not begun never runs."""

    def __init__(
        self,
        beside: bool = False,
        clock: Callable[[], float] = time.monotonic,
        kept_s: float = KEPT_S,
        walks: Path | None = None,
    ) -> None:
        self.beside = beside
        self.walks = walks
        self.in_place: Stats = partial(in_place, walks=walks)
        self.apart: Stats = partial(apart, walks=walks)
        self.clock = clock
        self.kept_s = kept_s
        self.pool = ThreadPoolExecutor(1)
        self.lock = Lock()
        self.order = itertools.count()
        self.builds: dict[GradeRequest, _Build] = {}

    def wait(self, request: GradeRequest) -> tuple[GradeRequest, bool] | None:
        """Return the request on the merge the head's finished build read and whether that build began on the bare head
        of a pull request, the lab having given up on its merge; None when the head has no build. Raise Preparing
        while the build waits or runs."""
        with self.lock:
            now = self.clock()
            held = self.builds.get(_key(request))
            if held is not None:
                held.asked = now
            self.builds = {key: each for key, each in self.builds.items() if now - each.asked < self.kept_s}
        if held is None:
            return None
        if not held.future.done():
            raise Preparing(request.head, begun=False)
        merge = held.request.graded_commit
        return replace(request, graded_commit=merge), bool(request.pull_number and not request.plant and not merge)

    def found(self, request: GradeRequest) -> Gates | None:
        """Return the units of the head's finished build, raising the error it ended with, or None without one."""
        with self.lock:
            held = self.builds.get(_key(request))
        return held.future.result() if held is not None and held.future.done() else None

    def prepare(self, request: GradeRequest, build: Callable[[Stats], Gates]) -> Gates:
        """Return the units build makes in place with the stats source it is given, or queue it and raise Preparing."""
        if not self.beside:
            return build(self.in_place)
        with self.lock:
            self.builds[_key(request)] = _Build(request, build, next(self.order), self.clock())
        self.pool.submit(self._next)
        raise Preparing(request.head, begun=True)

    def drop(self, request: GradeRequest) -> None:
        """Forget the head's build, so a later start of the head reads its merge and manifest anew."""
        with self.lock:
            self.builds.pop(_key(request), None)

    def _next(self) -> None:
        """Run the most urgent build not begun yet, if any is left, keep its units or its error and print the seconds of
        its parts when it was slow."""
        with self.lock:
            waiting = [each for each in self.builds.values() if not each.begun]
            if not waiting:
                return
            chosen = min(waiting, key=lambda each: (each.request.tier, each.order))
            chosen.begun = True
        try:
            with pass_times.reported(f"preparation of {chosen.request.head}", memory=True):
                gates = chosen.build(self.apart)
            chosen.future.set_result(gates)
        except Exception as error:
            chosen.future.set_exception(error)


def _rows(found: Sequence[Unit]) -> list[Any]:
    return [[unit.kind, unit.key, unit.members] for unit in found]


def _answer(argv: Sequence[str], given: BinaryIO) -> Any:
    """Return what the work argv names finds under the root it names: the stats units of the test files given
    as JSON, as rows of kind, key and members, whether the second of the two commits argv names changes a function
    mutants come from against the first, or, for the packed manifest given and the question in the file argv names, the
    traced test files and the rows of the mutant units."""
    work, root = argv[0], Path(argv[1])
    if work == CHANGED:
        from scripts.ci_lab import expand_mutation

        return expand_mutation.mutates(root, argv[2], argv[3])
    if work == STATS:
        listed = json.load(given)
        walks = Path(argv[2]) if len(argv) > 2 else None
        return _rows(in_place(root, listed["files"], listed["options"], walks))
    wanted = json.loads(Path(argv[2]).read_text())
    with pass_times.part("manifest parse"):
        manifest = merged(dep_manifest.unpack(shared_values(load(given.read()))), wanted["notes"])
    with pass_times.part("file contents"):
        found = contents(Path(wanted["store"]), wanted["files"])
    with sources.kept_in(Path(wanted["walks"]) if wanted["walks"] else None):
        files, named = mutants(root, manifest, found, wanted["since"], wanted["reading"])
    return [files, _rows(named)]


def main(argv: Sequence[str], given: BinaryIO) -> int:
    """Print as JSON what `_answer` finds and the seconds of each step it took."""
    with pass_times.counted() as steps:
        answer = _answer(argv, given)
    print(json.dumps([answer, steps]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], sys.stdin.buffer))

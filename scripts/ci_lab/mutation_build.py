"""The mutation units of a hotfix or pull request head, prepared beside the lab scheduler's pass.

One agent branch's units took about 70 seconds on the only pass thread, and release gates waited behind them.
`Builds` prepares them on a thread of its own, one head at a time, while the pass holds the head. The stats keys,
most of that time, come from a child process: `python -m scripts.ci_lab.mutation_build ROOT`, which reads the test files
and options as JSON on standard input and prints the units as JSON, so the pass keeps the interpreter to itself and the
memory of the walk is given back when the child ends.
"""

import itertools
import json
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Lock
from typing import Any

from scripts.ci_lab import expand_tests
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.manifests import FetchPending
from scripts.ci_lab.units import Unit

__all__ = [
    "KEPT_S",
    "Builds",
    "Gates",
    "Preparing",
    "Stats",
    "apart",
    "in_place",
    "kept",
    "placeless",
    "units",
]

KEPT_S = 300.0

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


def in_place(root: Path, files: Sequence[str], options: Sequence[str]) -> tuple[Unit, ...]:
    """Return the stats units of the test files, computed in this process."""
    from scripts.ci_lab import expand_mutation

    return expand_mutation.stats_units(root, files, options)


def apart(root: Path, files: Sequence[str], options: Sequence[str]) -> tuple[Unit, ...]:
    """Return the same stats units, computed in a child process; a child that fails raises CalledProcessError."""
    done = subprocess.run(
        [sys.executable, "-m", "scripts.ci_lab.mutation_build", str(root)],
        input=json.dumps({"files": list(files), "options": list(options)}),
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    return tuple(Unit(kind, key, tuple(members)) for kind, key, members in json.loads(done.stdout))


def units(
    root: Path, manifest: dict[str, Any], contents: Mapping[str, bytes], since: str, reading: str, stats: Stats
) -> tuple[Sequence[Unit], Sequence[Unit]]:
    """Return the stats and the mutant units of the commit checked out at root against since: one mutant unit per
    function it changes and one stats unit, from stats, per test file those trace; neither when it changes no function
    of a measured Python file."""
    from scripts.ci_lab import executors, expand_mutation
    from scripts.ci_mutation import scope

    changes = scope.changes_since(root, since, reading)
    if not changes:
        return (), ()
    covering = expand_mutation.covering(root, manifest, expand_tests.fingerprints(manifest, contents), changes)
    changed = expand_mutation.changed_tests(root, since, reading)
    keyed = expand_tests.unlisted_test_hashes(manifest, contents)
    keyed.update({path: expand_mutation.file_digest(root / path) for path in changed})
    mutants = expand_mutation.mutant_units(root, changes, covering, keyed, timeout=executors.UNIT_TIMEOUT_S)
    if not mutants:
        return (), ()
    owners = {executors.function_of(unit.members[0]) for unit in mutants}
    tests = {test.partition("::")[0] for name in owners for test in covering.get(name, {})}
    tests.update(expand_tests.unlisted_modules(manifest, contents))
    tests.update(changed)
    files = sorted(path for path in tests if (root / path).is_file())
    traced = json.dumps(files)
    return stats(root, files, executors.OPTIONS), [replace(unit, manifest=traced) for unit in mutants]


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
    the head drops them. A build no pass asked for in `kept_s`, as after a newer head took the lane, is forgotten: one
    not begun never runs."""

    def __init__(
        self, beside: bool = False, clock: Callable[[], float] = time.monotonic, kept_s: float = KEPT_S
    ) -> None:
        self.beside = beside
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
            return build(in_place)
        with self.lock:
            self.builds[_key(request)] = _Build(request, build, next(self.order), self.clock())
        self.pool.submit(self._next)
        raise Preparing(request.head, begun=True)

    def drop(self, request: GradeRequest) -> None:
        """Forget the head's build, so a later start of the head reads its merge and manifest anew."""
        with self.lock:
            self.builds.pop(_key(request), None)

    def _next(self) -> None:
        """Run the most urgent build not begun yet, if any is left, and keep its units or its error."""
        with self.lock:
            waiting = [each for each in self.builds.values() if not each.begun]
            if not waiting:
                return
            chosen = min(waiting, key=lambda each: (each.request.tier, each.order))
            chosen.begun = True
        try:
            chosen.future.set_result(chosen.build(apart))
        except Exception as error:
            chosen.future.set_exception(error)


def main(argv: Sequence[str], asked: str) -> int:
    """Print the stats units of the asked test files under the root argv names, as JSON rows of kind, key and members."""
    wanted = json.loads(asked)
    found = in_place(Path(argv[0]), wanted["files"], wanted["options"])
    print(json.dumps([[unit.kind, unit.key, unit.members] for unit in found]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], sys.stdin.read()))

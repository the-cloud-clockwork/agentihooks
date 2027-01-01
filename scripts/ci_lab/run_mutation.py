"""Lab mutation runner: content keyed stats per test file batch and warm forked mutants per function unit.

A stats unit returns, through the stats cache, which collected tests reach each trampolined function. A mutant unit
collects its covering tests once in this process, then forks one child per mutant that selects it through mutmut's
trampolines with MUTANT_UNDER_TEST, runs the remembered killer first and stops at the first failing test. Each row
carries the mutant's wall seconds, and a function's mutants run side by side only when in turn they would overrun
the unit budget. Run it as `python -m scripts.ci_lab.run_mutation REQUEST OUTPUT` from the tree whose copy of it
grades: each pytest session runs in the tree the request names, the one that holds the trampolined sources, or in
the working directory when it names none, and imports that tree's scripts package, so a copy started from the
grader tree grades the head while its own code stays the grader's.
"""

import json
import math
import sys
from collections.abc import Callable, Iterator, Mapping, MutableMapping, Sequence, Set
from ctypes import CDLL, get_errno
from dataclasses import asdict, dataclass
from functools import partial
from gc import freeze
from os import (
    _exit,
    chdir,
    close,
    environ,
    fork,
    getcwd,
    getpid,
    getppid,
    pipe,
    setsid,
    wait,
    waitpid,
    waitstatus_to_exitcode,
)
from pathlib import Path
from signal import SIGKILL
from tempfile import TemporaryDirectory
from time import monotonic, process_time
from traceback import print_exc
from types import ModuleType, SimpleNamespace
from typing import IO, Any, NoReturn

import pytest
from mutmut.utils.format_utils import get_mutant_name

from scripts.ci_lab.module_walk import KeptInputs
from scripts.ci_lab.units import Unit
from scripts.ci_mutation.killers import KillMemory
from scripts.ci_mutation.selection import LIGHT_BOOTSTRAP, LIGHT_MAIN, bootstrapped, plain_copies
from scripts.ci_mutation.stats_cache import (
    Batches,
    collect_cached_stats,  # pyright: ignore[reportUnknownVariableType]
    failed,
)
from scripts.ci_mutation.stats_dependencies import digest  # pyright: ignore[reportUnknownVariableType]

__all__ = ["Recorder", "Row", "WarmLoop", "install", "main", "mutants", "run", "stats", "trampoline"]

SWITCH = "MUTANT_UNDER_TEST"
STATS = "stats"
CLEAN = ""
MAIN = "mutmut.__main__"
TRAMPOLINE = "mutmut.mutation.trampoline"
HIT = "record_trampoline_hit"
NO_TESTS = "no tests"
SUSPICIOUS = "suspicious"
STATUSES = {0: "survived", 1: "killed"}
CRASHED = 3
PR_SET_PDEATHSIG = 1
NOTHING_COLLECTED = int(pytest.ExitCode.NO_TESTS_COLLECTED)
HITS: set[str] = set()
PACKAGE = "scripts"
BATCH = 8
LANES = 4
Trace = Callable[[list[str]], list[dict[str, Any]]]


@dataclass(frozen=True)
class Row:
    """One graded mutant: its mutmut name, its status and the wall seconds its child took."""

    name: str
    status: str
    seconds: float


def install(modules: MutableMapping[str, ModuleType]) -> ModuleType:
    """Serve the trampolines a light mutmut main whose stats hits land in HITS, also where they were bound before."""
    light = ModuleType(MAIN)
    exec(LIGHT_MAIN, vars(light))
    vars(light)[HIT] = HITS.add
    modules[MAIN] = light
    if TRAMPOLINE in modules:
        vars(modules[TRAMPOLINE])[HIT] = HITS.add
    return light


def trampoline(tree: Path, path: str, changed: Set[int]) -> list[str]:
    """Rewrite path under tree with every mutant of each function whose lines meet changed behind trampolines, leave
    its other functions as they stand and return the full names of the mutants written, applying no ignore pattern
    and reading no mutmut config. The file carries the bootstrap the GitHub gate writes, so a program a test starts
    loads it without that config too."""
    from mutmut.mutation.file_mutation import combine_mutations_to_source

    from scripts.ci_lab.expand_mutation import changed_functions

    target = tree / path
    wrapper, functions = changed_functions(path, target.read_text(), changed)
    if not functions:
        return []
    selected = [mutation for mutations in functions.values() for mutation in mutations]
    code, names = combine_mutations_to_source(wrapper.module, selected)
    if any(function.decorators for function in functions):
        code = plain_copies(code)
    target.write_text(bootstrapped(code, LIGHT_BOOTSTRAP))
    return [get_mutant_name(Path(path), name) for name in names]


def status_of(code: int) -> str:
    """Name the mutmut status of a child's exit code; anything but a pass or a kill is suspicious."""
    return STATUSES.get(code, SUSPICIOUS)


def lanes(count: int, seconds: float, budget: float, cap: int) -> int:
    """Return how many children grade count mutants of seconds each: one unless in turn they overrun budget."""
    return max(1, min(cap, math.ceil(count * seconds / budget)))


def run_items(session: pytest.Session, items: Sequence[pytest.Item]) -> int:
    """Run items in order through pytest's protocol, stop at the first failure and return 1 for a kill, else 0."""
    for index, item in enumerate(items):
        following = items[index + 1] if index + 1 < len(items) else None
        item.config.hook.pytest_runtest_protocol(item=item, nextitem=following)
        if session.testsfailed:
            return 1
    return 0


class Recorder:
    """Credits each trampolined function a test reaches to that test and sums the test's seconds."""

    def __init__(self) -> None:
        self.tests: dict[str, set[str]] = {}
        self.durations: dict[str, float] = {}

    def plugin(self) -> ModuleType:
        """Return the pytest plugin that starts each test afresh and records each of its reports, a module since pytest
        hashes a hook's plugins for a test that sits outside the folder of a loaded conftest."""
        plugin = ModuleType("lab_trace")
        vars(plugin).update(pytest_runtest_logstart=self.start, pytest_runtest_logreport=self.record)
        return plugin

    def start(self) -> None:
        """Forget the hits of the test before."""
        HITS.clear()

    def record(self, report: pytest.TestReport) -> None:
        """Credit every function hit so far to the reported test and add the phase's seconds to it."""
        self.durations[report.nodeid] = self.durations.get(report.nodeid, 0.0) + report.duration
        for function in list(HITS):
            self.tests.setdefault(function, set()).add(report.nodeid)


def lead(parent: int) -> None:
    """Give this child forked by parent a session of its own, as a GitHub test worker has, so a test that ends the
    processes of its session spares the runner's and finds its own. It leaves the group a stopped unit is killed by,
    so it asks to be killed once parent ends, and ends here when parent is gone already."""
    setsid()
    if CDLL(None, use_errno=True).prctl(PR_SET_PDEATHSIG, SIGKILL, 0, 0, 0) != 0:
        raise OSError(get_errno(), "prctl refused PR_SET_PDEATHSIG")
    if getppid() != parent:
        raise ProcessLookupError(f"the process {parent} that forked this child ended")


def leave(work: Callable[[], int], parent: int) -> NoReturn:
    """End this child forked by parent, which leads its own session, with the code work returns, or as crashed when
    work raises."""
    code = CRASHED
    try:
        lead(parent)
        code = work()
    except Exception:
        print_exc()
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        _exit(code)


class WarmLoop:
    """Replaces pytest's test loop: it forks one child per mutant over the tests collected once."""

    def __init__(self, members: Sequence[str], tests: Sequence[str], memory: KillMemory, lanes: int) -> None:
        self.members = members
        self.tests = tests
        self.memory = memory
        self.lanes = lanes
        self.started = monotonic()
        self.collection = 0.0
        self.rows: list[Row] = []

    def plugin(self) -> SimpleNamespace:
        """Return the pytest plugin whose test loop is run."""
        return SimpleNamespace(pytest_runtestloop=self.run)

    def run(self, session: pytest.Session) -> bool | None:
        """Grade every member, at most lanes children at a time; a failed collection is left to pytest's loop."""
        self.collection = monotonic() - self.started
        if session.testsfailed:
            return None
        items = {item.nodeid: item for item in session.items}
        freeze()
        pending = list(self.members)
        running: dict[int, tuple[str, float]] = {}
        while pending or running:
            while pending and len(running) < self.lanes:
                name = pending.pop(0)
                running[self.fork(session, items, name)] = (name, monotonic())
            self.reap(running)
        return True

    def reap(self, running: dict[int, tuple[str, float]]) -> None:
        """Wait for a child and record the row of the running mutant it graded."""
        pid, status = wait()
        if pid in running:
            name, started = running.pop(pid)
            self.rows.append(Row(name, status_of(waitstatus_to_exitcode(status)), monotonic() - started))

    def fork(self, session: pytest.Session, items: Mapping[str, pytest.Item], name: str) -> int:
        """Start the child that grades name and return its pid; the child never returns into the session."""
        parent = getpid()
        pid = fork()
        if not pid:
            leave(partial(self.child, session, items, name), parent)
        return pid

    def child(self, session: pytest.Session, items: Mapping[str, pytest.Item], name: str) -> int:
        """Select name through the trampolines and run its covering tests, the remembered killer first."""
        environ[SWITCH] = name
        order = self.memory.prepare(name, self.tests)
        return run_items(session, [items[test] for test in order if test in items])


def collected_status(code: int) -> int:
    """Return the stats record status of a pytest exit code: zero when the session collected no test, since test
    files that hold no test have nothing to trace, and the code itself otherwise."""
    return 0 if code == NOTHING_COLLECTED else code


def packaged(modules: Mapping[str, ModuleType]) -> list[str]:
    """Name every loaded module of the package the runner shares with the code it grades."""
    return [name for name in modules if name == PACKAGE or name.startswith(f"{PACKAGE}.")]


def under_test(
    tree: Path,
    session: Callable[[], int | pytest.ExitCode],
    modules: MutableMapping[str, ModuleType] = sys.modules,
    path: list[str] = sys.path,
) -> int | pytest.ExitCode:
    """Run one pytest session in tree, the tree under test, then give the runner back its own tree.

    While the session runs, the working directory is tree, the package modules the runner loaded are out of modules
    and tree leads path in place of the directory the runner started in, so the tests import tree's code even when the
    runner was started from another tree; afterwards tree's package modules are dropped and the runner's modules, path
    and working directory come back.
    """
    start = getcwd()
    own = {name: modules.pop(name) for name in packaged(modules)}
    saved = list(path)
    path[:] = [str(tree), *(entry for entry in saved if entry != start)]
    chdir(tree)
    try:
        return session()
    finally:
        chdir(start)
        path[:] = saved
        for name in packaged(modules):
            del modules[name]
        modules.update(own)


def collect(tree: Path, options: Sequence[str], chosen: list[str]) -> list[dict[str, Any]]:
    """Run chosen once in tree with stats tracing on and return the one stats result the cache splits per test file."""
    recorder = Recorder()
    environ[SWITCH] = STATS
    started = process_time()
    status = under_test(tree, partial(pytest.main, [*options, *chosen], plugins=[recorder.plugin()]))
    tests = {function: sorted(names) for function, names in recorder.tests.items()}
    cpu = process_time() - started
    return [{"status": collected_status(int(status)), "tests": tests, "durations": recorder.durations, "cpu": cpu}]


def trace_lanes(trace: Trace, batches: list[list[str]], folder: Path, ended: IO[str]) -> int:
    """Trace each batch in a forked child of its own, at most LANES at a time, which writes its records to folder under
    the batch's index. Tell ended the index of each batch that ends, with the exit code of a child that left no
    records, and at last null. After a red batch or a lost child no other starts, and the ones beside it still end."""
    freeze()
    parent = getpid()
    waiting = list(enumerate(batches))
    running: dict[int, int] = {}

    def answered(index: int, paths: list[str]) -> int:
        """Write what trace answers for a batch."""
        ended.close()
        (folder / str(index)).write_text(json.dumps(trace(paths)))
        return 0

    while waiting or running:
        while waiting and len(running) < LANES:
            index, paths = waiting.pop(0)
            pid = fork()
            if not pid:
                leave(partial(answered, index, paths), parent)
            running[pid] = index
        pid, status = wait()
        if pid not in running:
            continue
        index = running.pop(pid)
        lost = status != 0 or not (folder / str(index)).exists()
        if lost or failed(json.loads((folder / str(index)).read_text())):
            waiting.clear()
        print(json.dumps([index, waitstatus_to_exitcode(status) if lost else None]), file=ended, flush=True)
    print(json.dumps(None), file=ended, flush=True)
    return 0


def side_by_side(trace: Trace, batches: list[list[str]]) -> Iterator[tuple[int, list[dict[str, Any]]]]:
    """Give the index and the records of each batch when it ends, traced by trace_lanes in a child forked at once, so
    the lanes neither wait while this process stores records nor inherit the memory that takes. A lost child ends the
    runner with its exit code once the batches beside it ended, as a trace in this process would."""
    sys.stdout.flush()
    sys.stderr.flush()
    lost: list[int] = []
    with TemporaryDirectory() as name:
        folder = Path(name)
        source, sink = pipe()
        parent = getpid()
        pid = fork()
        if not pid:
            leave(partial(trace_lanes, trace, batches, folder, open(sink, "w")), parent)
        close(sink)
        with open(source) as ended:
            for line in ended:
                if (batch := json.loads(line)) is None:
                    break
                index, code = batch
                if code is None:
                    yield index, json.loads((folder / str(index)).read_text())
                else:
                    lost.append(code)
        status = waitstatus_to_exitcode(waitpid(pid, 0)[1])
    if lost or status:
        raise SystemExit((lost or [status])[0])


def stats(
    root: Path, cache: Path, file_batch: Sequence[str], options: Sequence[str], tree: Path
) -> list[dict[str, Any]]:
    """Return the stats records of file_batch from the cache keyed by root's content, collecting misses in tree, each
    BATCH of them in a child of its own, LANES children at a time, and stored by this process when it ends, for as
    long as the unit runs, since the lanes go on meanwhile. The cache also keeps the walk over every module."""
    batches = Batches(BATCH, side_by_side, math.inf, partial(KeptInputs, folder=cache))
    records: list[dict[str, Any]] = collect_cached_stats(  # pyright: ignore[reportUnknownVariableType]
        root, cache, {}, list(file_batch), list(options), partial(collect, tree, options), batches
    )
    return records


class Lacking(Exception):
    """The stats cache holds no record that fits these test files."""

    def __init__(self, files: list[str]) -> None:
        super().__init__(files)
        self.files = files


def refuse_trace(files: list[str]) -> NoReturn:
    """Refuse to trace the test files the stats cache asks for."""
    raise Lacking(files)


def wanted(root: Path, cache: Path, files: Sequence[str], options: Sequence[str]) -> list[dict[str, str]]:
    """Name the record of each test file, the pointer the cache finds it by and the object workers share it under,
    whose name adds this runner's code and Python to the key, since both decide a record and neither is in it."""
    from scripts.ci_lab.expand_mutation import file_digest, stats_records

    tracer = [file_digest(Path(__file__)), sys.version]
    return [
        {"key": key, "pointer": pointer, "name": digest([key, *tracer])}
        for key, pointer in stats_records(root, files, options, cache)
    ]


def kept(root: Path, cache: Path, file_batch: Sequence[str], options: Sequence[str]) -> dict[str, Any]:
    """Return the stats records of file_batch when the cache holds them all, else the names of those it lacks."""
    batches = Batches(graph=partial(KeptInputs, folder=cache))
    try:
        return {"stats": collect_cached_stats(root, cache, {}, list(file_batch), list(options), refuse_trace, batches)}
    except Lacking as found:
        return {"wanted": wanted(root, cache, found.files, options)}


def mutants(
    unit: Unit,
    tests: Mapping[str, float],
    memory: KillMemory,
    options: Sequence[str],
    budget: float,
    cap: int,
    tree: Path,
) -> tuple[list[Row], float]:
    """Grade every mutant of unit here over tree and return its rows with the seconds the one collection took."""
    if not tests:
        return [Row(name, NO_TESTS, 0.0) for name in unit.members], 0.0
    ordered = sorted(tests, key=tests.__getitem__)
    loop = WarmLoop(unit.members, ordered, memory, lanes(len(unit.members), sum(tests.values()), budget, cap))
    environ[SWITCH] = CLEAN
    status = under_test(tree, partial(pytest.main, [*options, *ordered], plugins=[loop.plugin(), memory]))
    if status:
        raise SystemExit(int(status))
    return loop.rows, loop.collection


def run(request: Mapping[str, Any]) -> dict[str, Any]:
    """Run the unit a request names over the tree it names, the working directory when it names none, and return
    its JSON result. A stats request with share set that lacks a record names the records it wants and traces
    nothing."""
    unit = Unit(request["kind"], request["key"], tuple(request["members"]))
    tree = Path(request.get("tree") or getcwd())
    if unit.kind == STATS:
        root, cache, options = Path(request["root"]), Path(request["cache"]), request["options"]
        if request.get("share"):
            return kept(root, cache, unit.members, options)
        return {"stats": stats(root, cache, unit.members, options, tree)}
    memory = KillMemory(Path(request["killers"]))
    rows, collection = mutants(
        unit, request["tests"], memory, request["options"], request["budget"], request["cap"], tree
    )
    return {"collection_seconds": collection, "rows": [asdict(row) for row in rows]}


def main(argv: Sequence[str]) -> int:
    """Read the request file, run its unit and write the result file."""
    install(sys.modules)
    request, output = argv
    Path(output).write_text(json.dumps(run(json.loads(Path(request).read_text()))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

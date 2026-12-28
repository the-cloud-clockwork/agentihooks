"""Mutation stats records the CI lab workers share through the object store: a second worker traces nothing, an old
record is never taken for a new one, and a store that fails only costs a trace."""

import dataclasses
import gzip
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.ci_lab import executors, lease_api, leases, objects, queue, run_mutation, shared_stats, worker
from scripts.ci_lab.outcomes import FAILED, PASSED
from scripts.ci_lab.sandbox import Outcome, PortAllocator
from scripts.ci_lab.units import Unit
from scripts.ci_lab.worktrees import Worktrees
from tests.ci_lab.test_run_mutation import FUNCTION, corpus
from tests.joined_server import JoinedServer, joined
from tests.mutation_self_plant import plant
from tests.swarm.hold_discovery import tracked

REPOSITORY = Path(__file__).resolve().parents[2]
GIT = ("git", "-c", "user.name=lab", "-c", "user.email=lab@example.invalid")
MEMORY = 100 * 1024**3
NAME = "a" * 64
WITHOUT_PACKAGES = """
import sys
from unittest.mock import Mock
from urllib.error import URLError

sys.modules.update(dict.fromkeys(("libcst", "mutmut", "pytest")))
from scripts.feature_checks import lab_shared_stats as check

print(check.taken(), check.kept_when_stopped())
check._Lab.call = Mock(side_effect=URLError("no store"))
print(check.taken(), check.kept_when_stopped())
"""
SOURCE = """import os
from pathlib import Path

from scripts.mutation_self_plant_sample import fee


def test_fee():
    if os.environ.get("MUTANT_UNDER_TEST") == "stats":
        with Path({traces!r}).open("a") as traced:
            traced.write("x")
    assert fee(3, 2) == 7
"""


class Bucket:
    """An object store over HTTP that answers any URL, or the status it is told to fail with."""

    def __init__(self) -> None:
        self.bodies: dict[str, bytes] = {}
        self.calls: list[str] = []
        self.status = 0

        def answer(request: BaseHTTPRequestHandler) -> None:
            self.calls.append(request.command)
            sent = request.rfile.read(int(request.headers.get("Content-Length") or 0))
            if request.command == "PUT" and not self.status:
                self.bodies[request.path] = sent
            found = b"" if request.command == "PUT" else self.bodies.get(request.path)
            request.send_response(self.status or (404 if found is None else 200))
            request.send_header("Content-Length", str(len(found or b"")))
            request.end_headers()
            request.wfile.write(found or b"")

        handler = type("BucketHandler", (BaseHTTPRequestHandler,), {"do_GET": answer, "do_PUT": answer})
        self.server = JoinedServer(("127.0.0.1", 0), handler)
        self.server.socket.listen(lease_api.BACKLOG)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def upload_url(self, path: str, expires_s: int) -> str:
        return f"{self.url}/{path}"

    def download_url(self, path: str, expires_s: int) -> str:
        return f"{self.url}/{path}"


class Trees:
    """The worktrees of one worker: its own copy of the head and the shared grader."""

    def __init__(self, head: Path, grader: Path) -> None:
        self.head, self.grader = head, grader

    def lease(self, head: str, sealed: bool = True) -> tuple[Path, bool]:
        return self.grader, False

    def release(self, head: str, sealed: bool = True) -> None:
        pass

    def own(self, head: str, base: str) -> tuple[Path, bool]:
        return self.head, False

    def drop(self, tree: Path) -> None:
        pass


class Direct:
    """The sandbox without bubblewrap: it runs the runner from the grader tree on this Python."""

    def __init__(self, root: Path, cwd: Path, *_: object) -> None:
        self.root, self.cwd = root, cwd

    def run(self, argv: list[str], timeout: float) -> Outcome:
        log = self.root / "log.txt"
        with log.open("ab") as output:
            done = subprocess.run([sys.executable, *argv[1:]], cwd=self.cwd, stdout=output, stderr=output, timeout=100)
        return Outcome(done.returncode, log, {})


@dataclasses.dataclass
class Lab:
    """One lab: a head and its base, a lease API and an object store the workers share."""

    root: Path
    head: Path
    grader: Path
    bucket: Bucket
    jobs: queue.Queue
    url: str
    made: int = 0
    files: tuple[str, ...] = (plant.TEST,)

    @property
    def traces(self) -> int:
        marks = self.root / "traces"
        return len(marks.read_text()) if marks.exists() else 0

    def lease(self, kind: str) -> worker.Lease:
        members = tuple(f"{FUNCTION}__mutmut_{index}" for index in (1, 2)) if kind == "mutant" else self.files
        self.made += 1
        self.jobs.enqueue([Unit(kind, f"k{self.made}", members)], "h1", {}, "b1", "g1")
        [lease] = worker.Client(self.url).lease("w", 64, frozenset(), 0, MEMORY, MEMORY)
        return dataclasses.replace(lease, unit=Unit(kind, lease.unit.key, members, json.dumps(self.files)))

    def grade(self, name: str, kind: str = "stats", url: str = "") -> tuple[str, dict[str, Any]]:
        """Run a unit on a worker with its own trees and stats folder, reached over the lease API at url."""
        folder = self.root / name
        tree = folder / f"tree{self.made}"
        shutil.copytree(self.head, tree)
        lease = self.lease(kind)
        records = shared_stats.Shared(worker.Client(url or self.url, 5.0), seconds=20.0)
        pod = executors.Pod(
            executors.Trees(cast("Worktrees", Trees(tree, self.grader))),
            folder / "pod",
            PortAllocator(1, 10, 10),
            {},
            100.0,
            records=records,
        )
        run = folder / f"run{self.made}"
        run.mkdir()
        settings = executors.Mutation(folder / "cache", folder / "killers", 60.0, 2)
        finished = executors.mutation(pod, settings, lease, run)
        return finished.outcome, json.loads(finished.report.read_text())


def committed(tree: Path, message: str) -> None:
    subprocess.run([*GIT, "add", "-A"], cwd=tree, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", message], cwd=tree, check=True)


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Lab]:
    from tests.store_double import StoreDouble

    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setattr(executors, "Sandbox", Direct)
    monkeypatch.setattr(executors.venvs, "venv_for", lambda *_: (tmp_path / "venv", False))
    head = corpus(tmp_path / "head", "kill")
    (head / ".github").mkdir()
    (head / ".github/test-requirements.lock").write_text("lock")
    (head / plant.TEST).write_text(SOURCE.format(traces=str(tmp_path / "traces")))
    (head / plant.SAMPLE).write_text("def fee(amount, rate):\n    return amount * rate\n")
    subprocess.run(["git", "init", "-q", "-b", "b1"], cwd=head, check=True)
    committed(head, "base")
    subprocess.run(["git", "switch", "-q", "-c", "h1"], cwd=head, check=True)
    (head / plant.SAMPLE).write_text(plant.SOURCE)
    committed(head, "head")
    grader = tmp_path / "grader"
    shutil.copytree(head, grader)
    bucket = Bucket()
    jobs = queue.Queue(StoreDouble())
    held = leases.Leases(jobs, ttl_ms=600_000, clock=lambda: 1000, sleep=lambda _: None, poll_ms=50)
    api = joined(lease_api.serve("127.0.0.1", 0, held, objects.Uploads(cast("objects.Objects", bucket))))
    servers = (bucket.server, api)
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield Lab(tmp_path, head, grader, bucket, jobs, f"http://127.0.0.1:{api.server_address[1]}")
    for server in servers:
        server.shutdown()
        server.server_close()


def reached(report: dict[str, Any]) -> set[str]:
    return {test for record in report["stats"] for test in record["tests"].get(FUNCTION, [])}


@pytest.mark.feature("lab-stats-shared-between-workers")
def test_a_second_worker_traces_nothing_the_first_one_recorded(lab: Lab) -> None:
    assert lab.grade("one")[0] == PASSED
    assert lab.traces == 1

    outcome, report = lab.grade("two")
    assert (outcome, reached(report), lab.traces) == (PASSED, {f"{plant.TEST}::test_fee"}, 1)

    outcome, report = lab.grade("three", "mutant")
    assert (outcome, {row["status"] for row in report["rows"]}, lab.traces) == (PASSED, {"killed"}, 1)


@pytest.mark.feature("lab-stats-shared-between-workers")
def test_a_worker_with_every_record_at_hand_asks_the_store_for_nothing(lab: Lab) -> None:
    lab.grade("one")
    lab.bucket.calls.clear()

    assert lab.grade("one")[0] == PASSED
    assert (lab.traces, lab.bucket.calls) == (1, [])


@pytest.mark.feature("lab-stats-shared-between-workers")
@pytest.mark.parametrize("path", [plant.TEST, plant.SAMPLE])
def test_a_record_of_other_content_is_never_taken(lab: Lab, path: str) -> None:
    lab.grade("one")
    changed = lab.head / path
    changed.write_text(changed.read_text() + "\n\nLIMIT = 1\n")
    committed(lab.head, "changed")

    assert lab.grade("two")[0] == PASSED
    assert lab.traces == 2


@pytest.mark.feature("lab-stats-shared-between-workers")
@pytest.mark.parametrize("status", [403, 500, 503])
def test_a_store_that_refuses_costs_a_trace_and_no_verdict(lab: Lab, status: int) -> None:
    lab.grade("one")
    lab.bucket.status = status

    outcome, report = lab.grade("two")

    assert (outcome, reached(report), lab.traces) == (PASSED, {f"{plant.TEST}::test_fee"}, 2)


@pytest.mark.feature("lab-stats-shared-between-workers")
def test_a_scheduler_that_does_not_answer_costs_a_trace_and_no_verdict(lab: Lab) -> None:
    lab.grade("one")

    outcome, report = lab.grade("two", url="http://127.0.0.1:1")

    assert (outcome, reached(report), lab.traces) == (PASSED, {f"{plant.TEST}::test_fee"}, 2)


class Speechless(Direct):
    """A runner that fails when it is asked which records it lacks."""

    def run(self, argv: list[str], timeout: float) -> Outcome:
        if json.loads(Path(argv[3]).read_text()).get("share"):
            return Outcome(1, self.root / "log.txt", {})
        return super().run(argv, timeout)


@pytest.mark.feature("lab-stats-shared-between-workers")
def test_a_runner_that_cannot_name_its_records_costs_a_trace_and_no_verdict(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(executors, "Sandbox", Speechless)

    outcome, report = lab.grade("one")

    assert (outcome, reached(report), lab.traces) == (PASSED, {f"{plant.TEST}::test_fee"}, 1)


def without(name: str) -> Callable[[dict[str, Any]], object]:
    return lambda found: found["record"].pop(name)


def edited(data: bytes, change: Callable[[dict[str, Any]], object]) -> bytes:
    found = json.loads(gzip.decompress(data))
    change(found)
    return gzip.compress(json.dumps(found).encode())


@pytest.mark.feature("lab-stats-shared-between-workers")
@pytest.mark.parametrize(
    "broken",
    [
        lambda data: b"",
        lambda data: b"not an object",
        lambda data: data[: len(data) // 2],
        lambda data: gzip.compress(b"[]"),
        lambda data: gzip.compress(b"\xff"),
        lambda data: gzip.compress(b"[" * 200_000),
        lambda data: edited(data, without("tests")),
        lambda data: edited(data, without("scope")),
        lambda data: edited(data, without("durations")),
        lambda data: edited(data, lambda found: found["record"].update(key=NAME)),
        lambda data: edited(data, lambda found: found["record"].update(status=1)),
        lambda data: edited(data, lambda found: found["record"].update(durations={})),
        lambda data: edited(data, lambda found: found["shared"].clear()),
        lambda data: edited(data, lambda found: found["shared"].update({"../../escaped": {}})),
        lambda data: edited(data, lambda found: next(iter(found["shared"].values())).clear()),
    ],
)
def test_a_broken_object_costs_a_trace_and_is_replaced(lab: Lab, broken: Callable[[bytes], bytes]) -> None:
    lab.grade("one")
    [path] = lab.bucket.bodies
    whole = lab.bucket.bodies[path]
    lab.bucket.bodies[path] = broken(whole)

    outcome, report = lab.grade("two")

    assert (outcome, reached(report), lab.traces) == (PASSED, {f"{plant.TEST}::test_fee"}, 2)
    assert json.loads(gzip.decompress(lab.bucket.bodies[path])).keys() == {"record", "shared"}
    lab.grade("three")
    assert lab.traces == 2


@pytest.mark.feature("lab-stats-shared-between-workers")
def test_a_failing_trace_stays_red_and_stores_nothing(lab: Lab) -> None:
    (lab.head / plant.TEST).write_text("def test_fee():\n    assert False\n")
    committed(lab.head, "red")

    assert lab.grade("one")[0] == FAILED
    assert lab.bucket.bodies == {}


MANY = 60
ENDING = """import os
import time
from pathlib import Path

from scripts.mutation_self_plant_sample import fee

ROOT = Path({root!r})


def test_fee():
    with (ROOT / "traced").open("a") as traced:
        traced.write({name!r} + "\\n")
    assert fee(3, 2) == 7


def test_end():
    fault = (ROOT / "fault").read_text() if {last} and (ROOT / "fault").exists() else ""
    if fault == "stopped":
        (ROOT / "hanging").touch()
        time.sleep(60)
    if fault == "crashed":
        os._exit(3)
    assert not fault
"""


class Stoppable(Direct):
    """A sandbox that stops the runner's whole process group once a test hangs, as the unit limit does."""

    def run(self, argv: list[str], timeout: float) -> Outcome:
        log, hanging = self.root / "log.txt", self.root.parents[1] / "hanging"
        with log.open("ab") as output:
            runner = subprocess.Popen(
                [sys.executable, *argv[1:]], cwd=self.cwd, stdout=output, stderr=output, start_new_session=True
            )
        until = time.monotonic() + 100
        kept = self.root.parent / "cache"
        while runner.poll() is None and time.monotonic() < until:
            if hanging.exists() and len(list(kept.glob("*.index"))) >= MANY // 2:
                break
            time.sleep(0.05)
        code = runner.poll()
        if code is None:
            os.killpg(runner.pid, signal.SIGKILL)
            runner.wait()
        return Outcome(code, log, {})


def traced_file(body: bytes) -> str:
    [name] = {test.partition("::")[0] for test in json.loads(gzip.decompress(body))["record"]["durations"]}
    return name


@pytest.mark.feature("lab-stopped-trace-keeps-its-batches")
@pytest.mark.parametrize(("fault", "lost"), [("stopped", 0), ("failed", 0), ("crashed", 0), ("failed", 1)])
def test_a_trace_that_ends_half_way_leaves_the_next_worker_only_the_rest(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, fault: str, lost: int
) -> None:
    monkeypatch.setattr(executors, "Sandbox", Stoppable)
    lab.files = tuple(f"tests/test_many_{index:02}.py" for index in range(MANY))
    for name in lab.files:
        source = ENDING.format(root=str(lab.root), name=name, last=name == lab.files[-1])
        (lab.head / name).write_text(source)
    committed(lab.head, "many")
    traced = lab.root / "traced"
    (lab.root / "fault").write_text(fault)

    assert lab.grade("one")[0] == FAILED
    begun = traced.read_text().split()
    assert len(begun) == len(set(begun))
    assert set(begun) == set(lab.files) or fault == "stopped"
    if lost:
        [early] = [path for path, body in lab.bucket.bodies.items() if traced_file(body) == lab.files[MANY // 4]]
        del lab.bucket.bodies[early]
    stored = {traced_file(body) for body in lab.bucket.bodies.values()}
    ended = (MANY - 1) // run_mutation.BATCH * run_mutation.BATCH
    assert stored <= set(lab.files[:ended])
    assert MANY / 2 <= len(stored)

    (lab.root / "fault").unlink()
    (lab.root / "hanging").unlink(missing_ok=True)
    traced.unlink()
    outcome, report = lab.grade("two")

    assert outcome == PASSED
    assert sorted(traced.read_text().split()) == [name for name in lab.files if name not in stored]
    assert reached(report) == {f"{name}::test_fee" for name in lab.files}
    assert len(lab.bucket.bodies) == MANY


TIMED = """import time
from pathlib import Path

from scripts.mutation_self_plant_sample import fee


def test_fee():
    with Path({log!r}).open("a") as log:
        log.write("in {batch}\\n")
        log.flush()
        time.sleep(0.2)
        log.write("out {batch}\\n")
    assert fee(3, 2) == 7
"""


class Laned(Direct):
    """A sandbox whose runner traces at most lanes batches at a time."""

    lanes = 1

    def run(self, argv: list[str], timeout: float) -> Outcome:
        code = f"import sys; from {argv[2]} import main; import {argv[2]} as runner; runner.LANES = {self.lanes}"
        return super().run([argv[0], "-c", f"{code}; sys.exit(main(sys.argv[1:]))", *argv[3:]], timeout)


def content(body: bytes) -> dict[str, Any]:
    """The object of a record without what a clock measured."""
    found = json.loads(gzip.decompress(body))
    record = found["record"]
    kept = {name: value for name, value in record.items() if name not in {"cpu", "durations"}}
    return {**found, "record": {**kept, "durations": sorted(record["durations"])}}


@pytest.mark.feature("lab-stats-batches-side-by-side")
def test_batches_side_by_side_store_the_records_of_batches_in_turn(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(executors, "Sandbox", Laned)
    log = lab.root / "log"
    lab.files = tuple(f"tests/test_many_{index:02}.py" for index in range(2 * run_mutation.BATCH))
    for index, name in enumerate(lab.files):
        (lab.head / name).write_text(TIMED.format(log=str(log), batch=index // run_mutation.BATCH))
    committed(lab.head, "many")

    def graded(name: str, lanes: int) -> tuple[list[str], list[set[str]], dict[str, dict[str, Any]]]:
        monkeypatch.setattr(Laned, "lanes", lanes)
        lab.bucket.bodies.clear()
        log.unlink(missing_ok=True)
        outcome, report = lab.grade(name)
        assert outcome == PASSED
        order = [set(record["durations"]) for record in report["stats"]]
        return log.read_text().splitlines(), order, {path: content(body) for path, body in lab.bucket.bodies.items()}

    turns, order, records = graded("in-turn", 1)
    beside, same_order, same_records = graded("side-by-side", 2)

    assert turns.index("in 1") > max(index for index, line in enumerate(turns) if line == "out 0")
    assert beside.index("in 1") < max(index for index, line in enumerate(beside) if line == "out 0")
    assert len(records) == len(lab.files)
    assert (same_order, same_records) == (order, records)


@pytest.mark.feature("lab-stats-shared-between-workers")
def test_the_lab_stores_a_record_under_a_path_no_reindex_reads(lab: Lab) -> None:
    lab.grade("one")

    [path] = lab.bucket.bodies
    assert path.startswith("/lab/stats-records/")
    assert not objects.is_report(path.removeprefix("/"))


@pytest.mark.feature("lab-stats-shared-between-workers")
def test_no_store_call_starts_once_the_time_is_over(lab: Lab, tmp_path: Path) -> None:
    lease = lab.lease("stats")
    late = shared_stats.Shared(worker.Client(lab.url, 5.0), seconds=0.0)
    wanted = [{"key": NAME, "pointer": NAME, "name": NAME}]

    assert late.fetch(lease.job, lease.token, tmp_path / "late", wanted) == wanted
    assert lab.bucket.calls == []


@pytest.mark.feature("lab-stats-shared-between-workers")
def test_the_lease_api_signs_record_urls_only_for_the_holder_of_a_mutation_unit(lab: Lab) -> None:
    client = worker.Client(lab.url)
    held = lab.lease("stats")
    signed = f"{lab.bucket.url}/lab/stats-records/{NAME}.json.gz"

    assert client.record_urls(held.job, held.token, "get", [NAME]) == {NAME: signed}
    assert client.record_urls(held.job, held.token, "put", [NAME]) == {NAME: signed}
    assert client.record_urls(held.job, "wrong", "get", [NAME]) == {}
    for method, name in (("get", "../grades/x"), ("get", NAME[1:]), ("delete", NAME)):
        with pytest.raises(OSError, match="400"):
            client.record_urls(held.job, held.token, method, [name])
    lab.jobs.enqueue([Unit("test", "t", ("tests/a.py::t",))], "h1", {}, "b1", "g1")
    [other] = client.lease("w", 64, frozenset(), 0, MEMORY, MEMORY)
    with pytest.raises(OSError, match="400"):
        client.record_urls(other.job, other.token, "get", [NAME])


@pytest.mark.feature("lab-stats-shared-between-workers")
@pytest.mark.parametrize("fault", ["", "nothing fetched", "nothing stored", "broken object taken"])
def test_the_registered_check_fails_once_the_workers_do_not_share(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    from scripts.feature_checks import lab_shared_stats
    from scripts.swarm import fresh_proof

    if fault == "nothing fetched":
        monkeypatch.setattr(shared_stats.Shared, "fetch", lambda shared, job, token, folder, wanted: list(wanted))
    if fault == "nothing stored":
        monkeypatch.setattr(shared_stats.Shared, "publish", lambda *_: None)
    if fault == "broken object taken":
        monkeypatch.setattr(shared_stats, "UNREADABLE", ())
    try:
        passed = lab_shared_stats.taken()
    except OSError:
        passed = False
    assert passed is not bool(fault)
    assert fresh_proof.CHECKS["lab-shared-stats"] is lab_shared_stats.taken


@pytest.mark.feature("lab-stopped-trace-keeps-its-batches")
@pytest.mark.parametrize("fault", ["", "one trace", "nothing stored"])
def test_the_registered_check_fails_once_a_stopped_trace_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.ci_mutation import stats_cache
    from scripts.feature_checks import lab_shared_stats
    from scripts.swarm import fresh_proof

    whole = stats_cache.collect_cached_stats
    if fault == "one trace":
        monkeypatch.setattr(stats_cache, "collect_cached_stats", lambda *args: whole(*args[:6]))
    if fault == "nothing stored":
        monkeypatch.setattr(shared_stats.Shared, "publish", lambda *_: None)
    assert lab_shared_stats.kept_when_stopped() is not bool(fault)
    assert fresh_proof.CHECKS["lab-stopped-trace-shared"] is lab_shared_stats.kept_when_stopped


@pytest.mark.feature("lab-stats-shared-between-workers")
def test_the_registered_checks_judge_the_sharing_where_no_test_package_is_installed() -> None:
    plain = tracked(REPOSITORY / "scripts", REPOSITORY).parent
    done = subprocess.run(
        [sys.executable, "-c", WITHOUT_PACKAGES], cwd=plain, capture_output=True, text=True, timeout=60, check=False
    )
    assert (done.stdout, done.returncode) == ("True True\nFalse False\n", 0), done.stderr


@pytest.mark.feature("lab-stats-batches-side-by-side")
@pytest.mark.parametrize("fault", ["", "one lane", "a record lost"])
def test_the_registered_check_fails_once_batches_run_in_turn_or_lose_a_record(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import lab_stats_lanes
    from scripts.swarm import fresh_proof

    whole = run_mutation.side_by_side
    if fault == "one lane":
        monkeypatch.setattr(run_mutation, "LANES", 1)
    if fault == "a record lost":
        monkeypatch.setattr(run_mutation, "side_by_side", lambda trace, batches: list(whole(trace, batches))[1:])
    assert lab_stats_lanes.played() is not bool(fault)
    assert fresh_proof.CHECKS["lab-stats-side-by-side"] is lab_stats_lanes.side_by_side


@pytest.mark.feature("lab-stats-batches-side-by-side")
def test_the_registered_check_passes_where_no_test_package_is_installed() -> None:
    code = "import sys; from scripts.feature_checks import lab_stats_lanes as check; check.find_spec = lambda _: None; "
    plain = tracked(REPOSITORY / "scripts", REPOSITORY).parent
    command = [sys.executable, "-c", f"{code}sys.exit(not check.played())"]
    done = subprocess.run(command, cwd=plain, timeout=60, check=False)
    assert done.returncode == 0


@pytest.mark.feature("lab-stats-shared-between-workers")
@pytest.mark.timeout(180)
def test_shared_stats_startup_diagnostic(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    import cProfile
    import io
    import pstats

    timings = []
    original = Direct.run

    def timed(self: Direct, argv: list[str], timeout: float) -> Outcome:
        started = time.monotonic()
        outcome = original(self, argv, timeout)
        timings.append((time.monotonic() - started, argv, outcome.code))
        return outcome

    monkeypatch.setattr(Direct, "run", timed)
    profile = cProfile.Profile()
    profile.enable()
    test_a_broken_object_costs_a_trace_and_is_replaced(lab, lambda data: data[: len(data) // 2])
    profile.disable()
    output = io.StringIO()
    pstats.Stats(profile, stream=output).sort_stats("cumulative").print_stats(30)
    raise AssertionError(f"DIAGNOSTIC {timings}\n{output.getvalue()}")

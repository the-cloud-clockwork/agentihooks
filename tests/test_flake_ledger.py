import json
import os
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pluggy
import pytest
import xdist.newhooks
import yaml
from xdist.scheduler import LoadScopeScheduling

from tests.flake_ledger import WORKER_FILES, FlakeLedger, RefillingLoadGroupScheduling

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).parent.parent

_PROBES = """
import pytest

CALLS = {"once": 0}


def test_passes():
    pass


def test_fails_once():
    CALLS["once"] += 1
    assert CALLS["once"] > 1, "first attempt fails"


def test_always_fails():
    assert False, "every attempt fails"


@pytest.fixture
def broken():
    raise RuntimeError("setup breaks every attempt")


def test_setup_always_fails(broken):
    pass


@pytest.fixture
def teardown_breaks_once():
    yield
    CALLS["teardown"] = CALLS.get("teardown", 0) + 1
    if CALLS["teardown"] == 1:
        raise RuntimeError("teardown breaks the first attempt")


def test_teardown_fails_once(teardown_breaks_once):
    pass


@pytest.fixture
def teardown_breaks():
    yield
    raise RuntimeError("teardown breaks every attempt")


def test_teardown_always_fails(teardown_breaks):
    pass
"""


def _run(
    tmp_path: Path,
    *select: str,
    workers: str = "0",
    probes: str = _PROBES,
    reruns: str = "2",
    extra: tuple[str, ...] = (),
    changed: tuple[str, ...] = (),
) -> tuple[subprocess.CompletedProcess[str], list[dict]]:
    (tmp_path / "test_probes.py").write_text(probes)
    ledger = tmp_path / "flakes.jsonl"
    targets = [f"test_probes.py::{name}" for name in select] or ["test_probes.py"]
    changed_path = tmp_path / "changed.json"
    changed_path.write_text(json.dumps(changed))
    try:
        result = _pytest(tmp_path, ledger, targets, workers, reruns, extra, changed_path)
    except subprocess.TimeoutExpired as hung:
        pytest.fail(f"probe pytest hung:\n{hung.stdout}\n{hung.stderr}")
    lines = ledger.read_text().splitlines() if ledger.exists() else []
    return result, [json.loads(line) for line in lines]


def _pytest(
    tmp_path: Path,
    ledger: Path,
    targets: list[str],
    workers: str,
    reruns: str,
    extra: tuple[str, ...],
    changed_path: Path,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", *targets, "-p", "xdist", "-p", "rerunfailures", "-p", "tests.flake_ledger"]
        + ["-p", "no:cacheprovider", "-n", workers, "--reruns", reruns, "-q", *extra],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env={
            **os.environ,
            "PYTHONPATH": str(_ROOT),
            "PYTEST_ADDOPTS": "",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "CI_FLAKES": str(ledger),
            "CI_CHANGED_TESTS": str(changed_path),
            "GITHUB_RUN_ID": "4242",
            "GITHUB_RUN_ATTEMPT": "1",
        },
        timeout=45,
    )


@pytest.mark.feature("flake-ledger-retry-pass-recorded")
@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_test_that_passes_on_retry_passes_and_is_recorded_as_a_flake(tmp_path, workers):
    result, records = _run(tmp_path, "test_passes", "test_fails_once", workers=workers)
    assert result.returncode == 0, result.stdout + result.stderr
    [traceback] = records[0].pop("tracebacks")
    assert "first attempt fails" in traceback
    assert records == [
        {
            "test": "test_probes.py::test_fails_once",
            "run": "4242",
            "run_attempt": "1",
            "attempts": 2,
            "outcome": "flaky",
            "errors": ["AssertionError: first attempt fails"],
        }
    ]


@pytest.mark.feature("flake-ledger-retry-pass-recorded")
@pytest.mark.parametrize("workers", ["0", "2"])
def test_retry_pass_publishes_the_first_attempt_traceback(tmp_path, workers, capsys):
    from tests import flake_budget

    probes = """
attempt = 0

def failing_operation():
    raise RuntimeError("first attempt traceback marker " + "x" * 400 + " retained tail")

def test_fails_once():
    global attempt
    attempt += 1
    if attempt == 1:
        failing_operation()
"""
    result, records = _run(tmp_path, "test_fails_once", workers=workers, probes=probes, extra=("--tb=short",))
    assert result.returncode == 0, result.stdout + result.stderr
    traceback = records[0]["tracebacks"][0]
    for marker in ("in failing_operation", "raise RuntimeError", "retained tail"):
        assert marker in traceback
        assert marker in result.stdout

    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "flakes.jsonl").write_text((tmp_path / "flakes.jsonl").read_text())
    out = tmp_path / "flake-budget.json"
    assert (
        flake_budget.main(
            [
                "--history",
                str(tmp_path / "history.jsonl"),
                "--reports",
                str(reports),
                "--out",
                str(out),
                "--now",
                "100",
            ]
        )
        == 0
    )
    evidence = json.loads(out.read_text())["retried"][0]["reports"]
    assert evidence == records
    print(result.stdout)
    print(out.read_text())
    assert "in failing_operation" in capsys.readouterr().out


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_test_failing_every_attempt_fails_after_three_attempts(tmp_path, workers):
    result, records = _run(tmp_path, workers=workers)
    assert result.returncode == 1, result.stdout + result.stderr
    by_test = {record["test"]: record for record in records}
    assert set(by_test) == {
        "test_probes.py::test_fails_once",
        "test_probes.py::test_always_fails",
        "test_probes.py::test_setup_always_fails",
        "test_probes.py::test_teardown_fails_once",
        "test_probes.py::test_teardown_always_fails",
    }
    for name in ("test_fails_once", "test_teardown_fails_once"):
        assert by_test[f"test_probes.py::{name}"]["outcome"] == "flaky"
        assert by_test[f"test_probes.py::{name}"]["attempts"] == 2
    assert by_test["test_probes.py::test_teardown_fails_once"]["errors"] == [
        "RuntimeError: teardown breaks the first attempt"
    ]
    for name in ("test_always_fails", "test_setup_always_fails", "test_teardown_always_fails"):
        record = by_test[f"test_probes.py::{name}"]
        assert record["outcome"] == "failed"
        assert record["attempts"] == 3
        assert len(record["errors"]) == 3
    assert by_test["test_probes.py::test_always_fails"]["errors"] == ["AssertionError: every attempt fails"] * 3


_CRASHES = """
import os
from pathlib import Path

import pytest


def _crash_first(name, times):
    marker = Path(name)
    runs = int(marker.read_text()) + 1 if marker.exists() else 1
    marker.write_text(str(runs))
    if runs <= times:
        os._exit(1)


def test_crashes_once():
    _crash_first("crashed-once", 1)


def test_crashes_twice():
    _crash_first("crashed-twice", 2)


def test_crashes_always():
    _crash_first("crashed-always", 99)


@pytest.mark.parametrize("n", range(6))
def test_sibling(n):
    pass
"""


def _run_crash(
    tmp_path: Path, *names: str, reruns: str = "2", changed: tuple[str, ...] = ()
) -> tuple[subprocess.CompletedProcess[str], list[dict]]:
    return _run(
        tmp_path, *names, workers="2", probes=_CRASHES, reruns=reruns, extra=("--dist", "loadgroup"), changed=changed
    )


def test_a_worker_crash_that_passes_on_retry_is_green_and_reports_the_crash(tmp_path):
    result, records = _run_crash(tmp_path, "test_crashes_once")
    assert result.returncode == 0, result.stdout + result.stderr
    [record] = records
    assert record["test"] == "test_probes.py::test_crashes_once"
    assert record["outcome"] == "flaky"
    assert record["crashes"] == 1
    assert record["attempts"] == 2
    [error] = record["errors"]
    assert error.endswith("crashed while running 'test_probes.py::test_crashes_once'")


def test_a_worker_crash_that_repeats_on_retry_stays_red(tmp_path):
    result, records = _run_crash(tmp_path, "test_crashes_twice")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "crashed while running 'test_probes.py::test_crashes_twice'" in result.stdout
    [record] = records
    assert record["test"] == "test_probes.py::test_crashes_twice"
    assert record["outcome"] == "failed"
    assert record["crashes"] == 2
    assert record["attempts"] == int((tmp_path / "crashed-twice").read_text()) == 3
    assert len(record["errors"]) == 2


def test_a_test_crashing_every_attempt_stops_after_its_reruns_and_every_other_test_runs(tmp_path):
    result, records = _run_crash(tmp_path, "test_crashes_always", "test_sibling")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "6 passed" in result.stdout
    assert "maximum crashed workers" not in result.stdout
    assert "crashed while running 'test_probes.py::test_crashes_always'" in result.stdout
    assert (tmp_path / "crashed-always").read_text() == "3"
    [record] = records
    assert record["test"] == "test_probes.py::test_crashes_always"
    assert record["outcome"] == "failed"
    assert record["crashes"] == record["attempts"] == 3


def test_a_crash_past_the_worker_restart_limit_stays_failed(tmp_path: Path) -> None:
    ledger = FlakeLedger(tmp_path / "flakes.jsonl")
    sched = LoadScopeScheduling.__new__(LoadScopeScheduling)
    sched.config = SimpleNamespace(
        option=SimpleNamespace(maxworkerrestart="2", numprocesses=1),
        failures_db=SimpleNamespace(get_test_reruns=lambda test: 2),
    )
    outcomes = []
    for n in range(3):
        ledger.pytest_testnodedown(node=None, error="Not properly terminated")
        report = SimpleNamespace(failed=True, outcome="failed")
        ledger.pytest_handlecrashitem(crashitem=f"test_probes.py::test_{n}", report=report, sched=sched)
        outcomes.append(report.outcome)
    assert outcomes == ["rerun", "rerun", "failed"]


@pytest.mark.feature("test-timeout-reported-by-name")
@pytest.mark.parametrize(
    ("ends", "counts"),
    [
        (["timeout"], {"timeouts": 1}),
        (["crash"], {"crashes": 1}),
        (["timeout", "crash", "timeout"], {"crashes": 1, "timeouts": 2}),
    ],
)
def test_a_timeout_is_counted_apart_from_a_crash(tmp_path: Path, ends: list[str], counts: dict[str, int]) -> None:
    nodeid = "test_probes.py::test_slow"
    texts = {
        "timeout": f"Timeout: {nodeid} ran past its 60 second limit",
        "crash": f"worker 'gw0' crashed while running '{nodeid}'",
    }
    path = tmp_path / "flakes.jsonl"
    ledger = FlakeLedger(path)
    sched = LoadScopeScheduling.__new__(LoadScopeScheduling)
    vars(sched)["config"] = SimpleNamespace(
        option=SimpleNamespace(maxworkerrestart=None, numprocesses=1),
        failures_db=SimpleNamespace(get_test_reruns=lambda test: 2),
    )
    for end in ends:
        report = pytest.TestReport(nodeid, ("test_probes.py", None, ""), {}, "failed", texts[end], "call")
        ledger.pytest_handlecrashitem(crashitem=nodeid, report=report, sched=sched)
        ledger.pytest_runtest_logreport(report)
    ledger.pytest_sessionfinish()
    [record] = [json.loads(line) for line in path.read_text().splitlines()]
    assert {name: record[name] for name in ("crashes", "timeouts") if name in record} == counts
    assert record["errors"] == [texts[end] for end in ends]
    assert record["attempts"] == len(ends)


class _Worker:
    def __init__(self, events):
        self.shutting_down = False
        self.events = events

    def send_runtest_some(self, indices):
        self.events.extend(("sent", index) for index in indices)

    def shutdown(self):
        self.shutting_down = True


class _Recorder:
    def __init__(self, events):
        self.events = events

    @pytest.hookimpl
    def pytest_handlecrashitem(self, crashitem, report, sched):
        self.events.append(("recorded", crashitem))


def test_a_crashed_test_reaches_another_worker_only_after_its_crash_is_recorded(tmp_path: Path) -> None:
    crashing, sibling = "test_probes.py::test_crashes_always", "test_probes.py::test_sibling"
    events = []
    crashed, alive = _Worker(events), _Worker(events)
    sched = RefillingLoadGroupScheduling.__new__(RefillingLoadGroupScheduling)
    sched.config = SimpleNamespace(
        option=SimpleNamespace(maxworkerrestart="2"),
        failures_db=SimpleNamespace(get_test_reruns=lambda test: 2),
    )
    sched.log = lambda *args: None
    sched.workqueue = OrderedDict()
    sched.registered_collections = {crashed: [crashing, sibling], alive: [crashing, sibling]}
    sched.assigned_work = {crashed: {crashing: {crashing: False}}, alive: {sibling: {sibling: True}}}
    hooks = pluggy.PluginManager("pytest")
    hooks.add_hookspecs(xdist.newhooks)
    hooks.register(_Recorder(events))
    hooks.register(FlakeLedger(tmp_path / "flakes.jsonl"))
    assert sched.remove_node(crashed) == crashing
    assert events == []
    report = SimpleNamespace(failed=True, outcome="failed")
    hooks.hook.pytest_handlecrashitem(crashitem=crashing, report=report, sched=sched)
    assert events == [("recorded", crashing), ("sent", 0)]
    assert report.outcome == "rerun"


def test_a_crashed_test_skips_a_replacement_worker_that_has_not_collected(tmp_path: Path) -> None:
    crashing, sibling = "test_probes.py::test_crashes_always", "test_probes.py::test_sibling"
    events = []
    crashed, alive, joining = _Worker(events), _Worker(events), _Worker(events)
    sched = RefillingLoadGroupScheduling.__new__(RefillingLoadGroupScheduling)
    sched.config = SimpleNamespace(
        option=SimpleNamespace(maxworkerrestart="2"),
        failures_db=SimpleNamespace(get_test_reruns=lambda test: 2),
    )
    sched.log = lambda *args: None
    sched.workqueue = OrderedDict()
    sched.registered_collections = {crashed: [crashing, sibling], alive: [crashing, sibling]}
    sched.assigned_work = {crashed: {crashing: {crashing: False}}, joining: {}, alive: {sibling: {sibling: True}}}
    assert sched.remove_node(crashed) == crashing
    report = SimpleNamespace(failed=True, outcome="failed")
    FlakeLedger(tmp_path / "flakes.jsonl").pytest_handlecrashitem(crashitem=crashing, report=report, sched=sched)
    assert events == [("sent", 0)]
    assert not sched.workqueue
    sched.numnodes, sched.collection = 2, [crashing, sibling]
    sched.workqueue[sibling] = {sibling: False}
    sched.schedule()
    assert events == [("sent", 0), ("sent", 1)]
    assert not joining.shutting_down


def _owned_scheduler(tmp_path, collections):
    (tmp_path / ".test_durations").write_text(json.dumps({"t.py::slow": 9.0}))
    stash = pytest.Stash()
    stash[WORKER_FILES] = {"gw0": ["t.py"]}
    session = SimpleNamespace(testscollected=0)
    sched = RefillingLoadGroupScheduling.__new__(RefillingLoadGroupScheduling)
    sched.config = SimpleNamespace(
        stash=stash,
        rootpath=tmp_path,
        option=SimpleNamespace(loadscopereorder=True),
        pluginmanager=SimpleNamespace(getplugin=lambda name: SimpleNamespace(_session=session)),
    )
    sched.log = lambda *args: None
    sched.numnodes = len(collections)
    sched.collection = None
    sched.workqueue = OrderedDict()
    sched.registered_collections = {}
    sched.assigned_work = {worker: {} for worker in collections}
    for worker, collection in collections.items():
        sched.add_node_collection(worker, collection)
    return sched, session


def test_workers_with_different_owned_collections_run_only_what_they_collected(tmp_path):
    one, two = [], []
    first, second = _Worker(one), _Worker(two)
    collections = {first: ["t.py::a", "t.py::slow"], second: ["u.py::b", "u.py::c", "t.py::slow"]}
    sched, session = _owned_scheduler(tmp_path, collections)
    sched.schedule()
    assert session.testscollected == 4
    assert sched.collection[0] == "t.py::slow"
    sent = {
        worker: [collections[worker][index] for _, index in events] for worker, events in ((first, one), (second, two))
    }
    assert sent == {first: ["t.py::slow", "t.py::a"], second: ["u.py::b", "u.py::c"]}
    assert not sched.workqueue


def test_a_worker_with_nothing_left_it_collected_is_shut_down(tmp_path):
    busy, idle = _Worker([]), _Worker([])
    sched, _ = _owned_scheduler(tmp_path, {busy: [f"t.py::{n}" for n in range(6)], idle: ["u.py::only"]})
    sched.schedule()
    assert idle.events == [("sent", 0)]
    assert idle.shutting_down
    assert not busy.shutting_down
    assert list(sched.workqueue) == [f"t.py::{n}" for n in range(2, 6)]


def test_a_replacement_worker_collecting_the_whole_shard_is_registered_and_fed(tmp_path):
    events = []
    first, joining = _Worker([]), _Worker(events)
    sched, _ = _owned_scheduler(tmp_path, {first: ["t.py::a"]})
    sched.schedule()
    sched.workqueue["u.py::b"] = {"u.py::b": False}
    sched.assigned_work[joining] = {}
    sched.add_node_collection(joining, ["t.py::a", "u.py::b"])
    sched.schedule()
    assert events == [("sent", 1)]
    assert first.shutting_down


def test_a_worker_crash_without_reruns_stays_red_and_is_not_run_again(tmp_path):
    result, records = _run_crash(tmp_path, "test_crashes_once", reruns="0")
    assert result.returncode == 1, result.stdout + result.stderr
    assert (tmp_path / "crashed-once").read_text() == "1"
    [record] = records
    assert record["outcome"] == "failed"
    assert record["crashes"] == 1
    assert record["attempts"] == 1


def test_a_run_without_retries_writes_no_ledger(tmp_path):
    result, records = _run(tmp_path, "test_passes")
    assert result.returncode == 0, result.stdout + result.stderr
    assert records == []
    assert not (tmp_path / "flakes.jsonl").exists()


def test_unit_shards_retry_on_the_command_line_and_upload_the_ledger() -> None:
    workflow = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    for scope in (workflow, workflow["jobs"]["unit"]):
        assert "reruns" not in str(scope.get("env", {}))
    steps = workflow["jobs"]["unit"]["steps"]
    names = [step.get("name") for step in steps]
    run = steps[names.index("Run tests")]
    assert "-p tests.flake_ledger --reruns 2 " in run["run"]
    assert "reruns" not in run["env"]["PYTEST_ADDOPTS"]
    assert run["env"]["CI_FLAKES"] == "${{ github.workspace }}/flakes.jsonl"
    record = steps[names.index("Record flaky tests")]
    upload = steps[names.index("Upload the flake report")]
    assert record["if"] == upload["if"] == "${{ !cancelled() }}"
    assert names.index("Run tests") < names.index("Record flaky tests") < names.index("Upload the flake report")
    assert upload["with"]["name"] == "flakes-${{ matrix.python-version }}-${{ matrix.shard }}"
    assert upload["with"]["path"] == "flakes.jsonl"
    assert upload["with"]["if-no-files-found"] == "error"


@pytest.mark.feature("test-timeout-reported-by-name")
@pytest.mark.parametrize("job", ["unit"])
def test_every_absorbed_flake_raises_a_warning_on_the_run(tmp_path: Path, job: str) -> None:
    steps = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"][job]["steps"]
    record = next(step for step in steps if step.get("name") == "Record flaky tests")
    lines = [
        {"test": "tests/test_a.py::test_once", "run": "7", "attempts": 2, "outcome": "flaky", "errors": ["E"]},
        {"test": "tests/test_b.py::test_always", "run": "7", "attempts": 3, "outcome": "failed", "errors": ["E"] * 3},
        {"test": "tests/test_c.py::test_crash", "run": "7", "attempts": 3, "outcome": "failed", "crashes": 2},
        {"test": "tests/test_d.py::test_slow", "run": "7", "attempts": 2, "outcome": "failed", "timeouts": 2},
    ]
    (tmp_path / "flakes.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    summary = tmp_path / "summary.md"
    result = subprocess.run(
        ["bash", "-e", "-c", record["run"]],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GITHUB_STEP_SUMMARY": str(summary)},
    )
    assert result.returncode == 0, result.stderr
    warnings = [line for line in result.stdout.splitlines() if line.startswith("::warning")]
    assert warnings == [
        "::warning title=Flaky test::tests/test_a.py::test_once passed on attempt 2 in run 7",
        "::warning title=Worker crash::tests/test_c.py::test_crash crashed its worker 2 time(s) in run 7",
        "::warning title=Test timeout::tests/test_d.py::test_slow ran past its time limit 2 time(s) in run 7",
    ]
    assert summary.read_text().splitlines() == [
        "Tests retried in place: 4",
        "flaky after 2 attempts: tests/test_a.py::test_once",
        "failed after 3 attempts: tests/test_b.py::test_always",
        "failed after 3 attempts: tests/test_c.py::test_crash",
        "failed after 2 attempts: tests/test_d.py::test_slow",
    ]


@pytest.mark.feature("changed-tests-run-without-reruns")
@pytest.mark.parametrize("workers", ["0", "2"])
def test_changed_failures_run_once_beside_untouched_flakes(tmp_path: Path, workers: str) -> None:
    probes = """
from pathlib import Path
import pytest

@pytest.mark.xdist_group("expected")
@pytest.mark.parametrize("value", [1, 2])
@pytest.mark.flaky(reruns=1)
def test_changed(value):
    assert False

class TestChanged:
    def test_method(self):
        assert False

def test_untouched():
    path = Path("retried")
    if not path.exists():
        path.touch()
        assert False
"""
    result, records = _run(
        tmp_path,
        workers=workers,
        probes=probes,
        extra=("--dist", "loadgroup"),
        changed=("test_probes.py::test_changed", "test_probes.py::TestChanged::test_method"),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    failed = [record for record in records if record["outcome"] == "failed"]
    assert len(failed) == 3, records
    assert all(record["attempts"] == 1 for record in failed), records
    [flaky] = [record for record in records if record["outcome"] == "flaky"]
    assert flaky["test"] == "test_probes.py::test_untouched"
    assert flaky["attempts"] == 2


@pytest.mark.feature("changed-tests-run-without-reruns")
def test_changed_worker_crash_fails_after_one_attempt(tmp_path: Path) -> None:
    result, records = _run_crash(
        tmp_path,
        "test_crashes_once",
        changed=("test_probes.py::test_crashes_once",),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert (tmp_path / "crashed-once").read_text() == "1"
    [record] = records
    assert record["outcome"] == "failed"
    assert record["attempts"] == record["crashes"] == 1


_TIMEOUTS = """
import os
import time
from pathlib import Path

import pytest


def _note(text):
    with Path("order.txt").open("a") as stream:
        stream.write(text + "\\n")


def _runs(name):
    marker = Path(name)
    runs = int(marker.read_text()) + 1 if marker.exists() else 1
    marker.write_text(str(runs))
    return runs


def test_slow_once():
    _note("start slow")
    if _runs("slow-once") == 1:
        time.sleep(30)
    _note("end slow")


def test_slow_always():
    _runs("slow-always")
    time.sleep(30)


def test_slow_then_wrong():
    if _runs("slow-then-wrong") == 1:
        time.sleep(30)
    assert False, "wrong result at the end"


def test_slow_then_crash():
    if _runs("slow-then-crash") == 1:
        time.sleep(30)
    os._exit(1)


def test_crashes():
    _runs("crashes")
    os._exit(1)


def test_changed_fails():
    _runs("changed-fails")
    assert False, "ordinary wrong result"


@pytest.mark.parametrize("n", range(8))
def test_sibling(n):
    time.sleep(0.5)
    _note("end sibling")


@pytest.mark.parametrize("n", range(20))
def test_crowd(n):
    time.sleep(0.5)
    _note("end crowd")


def test_fast():
    pass
"""


def _run_timeout(
    tmp_path: Path,
    *select: str,
    changed: tuple[str, ...] = (),
    workers: str = "2",
    extra: tuple[str, ...] = ("--reruns", "2"),
) -> tuple[subprocess.CompletedProcess[str], list[dict]]:
    (tmp_path / "test_probes.py").write_text(_TIMEOUTS)
    ledger = tmp_path / "flakes.jsonl"
    changed_path = tmp_path / "changed.json"
    changed_path.write_text(json.dumps([f"test_probes.py::{name}" for name in changed]))
    plugins = ("xdist", "rerunfailures", "pytest_timeout", "tests.flake_ledger", "tests.ci_leg_evidence")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COV_CORE_", "COVERAGE_", "PYTEST_", "CI_LEG_"))
    }
    env.update(
        PYTHONPATH=str(_ROOT),
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        CI_FLAKES=str(ledger),
        CI_CHANGED_TESTS=str(changed_path),
        CI_LEG_EVIDENCE=str(tmp_path / "evidence"),
        GITHUB_RUN_ID="4242",
        GITHUB_RUN_ATTEMPT="1",
    )
    command = [sys.executable, "-m", "pytest", *(f"test_probes.py::{name}" for name in select)]
    command += [part for plugin in plugins for part in ("-p", plugin)]
    command += ["-p", "no:cacheprovider", "-n", workers, "--dist", "loadgroup"]
    command += ["--timeout", "3", "--timeout-method", "thread", "-q", *extra]
    try:
        result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=False, env=env, timeout=50)
    except subprocess.TimeoutExpired as hung:
        pytest.fail(f"probe pytest hung:\n{hung.stdout}\n{hung.stderr}")
    lines = ledger.read_text().splitlines() if ledger.exists() else []
    return result, [json.loads(line) for line in lines]


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
def test_a_timed_out_test_runs_once_more_when_the_other_tests_are_done_and_the_part_is_green(tmp_path: Path) -> None:
    result, records = _run_timeout(tmp_path, "test_slow_once", "test_sibling")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "9 passed" in result.stdout, result.stdout
    order = (tmp_path / "order.txt").read_text().split("\n")[:-1]
    assert order[-2:] == ["start slow", "end slow"], order
    assert order.count("end sibling") == 8 and order.count("start slow") == 2
    [record] = records
    assert record["test"] == "test_probes.py::test_slow_once"
    assert record["outcome"] == "flaky"
    assert record["attempts"] == 2
    assert record["timeouts"] == 1
    assert "crashes" not in record
    assert record["errors"] == ["Timeout: test_probes.py::test_slow_once ran past its 3 second limit"]


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
def test_a_timed_out_test_waits_while_the_worker_that_replaced_its_own_still_has_tests(tmp_path: Path) -> None:
    result, records = _run_timeout(tmp_path, "test_slow_once", "test_crowd")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "21 passed" in result.stdout, result.stdout
    order = (tmp_path / "order.txt").read_text().split("\n")[:-1]
    assert order[-2:] == ["start slow", "end slow"], order
    assert order.count("end crowd") == 20 and order.count("start slow") == 2
    [record] = records
    assert (record["outcome"], record["attempts"], record["timeouts"]) == ("flaky", 2, 1)


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
def test_the_run_at_the_end_is_measured_like_every_other_run(tmp_path: Path) -> None:
    import coverage

    extra = ("--reruns", "2", "-p", "tests.cpu_record", "--cpu-path", "cpu.jsonl")
    extra += ("-p", "pytest_cov", "--cov=.", "--cov-context=test")
    result, _ = _run_timeout(tmp_path, "test_slow_once", "test_fast", extra=extra)
    assert result.returncode == 0, result.stdout + result.stderr
    rows = [json.loads(line) for line in (tmp_path / "cpu.jsonl").read_text().splitlines()]
    assert [row["limit"] for row in rows if row["nodeid"] == "test_probes.py::test_slow_once"] == [3.0]
    data = coverage.CoverageData(str(tmp_path / ".coverage"))
    data.read()
    assert "test_probes.py::test_slow_once|run" in data.measured_contexts()


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
def test_a_timed_out_test_that_times_out_again_stays_red(tmp_path: Path) -> None:
    result, records = _run_timeout(tmp_path, "test_slow_always", "test_fast")
    assert result.returncode == 1, result.stdout + result.stderr
    assert (tmp_path / "slow-always").read_text() == "2"
    [record] = records
    assert record["test"] == "test_probes.py::test_slow_always"
    assert record["outcome"] == "failed"
    assert record["attempts"] == 2
    assert record["timeouts"] == 2


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
@pytest.mark.parametrize(
    ("name", "counts"),
    [("slow-then-wrong", {"timeouts": 1}), ("slow-then-crash", {"timeouts": 1, "crashes": 1})],
)
def test_a_wrong_result_or_a_crash_in_the_run_at_the_end_stays_red_with_no_third_run(
    tmp_path: Path, name: str, counts: dict[str, int]
) -> None:
    test = f"test_{name.replace('-', '_')}"
    result, records = _run_timeout(tmp_path, test, "test_fast")
    assert result.returncode == 1, result.stdout + result.stderr
    assert (tmp_path / name).read_text() == "2"
    [record] = records
    assert record["test"] == f"test_probes.py::{test}"
    assert record["outcome"] == "failed"
    assert record["attempts"] == 2
    assert {key: record[key] for key in ("timeouts", "crashes") if key in record} == counts


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
def test_a_changed_tests_wrong_result_still_fails_after_one_attempt(tmp_path: Path) -> None:
    result, records = _run_timeout(tmp_path, "test_changed_fails", "test_fast", changed=("test_changed_fails",))
    assert result.returncode == 1, result.stdout + result.stderr
    assert (tmp_path / "changed-fails").read_text() == "1"
    [record] = records
    assert record["test"] == "test_probes.py::test_changed_fails"
    assert record["outcome"] == "failed"
    assert record["attempts"] == 1


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
@pytest.mark.parametrize(("test", "code", "outcome"), [("slow_once", 0, "flaky"), ("slow_then_wrong", 1, "failed")])
def test_a_changed_test_past_its_time_limit_gets_the_one_run_at_the_end_and_no_more(
    tmp_path: Path, test: str, code: int, outcome: str
) -> None:
    result, records = _run_timeout(tmp_path, f"test_{test}", "test_fast", changed=(f"test_{test}",))
    assert result.returncode == code, result.stdout + result.stderr
    assert (tmp_path / test.replace("_", "-")).read_text() == "2"
    [record] = records
    assert record["test"] == f"test_probes.py::test_{test}"
    assert record["outcome"] == outcome
    assert record["attempts"] == 2
    assert record["timeouts"] == 1


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
def test_a_part_that_stops_before_the_run_at_the_end_reports_the_timed_out_test_failed(tmp_path: Path) -> None:
    extra = ("--reruns", "2", "--max-worker-restart", "1")
    result, records = _run_timeout(tmp_path, "test_slow_once", "test_crashes", workers="1", extra=extra)
    assert result.returncode == 1, result.stdout + result.stderr
    assert (tmp_path / "crashes").read_text() == (tmp_path / "slow-once").read_text() == "1"
    assert "FAILED test_probes.py::test_slow_once - Timeout" in result.stdout
    assert "got no run at the end of its part" in result.stdout
    record = next(record for record in records if record["test"] == "test_probes.py::test_slow_once")
    assert record["outcome"] == "failed"
    assert record["attempts"] == 1
    assert record["timeouts"] == 1


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
def test_a_run_that_asks_for_no_retry_in_place_ends_a_timed_out_test_after_one_attempt(tmp_path: Path) -> None:
    result, records = _run_timeout(tmp_path, "test_slow_once", "test_fast", extra=())
    assert result.returncode == 1, result.stdout + result.stderr
    assert (tmp_path / "slow-once").read_text() == "1"
    [record] = records
    assert record["test"] == "test_probes.py::test_slow_once"
    assert record["outcome"] == "failed"
    assert record["attempts"] == 1
    assert record["timeouts"] == 1


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
def test_a_crash_of_the_test_before_a_held_back_one_names_the_test_that_ran(tmp_path: Path) -> None:
    slow, mate, late = "t.py::slow@g", "t.py::mate@g", "u.py::late"
    worker = _Worker([])
    sched: Any = RefillingLoadGroupScheduling.__new__(RefillingLoadGroupScheduling)
    sched.log = lambda *args: None
    sched.workqueue = OrderedDict()
    sched.registered_collections = {worker: [slow, mate, late]}
    sched.assigned_work = {worker: {"g": {mate: True}, late: {late: False}}}
    sched.hold_back(slow)
    sched.release()
    assert worker.events == [("sent", 0)] and worker.shutting_down
    assert sched.remove_node(worker) == late


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
def test_a_replacement_that_collected_other_tests_ends_the_wait_for_the_held_back_one(tmp_path: Path) -> None:
    slow, other = "t.py::slow", "t.py::other"
    first, odd = _Worker([]), _Worker([])
    vars(first)["gateway"], vars(odd)["gateway"] = SimpleNamespace(id="gw0"), SimpleNamespace(id="gw1")
    sched: Any = RefillingLoadGroupScheduling.__new__(RefillingLoadGroupScheduling)
    sched.config = SimpleNamespace()
    sched.log = lambda *args: None
    sched.numnodes, sched.collection = 1, [slow, other]
    sched.workqueue = OrderedDict()
    sched.registered_collections = {first: [slow, other]}
    sched.assigned_work = {odd: {}}
    sched.hold_back(slow)
    assert not sched.tests_finished
    sched.add_node_collection(odd, [slow])
    assert odd not in sched.registered_collections
    assert not sched.held_back and sched.tests_finished


def _timed_out(sched: Any, ledger: FlakeLedger, worker: "_Worker", test: str) -> str:
    from scripts.ci_leg_evidence import drop_queued

    assert sched.remove_node(worker) == test
    drop_queued(sched, test)
    report = SimpleNamespace(failed=True, outcome="failed", longrepr=f"Timeout: {test} ran past its 60 second limit")
    ledger.pytest_handlecrashitem(crashitem=test, report=report, sched=sched)
    return report.outcome


@pytest.mark.feature("timeout-gets-one-more-run-at-the-end")
def test_a_held_back_test_waits_for_every_other_worker_and_goes_to_one_that_collected_it(tmp_path: Path) -> None:
    slow, mine, theirs = "t.py::slow", "t.py::mine", "u.py::theirs"
    owner, other, joining = _Worker([]), _Worker([]), _Worker([])
    marks = {}
    sched: Any = RefillingLoadGroupScheduling.__new__(RefillingLoadGroupScheduling)
    sched.config = SimpleNamespace(
        option=SimpleNamespace(maxworkerrestart="4", reruns=2),
        failures_db=SimpleNamespace(get_test_reruns=lambda test: 0, set_test_reruns=marks.__setitem__),
    )
    sched.log = lambda *args: None
    sched.numnodes, sched.collection = 2, [slow, mine, theirs]
    sched.workqueue = OrderedDict()
    sched.registered_collections = {owner: [slow, mine], other: [theirs]}
    sched.assigned_work = {owner: {slow: {slow: False}, mine: {mine: False}}, other: {theirs: {theirs: False}}}
    assert _timed_out(sched, FlakeLedger(tmp_path / "flakes.jsonl"), owner, slow) == "rerun"
    assert marks == {f"last run after a time limit: {slow}": 1}
    assert list(sched.workqueue) == [mine] and not sched.tests_finished
    assert other.shutting_down and other.events == []
    sched.assigned_work[joining] = {}
    sched.registered_collections[joining] = [slow, mine, theirs]
    sched.schedule()
    assert joining.events == [("sent", 1)] and not joining.shutting_down
    assert other.shutting_down and not sched.tests_finished
    sched.mark_test_complete(joining, 1)
    assert joining.events == [("sent", 1)] and not joining.shutting_down
    sched.mark_test_complete(other, 0)
    assert joining.events == [("sent", 1), ("sent", 0)] and joining.shutting_down
    assert not sched.held_back and sched.tests_finished

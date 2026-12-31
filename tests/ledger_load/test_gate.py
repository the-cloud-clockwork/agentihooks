import collections
import contextlib
import inspect
import io
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm_ledger import ledger_link
from scripts.swarm_ledger.repository.sqlite import DATABASE, SQLiteLedgerRepository
from tests.ledger_load import gate as ledger_load
from tests.ledger_load import paired


def test_p95_is_the_nearest_rank_sample():
    samples = [float(n) for n in range(1, 21)]
    assert ledger_load.p95(samples) == 19.0
    assert ledger_load.p95([0.5]) == 0.5


def test_writes_and_cpu_within_budget_pass():
    assert ledger_load.verdict([0.1] * 100, 100, ledger_load.CPU_CORES, []) == []


@pytest.mark.parametrize(
    "writes, cores, errors, problem",
    [
        ([0.1] * 94 + [ledger_load.WRITE_P95_S + 0.01] * 6, 0.2, [], "write p95"),
        ([0.1] * 100, ledger_load.CPU_CORES + 0.01, [], "server CPU"),
        ([0.1] * 100, 0.2, ["ci@ab0000-0001: timed out"], "requests failed"),
        ([], 0.2, [], "writes completed"),
        ([0.1] * 89, 0.2, [], "writes completed"),
    ],
)
def test_a_broken_budget_a_failed_request_or_a_shortfall_is_red(writes, cores, errors, problem):
    problems = ledger_load.verdict(writes, 100, cores, errors)
    assert any(problem in line for line in problems)


def test_cpu_is_judged_on_its_busiest_window_not_the_whole_run():
    calm = [(float(t), 0.2 * t) for t in range(60)]
    burst = [(60.0 + t, calm[-1][1] + 1.5 * (t + 1)) for t in range(ledger_load.CPU_WINDOW_S + 1)]
    assert ledger_load.busiest_window(calm) == pytest.approx(0.2)
    assert ledger_load.busiest_window(calm + burst) > ledger_load.CPU_CORES


def test_a_run_too_short_for_one_cpu_window_is_red():
    assert ledger_load.busiest_window([(0.0, 0.0), (1.0, 0.1)]) is None
    assert any("no 10s window" in line for line in ledger_load.verdict([0.1] * 100, 100, None, []))


def test_alerts_past_their_quiet_hour_left_open_after_the_load_are_named(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger_load, "TASKS", 20)
    monkeypatch.setattr(ledger_load, "LEDGER_BYTES", 0)
    at = ledger_load.ALERT_QUIET_MS * 10
    ledger_load.store(tmp_path, ledger_load.full_size(at))
    stale = ledger_load.unexpired(tmp_path, at)
    assert stale and all(alert_id.startswith("al-") for alert_id in stale)


def test_the_load_covers_every_sweep_of_the_watch_loop_more_than_once():
    from scripts.swarm_ledger import api_service

    interval = inspect.signature(api_service.upkeep).parameters["interval"].default
    period = api_service.BIN_SWEEP_EVERY * interval
    assert ledger_load.duration() >= ledger_load.SWEEPS * period + period / 2


def test_the_gate_refuses_to_run_outside_ci(monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(ledger_load, "run", lambda folder: ran.append(folder) or ([], 0.1))
    monkeypatch.setattr(ledger_load, "base_budgets", lambda revision: head_budgets())
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(SystemExit, match="CI only"):
        ledger_load.main(["--folder", str(tmp_path), "--base", "HEAD"])
    assert ran == []
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert ledger_load.main(["--folder", str(tmp_path), "--base", "HEAD"]) == 0
    assert ran == [tmp_path]


def head_budgets() -> dict:
    return {name: getattr(ledger_load, name) for name in ledger_load.BUDGETS}


def test_a_head_that_loosens_its_budgets_is_graded_by_the_base(monkeypatch):
    base = head_budgets()
    monkeypatch.setattr(ledger_load, "WRITE_P95_S", base["WRITE_P95_S"] * 10)
    monkeypatch.setattr(ledger_load, "CPU_CORES", base["CPU_CORES"] * 10)
    monkeypatch.setattr(ledger_load, "LEDGER_BYTES", base["LEDGER_BYTES"] // 10)
    assert ledger_load.graded(base) == base


def test_a_head_that_tightens_its_budgets_keeps_its_own(monkeypatch):
    base = head_budgets()
    tight = {"WRITE_P95_S": base["WRITE_P95_S"] / 2, "CPU_CORES": base["CPU_CORES"] / 2}
    tight["LEDGER_BYTES"] = base["LEDGER_BYTES"] * 2
    tight["MIN_WRITES"] = 1.0
    for name, value in tight.items():
        monkeypatch.setattr(ledger_load, name, value)
    assert ledger_load.graded(base) == {**base, **tight}


def test_every_load_shape_constant_a_head_could_loosen_is_graded_from_the_base(monkeypatch):
    base = head_budgets()
    loose = {"CPU_WINDOW_S": 600, "CLIENTS": 1, "LIVE_PEAK_WRITES_PER_MINUTE": 1, "HEADROOM": 0.1, "MIN_WRITES": 0}
    loose |= {"READS_PER_SECOND": 0.01, "SWEEPS": 0}
    for name, value in loose.items():
        monkeypatch.setattr(ledger_load, name, value)
    assert ledger_load.graded(base) == base


def test_the_base_budgets_are_read_from_the_commit_not_the_working_file(monkeypatch, tmp_path):
    gate = tmp_path / "tests" / "ledger_load" / "gate.py"
    gate.parent.mkdir(parents=True)
    committed = Path(ledger_load.__file__).read_text().replace("CPU_CORES = 1.0", "CPU_CORES = 0.25")
    gate.write_text(committed)
    git = ["git", "-C", str(tmp_path), "-c", "user.email=gate@example.com", "-c", "user.name=gate"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
    gate.write_text(committed.replace("CPU_CORES = 0.25", "CPU_CORES = 9.0"))
    monkeypatch.setattr(ledger_load, "__file__", str(gate))
    assert ledger_load.base_budgets("HEAD")["CPU_CORES"] == 0.25


def test_budgets_are_read_from_the_source_given_not_the_running_module():
    planted = {name: n + 0.5 for n, name in enumerate(ledger_load.BUDGETS)}
    source = "".join(f"{name} = {value}\n" for name, value in planted.items()) + "TIMEOUT_S = 99.0\n"
    assert ledger_load.budgets(source + picks_source(ledger_load.BUDGETS)) == planted


def test_a_base_without_the_gate_is_red():
    with pytest.raises(SystemExit, match="could not show the ledger load gate"):
        ledger_load.base_budgets("0" * 40)


def test_a_base_without_a_budget_is_red():
    with pytest.raises(SystemExit, match="LEDGER_BYTES"):
        ledger_load.budgets("WRITE_P95_S = 2.0\nCPU_CORES = 1.0\n" + picks_source(ledger_load.BUDGETS))


def picks_source(table: dict) -> str:
    picks = ", ".join(f"{name!r}: {pick.__name__}" for name, pick in table.items())
    return f"BUDGETS = {{{picks}}}\n"


def table_source(table: dict) -> str:
    return "".join(f"{name} = {getattr(ledger_load, name)!r}\n" for name in ledger_load.BUDGETS) + picks_source(table)


@pytest.mark.parametrize(
    "table", ["", "BUDGETS = None\n", "BUDGETS = {'WRITE_P95_S': lambda a, b: a}\n", "BUDGETS = {**{}}\n"]
)
def test_a_base_without_a_table_of_min_or_max_picks_is_red(table):
    values = "".join(f"{name} = {getattr(ledger_load, name)!r}\n" for name in ledger_load.BUDGETS)
    with pytest.raises(SystemExit, match="names no BUDGETS table"):
        ledger_load.budgets(values + table)


def test_a_head_that_drops_a_budget_the_base_grades_is_red(monkeypatch):
    table = dict(ledger_load.BUDGETS)
    monkeypatch.setattr(ledger_load, "BUDGETS", {name: pick for name, pick in table.items() if name != "WRITE_P95_S"})
    with pytest.raises(SystemExit, match="WRITE_P95_S"):
        ledger_load.budgets(table_source(table))


def test_a_head_that_flips_a_budget_pick_the_base_grades_is_red(monkeypatch):
    table = dict(ledger_load.BUDGETS)
    monkeypatch.setattr(ledger_load, "BUDGETS", {**table, "CPU_CORES": max})
    with pytest.raises(SystemExit, match="CPU_CORES"):
        ledger_load.budgets(table_source(table))


def test_a_head_keeping_the_base_table_is_graded_by_its_values():
    assert ledger_load.budgets(table_source(ledger_load.BUDGETS)) == head_budgets()


def test_the_base_budgets_come_from_the_committed_gate_at_that_revision():
    assert ledger_load.base_budgets("HEAD") == ledger_load.budgets(Path(ledger_load.__file__).read_text())


def test_the_gate_runs_on_the_stricter_of_base_and_head_budgets(monkeypatch, tmp_path):
    for name, value in head_budgets().items():
        monkeypatch.setattr(ledger_load, name, value)
    strict = {**head_budgets(), "WRITE_P95_S": 0.5, "CPU_CORES": 0.25, "LEDGER_BYTES": 10**8}
    revisions = []
    monkeypatch.setattr(ledger_load, "base_budgets", lambda revision: revisions.append(revision) or strict)
    monkeypatch.setattr(
        ledger_load, "run", lambda folder: ([] if head_budgets() == strict else ["head budgets graded"], 0.1)
    )
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert ledger_load.main(["--folder", str(tmp_path), "--base", "abc123"]) == 0
    assert revisions == ["abc123"]


BREACH = ledger_load.WRITE_P95_S + 0.5


def breach(p95: float) -> str:
    return f"{ledger_load.WRITE_BREACH} {p95:.3f}s exceeds {ledger_load.WRITE_P95_S}s"


def graded_main(monkeypatch, tmp_path, *outcomes) -> tuple[int, list[Path]]:
    calls = []

    def measure(folder):
        calls.append(folder)
        return outcomes[len(calls) - 1]

    monkeypatch.setattr(ledger_load, "run", measure)
    monkeypatch.setattr(ledger_load, "base_budgets", lambda revision: head_budgets())
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    return ledger_load.main(["--folder", str(tmp_path), "--base", "HEAD"]), calls


def test_a_lone_write_breach_repeats_once_on_a_fresh_ledger_and_the_better_measure_passes(
    monkeypatch, tmp_path, capsys
):
    code, calls = graded_main(monkeypatch, tmp_path, ([breach(BREACH)], BREACH), ([], 0.4))
    out = capsys.readouterr().out
    assert code == 0
    assert calls == [tmp_path, tmp_path / "repeat"]
    assert "::notice::write p95 alone broke its budget, so the gate repeated the measure once on a fresh ledger" in out
    assert "graded the repeat, which passes only when the better of the two is within budget" in out
    assert f"::notice::write p95 first {BREACH:.3f}s, repeat 0.400s, budget {ledger_load.WRITE_P95_S}s" in out


def test_a_write_breach_on_both_measures_is_red_and_reports_both_values(monkeypatch, tmp_path, capsys):
    code, calls = graded_main(monkeypatch, tmp_path, ([breach(BREACH)], BREACH), ([breach(3.0)], 3.0))
    out = capsys.readouterr().out
    assert code == 1
    assert calls == [tmp_path, tmp_path / "repeat"]
    assert f"write p95 first {BREACH:.3f}s, repeat 3.000s" in out
    assert f"::error::{breach(3.0)}" in out


def test_a_write_breach_beside_another_problem_is_red_without_a_repeat(monkeypatch, tmp_path, capsys):
    code, calls = graded_main(monkeypatch, tmp_path, ([breach(BREACH), "1 requests failed, first: x"], BREACH))
    out = capsys.readouterr().out
    assert code == 1
    assert calls == [tmp_path]
    assert "repeated the measure" not in out
    assert f"::error::{breach(BREACH)}" in out


def test_another_problem_alone_is_red_without_a_repeat(monkeypatch, tmp_path):
    code, calls = graded_main(monkeypatch, tmp_path, (["1 requests failed, first: x"], 0.3))
    assert code == 1
    assert calls == [tmp_path]


def test_a_repeat_with_no_writes_reports_it_and_stays_red(monkeypatch, tmp_path, capsys):
    shortfall = "0 writes completed of 100 expected"
    code, _ = graded_main(monkeypatch, tmp_path, ([breach(BREACH)], BREACH), ([shortfall], None))
    out = capsys.readouterr().out
    assert code == 1
    assert f"write p95 first {BREACH:.3f}s, repeat no writes" in out


def test_the_write_breach_problem_names_its_measured_p95():
    problems = ledger_load.verdict([0.1] * 94 + [BREACH] * 6, 100, 0.2, [])
    assert problems == ["write p95 2.500s exceeds 2.0s"]


def test_the_reported_write_p95_is_none_without_writes():
    assert ledger_load.p95_or_none([]) is None
    assert ledger_load.p95_or_none([0.3, 0.1, 0.2]) == 0.3


def test_a_run_returns_its_problems_and_its_measured_write_p95(monkeypatch, tmp_path):
    results = {"writes": [0.1] * 9 + [0.7], "reads": [0.05] * 10, "item_reads": [0.01] * 100, "errors": []}
    results["cpu"] = [(0.0, 0.0), (float(ledger_load.CPU_WINDOW_S), 1.0)]
    results["server_cpu"] = [(0.0, [0.0, 0.0]), (float(ledger_load.CPU_WINDOW_S), [1.0, 0.0])]
    results["resources"] = resource_samples()
    monkeypatch.setattr(ledger_load, "full_size", lambda at: {"tasks": []})
    monkeypatch.setattr(ledger_load, "store", lambda folder, doc: "token")
    monkeypatch.setattr(ledger_load, "free_port", lambda: 0)
    monkeypatch.setattr(ledger_load, "duration", lambda: 10.0)
    monkeypatch.setattr(ledger_load, "start_server", lambda folder, port, log, *args, **kwargs: SimpleNamespace(pid=1))
    monkeypatch.setattr(ledger_load, "stop_server", lambda server: None)
    monkeypatch.setattr(ledger_load, "load", lambda write_port, read_port, token, pid, seconds: results)
    monkeypatch.setattr(ledger_load, "unexpired", lambda folder, at: [])
    assert ledger_load.run(tmp_path) == ([], 0.7)


def test_the_harness_loads_on_a_base_revision_that_has_no_api_service(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util
    import sys

    import scripts.swarm_ledger

    monkeypatch.delattr(scripts.swarm_ledger, "api_service", raising=False)
    monkeypatch.setitem(sys.modules, "scripts.swarm_ledger.api_service", None)
    spec = importlib.util.spec_from_file_location("base_load_gate", ledger_load.__file__)
    assert spec is not None and spec.loader is not None
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    assert harness.api_service is None


@pytest.mark.feature("ledger-load-server-resources")
@pytest.mark.parametrize("has_api_service", [True, False])
def test_a_run_writes_through_the_api_service_or_else_reads_and_writes_one_ledger_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, has_api_service: bool
) -> None:
    started: list[tuple[int, list[str] | None]] = []
    stopped: list[SimpleNamespace] = []
    loaded: list[tuple[int, int, list[int]]] = []
    ports = iter([8101, 8102])
    servers = 2 if has_api_service else 1
    results = {
        "writes": [0.1] * 9 + [0.7],
        "reads": [0.05] * 10,
        "item_reads": [0.01] * 100,
        "errors": [],
        "cpu": [(0.0, 0.0), (float(ledger_load.CPU_WINDOW_S), 1.0)],
        "server_cpu": [(0.0, [0.0] * servers), (float(ledger_load.CPU_WINDOW_S), [1.0] + [0.0] * (servers - 1))],
        "resources": resource_samples(),
    }

    def start(folder: Path, port: int, log: object, argv: list[str] | None = None, **kwargs: object) -> SimpleNamespace:
        started.append((port, argv))
        return SimpleNamespace(pid=len(started))

    def load(write_port: int, read_port: int, token: str, pids: list[int], seconds: float) -> dict:
        loaded.append((write_port, read_port, pids))
        return results

    if not has_api_service:
        monkeypatch.setattr(ledger_load, "api_service", None)
    monkeypatch.setattr(ledger_load, "full_size", lambda at: {"tasks": []})
    monkeypatch.setattr(ledger_load, "store", lambda folder, doc: "token")
    monkeypatch.setattr(ledger_load, "free_port", lambda: next(ports))
    monkeypatch.setattr(ledger_load, "duration", lambda: 10.0)
    monkeypatch.setattr(ledger_load, "start_server", start)
    monkeypatch.setattr(ledger_load, "stop_server", stopped.append)
    monkeypatch.setattr(ledger_load, "load", load)
    monkeypatch.setattr(ledger_load, "unexpired", lambda folder, at: [])
    assert ledger_load.run(tmp_path) == ([], 0.7)
    if has_api_service:
        writes = started[0][1]
        assert writes is not None and writes[-2:] == ["scripts.swarm_ledger.api_service", "--serve"]
        assert started[1] == (8102, None)
        assert loaded == [(8101, 8102, [1, 2])]
    else:
        assert started == [(8101, None)]
        assert loaded == [(8101, 8101, [1])]
    assert [server.pid for server in stopped] == list(range(len(started), 0, -1))


@pytest.mark.feature("ledger-load-server-resources")
@pytest.mark.parametrize(
    ("pids", "cpu", "resources", "cores"),
    [
        ([1], [2.0, 3.0, 4.0], (4, 80_000), 0.1),
        ([1, 2], [5.5, 16.5, 37.5], (10, 170_000), 2.1),
    ],
)
def test_the_sampler_sums_the_cpu_threads_and_rss_of_every_ledger_server_process(
    monkeypatch: pytest.MonkeyPatch,
    pids: list[int],
    cpu: list[float],
    resources: tuple[int, int],
    cores: float,
) -> None:
    clock = iter([0.0, 10.0, 20.0])
    values = {1: [2.0, 3.0, 4.0], 2: [3.5, 13.5, 33.5]}
    counters = {pid: iter(used) for pid, used in values.items()}
    slept: list[float] = []
    monkeypatch.setattr(ledger_load, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=slept.append))
    monkeypatch.setattr(ledger_load, "cpu_seconds", lambda pid: next(counters[pid]))
    monkeypatch.setattr(ledger_load, "server_resources", {1: (4, 80_000), 2: (6, 90_000)}.__getitem__)
    results: dict[str, list[Any]] = {"cpu": [], "server_cpu": [], "resources": [], "errors": []}
    ledger_load.sample_cpu(pids, 20.0, results)
    assert results == {
        "cpu": list(zip([0.0, 10.0, 20.0], cpu)),
        "server_cpu": [(at, [values[pid][n] for pid in pids]) for n, at in enumerate((0.0, 10.0, 20.0))],
        "resources": [(at, *resources) for at in (0.0, 10.0, 20.0)],
        "errors": [],
    }
    assert ledger_load.busiest_window(results["cpu"]) == pytest.approx(cores)
    assert slept == [1, 1]


SIDE_CPU_COUNTERS = {True: {1: [2.0, 3.23456, 4.0], 2: [3.5, 13.5, 33.5]}, False: {1: [1.0, 2.0, 3.0]}}


def measure_side(
    monkeypatch: pytest.MonkeyPatch, folder: Path, capsys: pytest.CaptureFixture[str], has_api_service: bool
) -> tuple[list[str], dict[str, Any]]:
    """Run one paired side through the real sampler on faked CPU counters: the ledger API service and the read only
    ledger server when the revision has the API service, else the one ledger server."""
    counters = {pid: iter(values) for pid, values in SIDE_CPU_COUNTERS[has_api_service].items()}
    clock = iter([0.0, 10.0, 20.0])
    started: list[int] = []

    def start(ledger: Path, port: int, log: object, *args: object, **kwargs: object) -> SimpleNamespace:
        started.append(port)
        return SimpleNamespace(pid=len(started))

    def load(write_port: int, read_port: int, token: str, pids: list[int], seconds: float) -> dict[str, list[Any]]:
        results: dict[str, list[Any]] = collections.defaultdict(
            list, writes=[0.1] * 10, reads=[0.05] * 10, item_reads=[0.01] * 100
        )
        ledger_load.sample_cpu(pids, 20.0, results)
        return results

    if not has_api_service:
        monkeypatch.setattr(ledger_load, "api_service", None)
    monkeypatch.setattr(ledger_load, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda seconds: None))
    monkeypatch.setattr(ledger_load, "cpu_seconds", lambda pid: next(counters[pid]))
    monkeypatch.setattr(ledger_load, "server_resources", lambda pid: (4, 80_000))
    monkeypatch.setattr(ledger_load, "full_size", lambda at: {"tasks": []})
    monkeypatch.setattr(ledger_load, "store", lambda folder, doc: "token")
    monkeypatch.setattr(ledger_load, "free_port", lambda: 0)
    monkeypatch.setattr(ledger_load, "duration", lambda: 10.0)
    monkeypatch.setattr(ledger_load, "start_server", start)
    monkeypatch.setattr(ledger_load, "stop_server", lambda server: None)
    monkeypatch.setattr(ledger_load, "load", load)
    monkeypatch.setattr(ledger_load, "unexpired", lambda folder, at: [])
    folder.mkdir()
    problems, _ = ledger_load.run(folder)
    measure = paired.paired_measure(capsys.readouterr().out)
    assert measure is not None
    return problems, measure


@pytest.mark.feature("ledger-load-paired-writer-cpu")
def test_a_head_with_two_servers_and_a_base_with_one_pair_the_busiest_cpu_window_of_the_writer_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, head = measure_side(monkeypatch, tmp_path / "head", capsys, has_api_service=True)
    _, base = measure_side(monkeypatch, tmp_path / "base", capsys, has_api_service=False)
    assert (head["busiest_cores"], base["busiest_cores"]) == (0.123, 0.1)
    assert paired.pair_ratios([(base, head)], "busiest_cores") == [pytest.approx(1.23)]


@pytest.mark.feature("ledger-load-paired-writer-cpu")
def test_the_read_only_server_cpu_is_reported_under_its_own_key_on_the_head_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, head = measure_side(monkeypatch, tmp_path / "head", capsys, has_api_service=True)
    _, base = measure_side(monkeypatch, tmp_path / "base", capsys, has_api_service=False)
    assert head.get("read_busiest_cores") == 2.0
    assert "read_busiest_cores" not in base


@pytest.mark.feature("ledger-load-paired-writer-cpu")
def test_the_cpu_budget_still_holds_every_server_process_of_the_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    problems, _ = measure_side(monkeypatch, tmp_path / "head", capsys, has_api_service=True)
    budget = f"read server CPU held 2.00 cores over {ledger_load.CPU_WINDOW_S}s, budget {ledger_load.READ_CPU_CORES}"
    assert budget in problems


@pytest.mark.feature("ledger-load-process-cpu-budgets")
@pytest.mark.parametrize(
    ("writer", "reader", "has_api_service", "problem"),
    [
        (0.09, 0.95, True, None),
        (1.0, 1.0, True, None),
        (1.0001, 0.0, True, "server CPU"),
        (0.0, 1.0001, True, "read server CPU"),
        (0.09, 1.239, True, "read server CPU"),
        (0.09, 0.0, False, None),
    ],
)
def test_each_server_has_its_own_unrounded_cpu_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    writer: float,
    reader: float,
    has_api_service: bool,
    problem: str | None,
) -> None:
    counters = {1: [0.0, writer * 10, writer * 20]}
    if has_api_service:
        counters[2] = [0.0, reader * 10, reader * 20]
    monkeypatch.setitem(SIDE_CPU_COUNTERS, has_api_service, counters)
    monkeypatch.setattr(ledger_load, "resource_verdict", lambda samples: [])
    problems, measure = measure_side(monkeypatch, tmp_path / "side", capsys, has_api_service)
    if problem is None:
        assert problems == []
    else:
        assert len(problems) == 1
        assert problem in problems[0]
    assert measure["busiest_cores"] == round(writer, 3)
    assert measure["budget"]["read_cores"] == 1.0
    if has_api_service:
        assert measure["read_busiest_cores"] == round(reader, 3)
    else:
        assert "read_busiest_cores" not in measure


@pytest.mark.feature("ledger-load-process-cpu-budgets")
def test_a_legacy_base_supplies_the_fixed_reader_cpu_budget() -> None:
    source = Path(ledger_load.__file__).read_text()
    source = "\n".join(line for line in source.splitlines() if not line.startswith("READ_CPU_CORES ="))
    assert ledger_load.budgets(source)["READ_CPU_CORES"] == 1.0


@pytest.mark.feature("ledger-load-process-cpu-budgets")
@pytest.mark.parametrize(("head", "base", "expected"), [(2.0, 0.75, 0.75), (0.5, 1.0, 0.5)])
def test_reader_cpu_uses_the_stricter_budget(
    monkeypatch: pytest.MonkeyPatch, head: float, base: float, expected: float
) -> None:
    source = Path(ledger_load.__file__).read_text()
    monkeypatch.setattr(ledger_load, "READ_CPU_CORES", head, raising=False)
    base_budgets = {**ledger_load.budgets(source), "READ_CPU_CORES": base}
    assert ledger_load.graded(base_budgets)["READ_CPU_CORES"] == expected


@pytest.mark.feature("ledger-load-paired-read-cpu")
def test_a_paired_gate_leaves_only_the_read_server_cpu_to_the_paired_grade(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ledger_load, "PAIRED_READ", False)
    over = ledger_load.READ_CPU_CORES + 1
    seen: list[bool] = []

    def run(folder: Path) -> tuple[list[str], float]:
        seen.append(ledger_load.PAIRED_READ)
        return getattr(ledger_load, "verdict")([0.1] * 100, 100, 0.09, [], read_cores=over, servers=2), 0.1

    monkeypatch.setattr(ledger_load, "run", run)
    monkeypatch.setattr(ledger_load, "base_budgets", lambda revision: head_budgets())
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert ledger_load.main(["--folder", str(tmp_path), "--base", "HEAD", "--paired"]) == 0
    writer = getattr(ledger_load, "verdict")(
        [0.1] * 100, 100, ledger_load.CPU_CORES + 1, [], read_cores=over, servers=2
    )
    assert len(writer) == 1 and writer[0].startswith("server CPU held")
    assert ledger_load.main(["--folder", str(tmp_path), "--base", "HEAD"]) == 1
    assert seen == [True, False]


@pytest.mark.feature("ledger-load-process-cpu-budgets")
def test_paired_cpu_verdict_requires_a_reader_window() -> None:
    problems = getattr(ledger_load, "verdict")([0.1] * 100, 100, 0.09, [], read_cores=None, servers=2)
    assert problems == [f"no {ledger_load.CPU_WINDOW_S}s window of read server CPU was sampled"]


@pytest.mark.feature("ledger-load-process-cpu-budgets")
def test_process_cpu_grading_preserves_request_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sample = ledger_load.sample_cpu

    def failed_load(pids: list[int], deadline: float, results: dict[str, list[Any]]) -> None:
        sample(pids, deadline, results)
        results["errors"].append("load request failed")

    monkeypatch.setitem(SIDE_CPU_COUNTERS, True, {1: [0.0, 1.0, 2.0], 2: [0.0, 2.0, 4.0]})
    monkeypatch.setattr(ledger_load, "sample_cpu", failed_load)
    monkeypatch.setattr(ledger_load, "resource_verdict", lambda samples: [])
    problems, measure = measure_side(monkeypatch, tmp_path / "head", capsys, has_api_service=True)
    assert problems == ["1 requests failed, first: load request failed"]
    assert measure["errors"] == 1


@pytest.mark.feature("ledger-load-process-cpu-budgets")
def test_static_scan_preserves_test_tree_exclusions(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    patterns = (root / ".semgrepignore").read_text()
    assert not any(line.startswith("!") for line in patterns.splitlines())
    paths = subprocess.check_output(["git", "ls-files", "tests"], cwd=root, text=True).splitlines()
    assert "tests/ledger_load/gate.py" in paths
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text(patterns)
    ignored = subprocess.run(
        ["git", "check-ignore", "--no-index", "--stdin"],
        cwd=tmp_path,
        input="\n".join(paths) + "\n",
        text=True,
        capture_output=True,
        check=True,
    )
    assert set(ignored.stdout.splitlines()) == set(paths)


def test_a_base_without_the_api_service_times_its_sweeps_and_expiry_by_the_ledger_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ledger_load, "TASKS", 20)
    monkeypatch.setattr(ledger_load, "LEDGER_BYTES", 0)
    ledger_load.store(tmp_path, ledger_load.full_size(0))
    alerts = SimpleNamespace(expired=lambda alert, at: alert["id"].endswith("1"))
    base_server = SimpleNamespace(watch_ledgers=lambda interval=3.0: None, BIN_SWEEP_EVERY=4, ledger_alerts=alerts)
    monkeypatch.setattr(ledger_load, "api_service", None)
    monkeypatch.setattr(ledger_load, "ledger_server", base_server)
    assert ledger_load.duration() == (ledger_load.SWEEPS + 1) * 4 * 3.0
    stored = SQLiteLedgerRepository(tmp_path / DATABASE).export_document(ledger_load.SLUG)["alerts"]
    expired = [alert["id"] for alert in stored if alert["id"].endswith("1")]
    assert expired and ledger_load.unexpired(tmp_path, 0) == expired


def test_the_load_server_trusts_its_writer_but_refuses_an_unrelated_project(monkeypatch, tmp_path):
    import os
    import subprocess

    stranger = tmp_path / "stranger"
    stranger.mkdir()
    subprocess.run(["git", "init", "-q", str(stranger)], check=True)
    subprocess.run(
        ["git", "-C", str(stranger), "remote", "add", "origin", "https://github.com/stranger/project.git"],
        check=True,
    )
    (stranger / ".agentihooks" / "conditions").mkdir(parents=True)
    checkout = Path(ledger_load.__file__).resolve().parents[2]
    script = tmp_path / "trust_server.py"
    script.write_text(
        "import os, socket\n"
        "from hooks import config\n"
        "from hooks.context import profile_chain\n"
        "from hooks.filters.check import trusted_folder\n"
        "profile_chain.read_state = lambda: {}\n"
        "assert config.CONDITIONS_ENABLED\n"
        f"trusted_folder({str(checkout)!r})\n"
        "try:\n"
        f"    trusted_folder({str(stranger)!r})\n"
        "except ValueError as exc:\n"
        "    assert 'outside the operator' in str(exc)\n"
        "else:\n"
        "    raise AssertionError('unrelated writer was trusted')\n"
        "listener = socket.socket()\n"
        "listener.bind(('127.0.0.1', int(os.environ['LEDGER_PORT'])))\n"
        "listener.listen()\n"
        "while True:\n"
        "    connection, _ = listener.accept()\n"
        "    connection.close()\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(checkout))
    monkeypatch.setenv("CONDITIONS_ENABLED", "true")
    monkeypatch.setenv("CONDITIONS_TRUSTED_OWNERS", "")
    monkeypatch.setattr(ledger_load, "ledger_server", SimpleNamespace(__file__=str(script)))
    monkeypatch.setattr(ledger_load, "RELAYS", {})
    with (tmp_path / "server.log").open("w") as log:
        server = ledger_load.start_server(tmp_path, ledger_load.free_port(), log)
        ledger_load.stop_server(server)
    assert os.environ["CONDITIONS_TRUSTED_OWNERS"] == ""


@pytest.mark.parametrize("unwritable_log", [False, True])
def test_a_server_that_fails_at_startup_names_its_exit_status_and_stderr(monkeypatch, tmp_path, unwritable_log):
    script = tmp_path / "failing_server.py"
    script.write_text("import sys\nsys.stderr.write('ledger database is locked\\n')\nsys.exit(120)\n")
    monkeypatch.setattr(ledger_load, "ledger_server", SimpleNamespace(__file__=str(script)))
    log_path = Path("/dev/full") if unwritable_log else tmp_path / "server.log"
    with log_path.open("w") as log, pytest.raises(SystemExit) as exited:
        ledger_load.start_server(tmp_path, ledger_load.free_port(), log)
    assert "ledger server exited with 120 before listening" in str(exited.value)
    assert "ledger database is locked" in str(exited.value)
    if not unwritable_log:
        assert log_path.read_text() == "ledger database is locked\n"


def test_a_server_that_never_listens_names_its_stderr(monkeypatch, tmp_path):
    script = tmp_path / "silent_server.py"
    script.write_text(
        "import sys, time\nsys.stderr.write('waiting on the ledger lock\\n')\nsys.stderr.flush()\ntime.sleep(60)\n"
    )
    monkeypatch.setattr(ledger_load, "ledger_server", SimpleNamespace(__file__=str(script)))
    monkeypatch.setattr(ledger_load, "SERVER_WAIT_S", 2.0)
    monkeypatch.setattr(ledger_load, "RELAYS", {})
    with (tmp_path / "server.log").open("w") as log, pytest.raises(SystemExit) as exited:
        ledger_load.start_server(tmp_path, ledger_load.free_port(), log)
    assert "did not listen on port" in str(exited.value)
    assert "waiting on the ledger lock" in str(exited.value)
    assert not ledger_load.RELAYS


@pytest.mark.feature("load-gate-stops-started-servers")
@pytest.mark.parametrize(
    "failure",
    [
        SystemExit("ledger server exited with 1 before listening; its stderr:\nread server refused"),
        FileNotFoundError(2, "No such file or directory"),
    ],
    ids=["exits_before_listening", "cannot_spawn"],
)
def test_a_failed_read_server_start_stops_the_started_api_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: BaseException
) -> None:
    api = subprocess.Popen(["sleep", "60"])
    started: list[tuple[Path, int, object, dict[str, object]]] = []

    def start(folder: Path, port: int, log: object, **kwargs: object) -> subprocess.Popen[bytes]:
        started.append((folder, port, log, kwargs))
        if len(started) > 1:
            raise failure
        return api

    monkeypatch.setattr(ledger_load, "start_server", start)
    try:
        with (tmp_path / "server.log").open("w") as log, (tmp_path / "server-read.log").open("w") as read_log:
            with pytest.raises(type(failure)) as exited:
                ledger_load.start_servers(tmp_path, 8101, 8102, log, read_log)
            assert exited.value is failure
            assert started == [
                (
                    tmp_path,
                    8101,
                    log,
                    {
                        "argv": [sys.executable, "-m", "scripts.swarm_ledger.api_service", "--serve"],
                        "extra_env": {"LEDGER_API_HOST": "127.0.0.1", "LEDGER_API_PORT": "8101"},
                        "cwd": str(ledger_load.ROOT),
                    },
                ),
                (tmp_path, 8102, read_log, {}),
            ]
        assert api.poll() is not None
    finally:
        api.kill()
        api.wait()


def resource_samples(threads=0, memory=0):
    return [(float(n), 12 + threads * n, 100_000 + memory * n) for n in range(91)]


def test_stable_server_resources_and_initial_warmup_pass():
    samples = [(at, count, rss + (50_000 if at >= 10 else 0)) for at, count, rss in resource_samples()]
    assert ledger_load.resource_verdict(samples) == []


def test_continuing_thread_growth_is_red():
    problems = ledger_load.resource_verdict(resource_samples(threads=0.5))
    assert len(problems) == 1
    assert "server threads kept growing" in problems[0]


def test_continuing_memory_growth_is_red():
    problems = ledger_load.resource_verdict(resource_samples(memory=2048))
    assert len(problems) == 1
    assert "server RSS kept growing" in problems[0]


def test_a_temporary_resource_peak_that_recovers_passes():
    samples = [(at, count + (100 if 40 <= at <= 45 else 0), rss) for at, count, rss in resource_samples()]
    assert ledger_load.resource_verdict(samples) == []


def test_missing_or_short_resource_measurements_are_red():
    assert ledger_load.resource_verdict([]) == ["server resource sampling did not cover 60s after warmup"]
    assert ledger_load.resource_verdict(resource_samples()[:40]) == [
        "server resource sampling did not cover 60s after warmup"
    ]


def test_resource_limits_cannot_be_loosened_by_the_head(monkeypatch):
    base = head_budgets()
    for name, value in {
        "RESOURCE_WARMUP_S": 40,
        "RESOURCE_WINDOW_S": 10,
        "THREAD_GROWTH": 1000,
        "RSS_GROWTH_KIB": 1_000_000,
    }.items():
        monkeypatch.setattr(ledger_load, name, value)
    assert ledger_load.graded(base) == base


def test_the_gate_before_resource_sampling_uses_fixed_initial_resource_limits():
    source = Path(ledger_load.__file__).read_text()
    source = "\n".join(
        line
        for line in source.splitlines()
        if not line.startswith(("RESOURCE_WARMUP_S =", "RESOURCE_WINDOW_S =", "THREAD_GROWTH =", "RSS_GROWTH_KIB ="))
    )
    assert ledger_load.budgets(source) == head_budgets()


def test_a_partially_missing_resource_budget_is_red():
    source = Path(ledger_load.__file__).read_text().replace("THREAD_GROWTH = 8", "")
    with pytest.raises(SystemExit, match="THREAD_GROWTH"):
        ledger_load.budgets(source)


def test_some_open_alerts_are_past_their_quiet_hour_so_the_expiry_sweep_has_work():
    from scripts.swarm_ledger import api_service

    at = 10 * ledger_load.ALERT_QUIET_MS
    alerts = [ledger_load.alert(n, at) for n in range(ledger_load.ALERTS)]
    assert any(api_service.ledger_alerts.expired(alert, at) for alert in alerts)
    assert not all(api_service.ledger_alerts.expired(alert, at) for alert in alerts if alert["state"] == "open")


def test_the_generated_ledger_reaches_the_target_size(monkeypatch):
    monkeypatch.setattr(ledger_load, "TASKS", 40)
    target = ledger_load.size(ledger_load.document(1)) + 200_000
    monkeypatch.setattr(ledger_load, "LEDGER_BYTES", target)
    doc = ledger_load.full_size(1)
    assert len(doc["tasks"]) == 40
    assert target <= ledger_load.size(doc) < target + 40 * 100


def test_the_scale_and_budgets_hold_the_operator_order():
    assert ledger_load.TASKS >= 1000
    assert ledger_load.LEDGER_BYTES >= 5_000_000
    assert ledger_load.CLIENTS >= 10
    assert ledger_load.WRITE_P95_S <= 2.0
    assert ledger_load.CPU_CORES <= 1.0


def test_the_stored_ledger_exports_as_generated_with_a_token(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger_load, "TASKS", 20)
    monkeypatch.setattr(ledger_load, "LEDGER_BYTES", 0)
    doc = ledger_load.full_size(1)
    token = ledger_load.store(tmp_path, doc)
    exported = SQLiteLedgerRepository(tmp_path / DATABASE).export_document(ledger_load.SLUG)
    assert token
    assert len(exported["tasks"]) == 20
    assert exported["alerts"] == doc["alerts"]


def test_the_clients_together_write_headroom_times_the_live_peak_minute():
    per_minute = ledger_load.CLIENTS * 60 / ledger_load.write_every()
    assert per_minute == pytest.approx(ledger_load.LIVE_PEAK_WRITES_PER_MINUTE * ledger_load.HEADROOM)
    assert ledger_load.HEADROOM >= 2


def test_every_client_reads_one_single_resource_a_second_that_the_ledger_holds():
    doc = ledger_load.document(0)
    held = {f"{name}/{item['id']}" for name in ("tasks", "phases", "followups") for item in doc[name]}
    items = [ledger_load.single_items(n) for n in range(ledger_load.CLIENTS)]
    assert ledger_load.READS_PER_SECOND == 1.0
    assert items[1] == ["tasks/t100", "phases/p1", "followups/f-1"]
    assert all(set(paths) <= held for paths in items)


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Api:
    def mutate(self, slug, ops):
        return {}

    def request(self, slug, path):
        return {}


def test_a_client_stops_at_the_deadline_without_sleeping_toward_a_write_it_will_not_send(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(ledger_load, "time", clock)
    results = {"writes": [], "reads": [], "errors": []}
    deadline = 2.5 * ledger_load.write_every()
    ledger_load.client(Api(), Api(), "ci@ab0000-0000", "tasks/t0", 0.0, deadline, results)  # pyright: ignore[reportArgumentType]
    assert (len(results["writes"]), len(results["reads"]), results["errors"]) == (3, 3, [])
    assert clock.now <= deadline


def test_a_reader_stops_at_the_deadline_without_sleeping_toward_a_read_it_will_not_send(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(ledger_load, "time", clock)
    results = {"item_reads": [], "errors": []}
    ledger_load.reader(Api(), ledger_load.single_items(0), 0.0, 2.5, results)
    assert (len(results["item_reads"]), results["errors"]) == (3, [])
    assert clock.now <= 2.5


class EventStream:
    def __init__(self, clock, chunks):
        self.clock = clock
        self.chunks = iter(chunks)
        self.timeout = ledger_load.TIMEOUT_S
        self.fp = SimpleNamespace(raw=SimpleNamespace(_sock=self))
        self.closed = False

    def settimeout(self, seconds):
        self.timeout = seconds

    def read1(self, count):
        delay, chunk = next(self.chunks)
        self.clock.sleep(min(delay, self.timeout))
        if delay > self.timeout:
            raise TimeoutError("silent event stream")
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True


def test_the_event_stream_stops_at_the_window_end_without_waiting_for_the_next_heartbeat(monkeypatch):
    clock = Clock()
    stream = EventStream(clock, [(0.0, b"heartbeat"), (ledger_load.TIMEOUT_S, b"heartbeat")])
    monkeypatch.setattr(ledger_load, "time", clock)
    monkeypatch.setattr(ledger_load.urllib.request, "urlopen", lambda *args, **kwargs: stream)
    results = {"errors": []}
    ledger_load.watcher("http://localhost", {}, 2.5, results)
    assert clock.now == 2.5
    assert results["errors"] == []
    assert stream.closed


def test_a_silent_event_stream_inside_the_window_stays_red(monkeypatch):
    clock = Clock()
    stream = EventStream(clock, [(0.0, b"heartbeat"), (ledger_load.TIMEOUT_S + 1, b"heartbeat")])
    monkeypatch.setattr(ledger_load, "time", clock)
    monkeypatch.setattr(ledger_load.urllib.request, "urlopen", lambda *args, **kwargs: stream)
    results = {"errors": []}
    ledger_load.watcher("http://localhost", {}, ledger_load.TIMEOUT_S * 2, results)
    assert clock.now == ledger_load.TIMEOUT_S
    assert results["errors"] == ["event stream: TimeoutError: silent event stream"]
    assert stream.closed


def preflight_client(sent: list, refusal=None) -> type:
    class Api:
        def __init__(self, write_base: str, read_base: str, credentials: dict[str, str]) -> None:
            self.read = self

        def mutate(self, slug, operations):
            sent.append(operations[0]["op"])
            if refusal and operations[0]["op"] != "join":
                raise refusal()
            return {"data": {}}

        def request(self, slug, path):
            return {"data": {}}

    return Api


@pytest.mark.wall_clock
def test_a_refused_write_preflight_fails_the_gate_before_the_timed_window(monkeypatch):
    body = b'{"error": {"code": "invalid_operation", "message": "the thread is not on this ledger"}}'
    sent = []
    monkeypatch.setattr(
        ledger_load,
        "Front",
        preflight_client(sent, lambda: urllib.error.HTTPError("http://x", 400, "Bad Request", {}, io.BytesIO(body))),
    )
    monkeypatch.setattr(ledger_load.authority, "agent_token", lambda token, slug, name: "agent")
    began = time.monotonic()
    with pytest.raises(SystemExit, match=r"HTTP 400 Bad Request.*the thread is not on this ledger"):
        ledger_load.load(0, 0, "token", [os.getpid()], 15.0)
    assert time.monotonic() - began < 5
    assert sent == ["join"] * ledger_load.CLIENTS + ["add"]


def test_a_passing_write_preflight_keeps_the_timed_window(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = []
    monkeypatch.setattr(ledger_load, "Front", preflight_client(sent))
    monkeypatch.setattr(ledger_load.authority, "agent_token", lambda token, slug, name: "agent")
    monkeypatch.setattr(ledger_load, "watcher", lambda base, credentials, deadline, results: None)
    monkeypatch.setattr(ledger_load, "request_metrics", lambda port, token: {"writes": {"count": 2}})
    results = ledger_load.load(0, 0, "token", [os.getpid()], 1.5 * ledger_load.write_every() / ledger_load.CLIENTS)
    assert sent == ["join"] * ledger_load.CLIENTS + ["add"] * 3
    assert len(results["writes"]) == 2
    assert results["errors"] == []


def test_a_load_writer_reads_its_guard_revisions_from_the_ledger_server_and_posts_to_the_api_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, str]] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> contextlib.nullcontext[io.BytesIO]:
        sent.append((request.get_method(), request.full_url))
        return contextlib.nullcontext(io.BytesIO(b'{"revision": "r1", "data": {}}'))

    monkeypatch.setattr(ledger_link, "urlopen", urlopen)
    writer = ledger_load.Front("http://api", "http://ledger", {"X-Ledger-Agent": "ci@ab0000-0000"})
    writer.mutate(ledger_load.SLUG, [{"op": "join", "id": "j", "by": "ci@ab0000-0000", "role": "member"}])
    writer.read.request(ledger_load.SLUG, "tasks/t0")
    assert sent == [
        ("GET", "http://ledger/api/v1/ledgers/load-gate/members"),
        ("POST", "http://api/api/v1/ledgers/load-gate/operations"),
        ("GET", "http://ledger/api/v1/ledgers/load-gate/tasks/t0"),
    ]


@pytest.mark.feature("load-gate-failure-evidence")
@pytest.mark.parametrize(("method", "status"), [("GET", 404), ("POST", 404), ("POST", 403)])
def test_a_failed_join_names_its_server_and_status_without_retrying_or_exposing_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], method: str, status: int
) -> None:
    sent: list[str] = []
    body = b'{"error": {"code": "ledger_missing", "message": "private response value"}}'

    def urlopen(request: urllib.request.Request, timeout: float) -> contextlib.nullcontext[io.BytesIO]:
        sent.append(request.get_method())
        if request.get_method() == method:
            raise urllib.error.HTTPError(request.full_url, status, "Not available", Message(), io.BytesIO(body))
        return contextlib.nullcontext(io.BytesIO(b'{"revision": "r1", "data": {}}'))

    monkeypatch.setattr(ledger_link, "urlopen", urlopen)
    writer = ledger_load.Front(
        "http://api", "http://ledger", {"X-Ledger-Agent": "ci@ab0000-0000", "X-Ledger-Token": "private token"}
    )
    with pytest.raises(urllib.error.HTTPError) as failure:
        writer.mutate(ledger_load.SLUG, [{"op": "join", "id": "j", "by": "ci@ab0000-0000", "role": "member"}])
    assert failure.value.code == status
    assert failure.value.read() == body
    assert sent == (["GET"] if method == "GET" else ["GET", "POST"])
    address = (
        "http://ledger/api/v1/ledgers/load-gate/members"
        if method == "GET"
        else ("http://api/api/v1/ledgers/load-gate/operations")
    )
    assert capsys.readouterr().err == f"load request {method} {address} failed: HTTP {status}\n"


@pytest.mark.feature("load-gate-failure-evidence")
def test_a_failed_request_omits_query_values_from_its_diagnostic(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def urlopen(request: urllib.request.Request, timeout: float) -> None:
        raise urllib.error.HTTPError(request.full_url, 404, "private reason", Message(), io.BytesIO(b"private body"))

    monkeypatch.setattr(ledger_link, "urlopen", urlopen)
    writer = ledger_load.Front("http://api", "http://ledger", {})
    with pytest.raises(urllib.error.HTTPError):
        writer.request(ledger_load.SLUG, "tasks?cursor=private-query")
    assert capsys.readouterr().err == (
        "load request GET http://ledger/api/v1/ledgers/load-gate/tasks failed: HTTP 404\n"
    )


@pytest.mark.feature("load-gate-failure-evidence")
def test_the_ordinary_load_failure_keeps_only_the_small_server_logs() -> None:
    import yaml

    workflow = yaml.safe_load((ledger_load.ROOT / ".github/workflows/ledger-load.yml").read_text())
    uploads = [
        step for step in workflow["jobs"]["load"]["steps"] if step.get("with", {}).get("name") == "ledger-load-failure"
    ]
    assert len(uploads) == 1
    upload = uploads[0]
    assert upload["if"] == ("${{ failure() && !inputs.streams && !inputs.compare && steps.key.outputs.hit != 'true' }}")
    assert upload["uses"] == "./.github/actions/retry-upload"
    assert upload["with"]["path"].splitlines() == ["load-evidence/**/server.log", "load-evidence/**/server-read.log"]
    assert upload["with"]["retention-days"] == 7


@pytest.mark.feature("ledger-load-request-metrics")
def test_the_load_retains_request_steps_after_the_measured_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = []

    def opened(request: Any, timeout: float) -> Any:
        seen.append((request.full_url, timeout))
        return io.BytesIO(b'{"writes": {"count": 2, "publish_seconds": 0.06}}')

    monkeypatch.setattr(ledger_load.urllib.request, "urlopen", opened)
    assert ledger_load.request_metrics(1234, "test-token") == {"writes": {"count": 2, "publish_seconds": 0.06}}
    assert seen == [("http://127.0.0.1:1234/api/v1/metrics", ledger_load.TIMEOUT_S)]


@pytest.mark.feature("ledger-load-request-metrics")
@pytest.mark.parametrize("code", [404, 403, 500])
def test_request_metrics_supports_older_bases_without_hiding_other_failures(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    def opened(request: Any, timeout: float) -> Any:
        raise urllib.error.HTTPError(request.full_url, code, "probe failed", {}, None)

    monkeypatch.setattr(ledger_load.urllib.request, "urlopen", opened)
    if code == 404:
        assert ledger_load.request_metrics(1234, "test-token") == {}
    else:
        with pytest.raises(urllib.error.HTTPError) as error:
            ledger_load.request_metrics(1234, "test-token")
        assert error.value.code == code

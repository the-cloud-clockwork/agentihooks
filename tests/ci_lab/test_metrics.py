import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.ci_lab import capacity, contract, metrics
from scripts.ci_lab.capacity import Load
from scripts.ci_lab.delivery import CLASSES
from scripts.swarm import metrics_outbox
from tests.joined_server import joined

CONTRACT_NAMES = (
    "ci_lab_units_queued",
    "ci_lab_units_running",
    "ci_lab_slots_total",
    "ci_lab_slots_busy",
    "ci_lab_slots_wanted",
    "ci_lab_queue_wait_seconds",
    "ci_lab_unit_wait_seconds_total",
    "ci_lab_unit_waits_total",
    "ci_lab_unit_wait_seconds_bucket",
    "ci_lab_unit_duration_seconds",
    "ci_lab_unit_peak_memory_bytes",
    "ci_lab_job_memory_high_bytes",
    "ci_lab_job_memory_readings_total",
    "ci_lab_cache_hits_total",
    "ci_lab_cache_misses_total",
    "ci_lab_mirror_age_seconds",
    "ci_lab_node_mirror_age_seconds",
    "ci_lab_core_seconds_total",
    "ci_lab_heads_graded_total",
    "ci_lab_units_redelivered_total",
    "ci_lab_units_lost_total",
    "ci_lab_units_overdue",
    "ci_lab_oldest_unit_age_seconds",
    "ci_lab_workers_ready",
    "ci_lab_github_rate_remaining",
    "ci_lab_verdict_mismatch_total",
    "ci_lab_load_age_seconds",
)
COUNTERS = {
    "ci_lab_unit_wait_seconds_total",
    "ci_lab_unit_waits_total",
    "ci_lab_unit_wait_seconds_bucket",
    "ci_lab_job_memory_readings_total",
    "ci_lab_cache_hits_total",
    "ci_lab_cache_misses_total",
    "ci_lab_core_seconds_total",
    "ci_lab_heads_graded_total",
    "ci_lab_units_redelivered_total",
    "ci_lab_units_lost_total",
    "ci_lab_verdict_mismatch_total",
}
VALUE = r'"(?:[^"\\]|\\.)*"'
SAMPLE = re.compile(
    rf"^([a-z_]+)(\{{[a-z_]+={VALUE}(,[a-z_]+={VALUE})*\}})? ([+-]Inf|-?[0-9]+(\.[0-9]+)?(e[+-][0-9]+)?)$"
)


def test_the_contract_holds_exactly_the_architecture_names() -> None:
    assert tuple(metric.name for metric in metrics.CONTRACT) == CONTRACT_NAMES


def test_every_contract_metric_is_emitted() -> None:
    registry = metrics.Registry()
    empty = registry.render()
    for name in CONTRACT_NAMES:
        kind = "counter" if name in COUNTERS else "gauge"
        assert f"# TYPE {name} {kind}\n" in empty
        assert f"# HELP {name} " in empty
    assert not [line for line in empty.splitlines() if not line.startswith("#")]
    for metric in metrics.CONTRACT:
        labels = {label: "x" for label in metric.labels}
        if metric.kind == "counter":
            registry.inc(metric.name, 2.0, labels)
        else:
            registry.set(metric.name, 2.0, labels)
    samples = [line for line in registry.render().splitlines() if not line.startswith("#")]
    assert [line.split("{")[0].split(" ")[0] for line in samples] == list(CONTRACT_NAMES)
    assert all(line.endswith(" 2.0") for line in samples)


@pytest.mark.feature("lab-scheduler-metrics")
def test_every_sample_line_is_valid_exposition() -> None:
    registry = metrics.Registry()
    load = Load({"hotfix": (30.0,)}, {"hotfix": 1}, slots_total=1, slots_busy=1)
    metrics.observe_load(registry, load)
    registry.inc("ci_lab_heads_graded_total", 1, {"class": "pull_request", "conclusion": "success"})
    registry.inc("ci_lab_verdict_mismatch_total", 2, {"gate": 'tests "unit"\\x'})
    registry.inc("ci_lab_verdict_mismatch_total", 1, {"gate": "a\nb"})
    registry.set("ci_lab_mirror_age_seconds", float("-inf"))
    text = registry.render()
    assert text.endswith("\n")
    typed: set[str] = set()
    for line in text.splitlines():
        if line.startswith("# TYPE "):
            typed.add(line.split()[2])
        elif not line.startswith("#"):
            match = SAMPLE.match(line)
            assert match, line
            assert match.group(1) in typed, line
            float(match.group(4))
    assert 'ci_lab_queue_wait_seconds{class="hotfix"} +Inf' in text
    assert 'ci_lab_queue_wait_seconds{class="queue"} 0.0' in text
    assert 'ci_lab_verdict_mismatch_total{gate="tests \\"unit\\"\\\\x"} 2.0' in text
    assert 'ci_lab_verdict_mismatch_total{gate="a\\nb"} 1.0' in text
    assert "\nci_lab_mirror_age_seconds -Inf\n" in text


def test_observe_load_sets_queue_and_slot_gauges() -> None:
    registry = metrics.Registry()
    load = Load(
        pending={"pull_request": (10.0, 20.0)},
        running={"queue": 2},
        slots_total=5,
        slots_busy=2,
    )
    metrics.observe_load(registry, load)
    text = registry.render()
    for name in CLASSES:
        assert f'ci_lab_units_queued{{class="{name}"}}' in text
    assert 'ci_lab_units_queued{class="pull_request"} 2.0' in text
    assert 'ci_lab_units_running{class="queue"} 2.0' in text
    assert 'ci_lab_units_running{class="hotfix"} 0.0' in text
    assert 'ci_lab_units_queued{class="hotfix"} 0.0' in text
    assert 'ci_lab_queue_wait_seconds{class="pull_request"} 10.0' in text
    assert 'ci_lab_queue_wait_seconds{class="backfill"} 0.0' in text
    assert "\nci_lab_slots_total 5.0\n" in text
    assert "\nci_lab_slots_busy 2.0\n" in text


@pytest.mark.feature("lab-scheduler-metrics")
def test_observe_load_sets_the_slots_wanted_workers_ready_and_overdue_gauges() -> None:
    registry = metrics.Registry()
    load = Load(
        pending={"pull_request": (180.0,), "backfill": (240.0,), "promotion": (300.0,)},
        running={"queue": 1, "backfill": 1},
        slots_total=6,
        slots_busy=3,
        running_slots={"queue": 2, "backfill": 1},
        pending_slots={"pull_request": 3, "backfill": 4, "promotion": 5},
        workers_ready=2,
        overdue={"mutant": 1},
        oldest={"mutant": 700.0},
    )
    metrics.observe_load(registry, load)
    text = registry.render()
    assert "\nci_lab_slots_wanted 10.0\n" in text
    assert "\nci_lab_workers_ready 2.0\n" in text
    assert '\nci_lab_units_overdue{kind="mutant",middle="169",slow="317",limit="634"} 1.0\n' in text
    assert '\nci_lab_units_overdue{kind="static",middle="2",slow="135",limit="270"} 0.0\n' in text
    assert '\nci_lab_oldest_unit_age_seconds{kind="mutant",middle="169",slow="317",limit="634"} 700.0\n' in text
    assert '\nci_lab_oldest_unit_age_seconds{kind="static",middle="2",slow="135",limit="270"} 0.0\n' in text
    idle = metrics.Registry()
    metrics.observe_load(idle, Load({}, {}, slots_total=0, slots_busy=0))
    assert "\nci_lab_slots_wanted 0.0\n" in idle.render()
    assert "\nci_lab_workers_ready 0.0\n" in idle.render()
    assert '\nci_lab_units_overdue{kind="mutant",middle="169",slow="317",limit="634"} 0.0\n' in idle.render()


@pytest.mark.feature("lab-slot-admission")
def test_backfill_slots_never_raise_the_slots_wanted_gauge() -> None:
    registry = metrics.Registry()
    load = Load(
        pending={"backfill": (240.0,), "pull_request": (180.0,), "queue": (60.0,)},
        running={"backfill": 2, "promotion": 1},
        slots_total=4,
        slots_busy=3,
        running_slots={"backfill": 2, "promotion": 1},
        pending_slots={"backfill": 6, "pull_request": 1, "queue": 4},
    )
    metrics.observe_load(registry, load)
    assert "\nci_lab_slots_wanted 6.0\n" in registry.render()


@pytest.mark.feature("lab-scheduler-metrics")
def test_observe_unit_counts_core_seconds_its_duration_and_the_cache_lookups_its_report_carries() -> None:
    registry = metrics.Registry()
    lookups = {"git": {"hits": 2, "misses": 1}, "uv": {"hits": 0, "misses": 1}}
    metrics.observe_unit(registry, "queue", "test", 2, {"seconds": 30.0, "caches": lookups})
    metrics.observe_unit(registry, "queue", "static", 1, {"seconds": 4.5})
    metrics.observe_unit(registry, "hotfix", "test", 1, {"seconds": 10.0, "caches": {"git": {"hits": 1, "misses": 0}}})
    metrics.observe_unit(registry, "hotfix", "static", 3, {"error": "bwrap is not installed"})
    text = registry.render()
    assert 'ci_lab_core_seconds_total{class="queue"} 64.5' in text
    assert 'ci_lab_core_seconds_total{class="hotfix"} 10.0' in text
    assert 'ci_lab_unit_duration_seconds{kind="test"} 10.0' in text
    assert 'ci_lab_unit_duration_seconds{kind="static"} 4.5' in text
    assert 'ci_lab_cache_hits_total{cache="git"} 3.0' in text
    assert 'ci_lab_cache_misses_total{cache="git"} 1.0' in text
    assert 'ci_lab_cache_hits_total{cache="uv"} 0.0' in text
    assert 'ci_lab_cache_misses_total{cache="uv"} 1.0' in text
    assert 'cache="verdict"' not in text


@pytest.mark.feature("lab-full-pool-wait")
def test_the_queue_wait_gauge_predicts_a_full_pool_from_when_running_units_free_their_slots() -> None:
    registry = metrics.Registry()
    load = Load({"pull_request": (90.0,)}, {"pull_request": 2}, slots_total=2, slots_busy=2, frees_in=(400.0, 30.0))
    metrics.observe_load(registry, load)
    text = registry.render()
    assert 'ci_lab_queue_wait_seconds{class="pull_request"} 120.0' in text
    assert 'ci_lab_queue_wait_seconds{class="hotfix"} 0.0' in text


def test_counters_accumulate_and_gauges_replace() -> None:
    registry = metrics.Registry()
    registry.inc("ci_lab_units_lost_total")
    registry.inc("ci_lab_units_lost_total", 2)
    registry.inc("ci_lab_units_lost_total", 0)
    registry.set("ci_lab_workers_ready", 3)
    registry.set("ci_lab_workers_ready", 1)
    text = registry.render()
    assert "\nci_lab_units_lost_total 3.0\n" in text
    assert "\nci_lab_workers_ready 1.0\n" in text


@pytest.mark.parametrize(
    ("call", "name", "labels"),
    [
        ("set", "ci_lab_units_lost_total", None),
        ("inc", "ci_lab_workers_ready", None),
        ("set", "ci_lab_units_queued", None),
        ("set", "ci_lab_units_queued", {"class": "queue", "kind": "x"}),
        ("inc", "ci_lab_heads_graded_total", {"class": "queue"}),
    ],
)
def test_wrong_type_or_labels_are_refused(call: str, name: str, labels: dict[str, str] | None) -> None:
    registry = metrics.Registry()
    with pytest.raises(ValueError, match=name):
        getattr(registry, call)(name, 1.0, labels)


@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf")])
def test_a_negative_or_non_finite_counter_increment_is_refused(value: float) -> None:
    with pytest.raises(ValueError, match="non negative"):
        metrics.Registry().inc("ci_lab_units_lost_total", value)


def test_a_nan_gauge_is_refused() -> None:
    with pytest.raises(ValueError, match="ci_lab_workers_ready takes only a gauge value that is a number"):
        metrics.Registry().set("ci_lab_workers_ready", float("nan"))


def test_lab_tables_are_declared_for_the_outbox() -> None:
    assert metrics.UNITS.name == "lab_units"
    assert metrics.GRADES.name == "lab_grades"
    assert "CREATE TABLE IF NOT EXISTS swarm.lab_units" in metrics.UNITS.ddl()
    assert "CREATE TABLE IF NOT EXISTS swarm.lab_grades" in metrics.GRADES.ddl()


def unit(head: str = "a" * 40, key: str = "k1") -> metrics.UnitRecord:
    return metrics.UnitRecord(
        repo="org/repo",
        head=head,
        unit_key=key,
        kind="tests",
        priority="pull_request",
        worker="worker-0",
        conclusion="success",
        cached=True,
        seconds=12,
        wait_s=3,
        ts_ms=1_700_000_000_000,
    )


def grade() -> metrics.GradeRecord:
    return metrics.GradeRecord(
        repo="org/repo",
        head="b" * 40,
        base="c" * 40,
        priority="queue",
        conclusion="failure",
        units=7,
        cached_units=4,
        seconds=310,
        ts_ms=1_700_000_000_001,
    )


def test_unit_and_grade_rows_pass_the_outbox_schema() -> None:
    row = metrics.unit_row(unit())
    metrics.UNITS.check(row)
    assert row["class"] == "pull_request"
    assert row["cached"] == 1
    assert row["seconds"] == 12.0
    assert row["wait_s"] == 3.0
    assert row["ledger"] == "ci-lab"
    assert [row[column] for column in ("plan", "phase", "slice", "task")] == ["", "", "", ""]
    assert row["ts_ms"] == 1_700_000_000_000
    graded = metrics.grade_row(grade())
    metrics.GRADES.check(graded)
    assert graded["class"] == "queue"
    assert graded["units"] == 7
    assert graded["cached_units"] == 4
    assert graded["seconds"] == 310.0


def test_rows_are_keyed_by_repo_head_and_unit_or_class() -> None:
    first = metrics.unit_row(unit())["event_id"]
    assert first == hashlib.sha256(f"org/repo\0{'a' * 40}\0k1".encode()).hexdigest()
    assert metrics.unit_row(unit(head="d" * 40))["event_id"] != first
    assert metrics.unit_row(unit(key="k2"))["event_id"] != first
    assert metrics.unit_row(replace(unit(), repo="org/other"))["event_id"] != first
    graded = metrics.grade_row(grade())["event_id"]
    assert graded == hashlib.sha256(f"org/repo\0{'b' * 40}\0queue".encode()).hexdigest()
    assert metrics.grade_row(replace(grade(), priority="promotion"))["event_id"] != graded
    assert metrics.grade_row(replace(grade(), repo="org/other"))["event_id"] != graded


class Spool:
    def __init__(self) -> None:
        self.appended: list[tuple[str, list[dict[str, object]]]] = []

    def append(self, table: metrics_outbox.Table, rows: list[dict[str, object]]) -> None:
        for row in rows:
            table.check(row)
        self.appended.append((table.name, rows))


def test_record_spools_units_then_grades_and_skips_empty_tables() -> None:
    spool = Spool()
    metrics.record(spool, [unit(), unit(key="k2")], [grade()])
    assert [(name, len(rows)) for name, rows in spool.appended] == [("lab_units", 2), ("lab_grades", 1)]
    empty = Spool()
    metrics.record(empty, [], [])
    assert empty.appended == []


def test_record_ships_through_the_real_outbox(tmp_path: Path) -> None:
    sent: list[tuple[str, bytes]] = []
    sink = metrics_outbox.Settings("http://clickhouse.invalid:8123", "", "")

    def send(target: object, query: str, body: bytes) -> bool:
        sent.append((query, body))
        return True

    outbox = metrics_outbox.Outbox(tmp_path / "spool.db", sink, send=send)
    try:
        metrics.record(outbox, [unit()], [grade()])
        outbox.flush(1_700_000_000_002)
    finally:
        outbox.close()
    inserts = {query: body for query, body in sent if query.startswith("INSERT")}
    assert set(inserts) == {
        "INSERT INTO swarm.lab_units FORMAT JSONEachRow",
        "INSERT INTO swarm.lab_grades FORMAT JSONEachRow",
    }
    assert b'"class": "pull_request"' in inserts["INSERT INTO swarm.lab_units FORMAT JSONEachRow"]


def test_the_contract_follows_the_service_contract_module() -> None:
    assert {metric.name: metric.labels for metric in metrics.CONTRACT} == dict(contract.METRICS)
    assert CONTRACT_NAMES == tuple(contract.METRICS)


LOAD = Load({"pull_request": (60.0, 30.0)}, {"queue": 1}, slots_total=4, slots_busy=1)


def test_capacity_route_answers_the_capacity_document() -> None:
    status, content_type, body = metrics.respond(lambda: LOAD, metrics.Registry(), "GET", "/capacity?x=1")
    assert (status, content_type) == (200, "application/json")
    assert json.loads(body) == capacity.document(LOAD)
    assert json.loads(body)["classes"]["pull_request"]["predicted_wait_s"] == 30.0


@pytest.mark.feature("lab-scheduler-metrics")
def test_metrics_route_observes_the_load_and_renders_every_family() -> None:
    registry = metrics.Registry()
    status, content_type, body = metrics.respond(lambda: LOAD, registry, "GET", "/metrics")
    text = body.decode()
    assert (status, content_type) == (200, "text/plain; version=0.0.4; charset=utf-8")
    assert text == registry.render()
    assert 'ci_lab_queue_wait_seconds{class="pull_request"} 30.0' in text
    assert "\nci_lab_slots_busy 1.0\n" in text
    for name in CONTRACT_NAMES:
        assert f"# TYPE {name} " in text


@pytest.mark.feature("lab-metrics-no-budget")
def test_metrics_and_capacity_routes_do_not_expose_a_daily_budget() -> None:
    load = Load({"queue": (60.0,), "promotion": (30.0,)}, {}, slots_total=1, slots_busy=0)
    registry = metrics.Registry()
    status, _, body = metrics.respond(lambda: load, registry, "GET", "/metrics")
    text = body.decode()
    assert status == 200
    assert "ci_lab_budget_fraction" not in text
    assert "ci_lab_class_shed" not in text
    assert "\nci_lab_slots_total 1.0\n" in text
    assert 'ci_lab_units_queued{class="promotion"} 1.0' in text
    status, _, body = metrics.respond(lambda: load, registry, "GET", "/capacity")
    document = json.loads(body)
    assert status == 200
    assert "budget_fraction" not in document
    assert "shed" not in document
    assert document["slots"] == {"total": 1, "busy": 0, "free": 1}
    assert document["classes"]["queue"]["pending"] == 1


@pytest.mark.parametrize(
    ("method", "target", "status", "body"),
    [
        ("GET", "/lease", 404, {"error": "not found"}),
        ("POST", "/capacity", 405, {"error": "method not allowed"}),
        ("POST", "/metrics", 405, {"error": "method not allowed"}),
    ],
)
def test_other_routes_and_methods_are_refused(method: str, target: str, status: int, body: dict[str, str]) -> None:
    calls: list[int] = []

    def snapshot() -> Load:
        calls.append(1)
        return LOAD

    answered = metrics.respond(snapshot, metrics.Registry(), method, target)
    assert answered[:2] == (status, "application/json")
    assert json.loads(answered[2]) == body
    assert calls == []


def test_served_routes_reach_a_scraper_over_http() -> None:
    server = joined(metrics.serve("127.0.0.1", 0, lambda: LOAD, metrics.Registry()))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{base}/metrics", timeout=5) as reply:
            text = reply.read().decode()
            headers = dict(reply.headers.items())
            assert headers["Content-Type"] == "text/plain; version=0.0.4; charset=utf-8"
            assert headers["Content-Length"] == str(len(text.encode()))
            assert 'ci_lab_units_running{class="queue"} 1.0' in text
        with urllib.request.urlopen(f"{base}/capacity", timeout=5) as reply:
            assert json.loads(reply.read())["utilisation"] == 0.25
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(f"{base}/missing", timeout=5)
        assert refused.value.code == 404
        with pytest.raises(urllib.error.HTTPError) as posted:
            urllib.request.urlopen(urllib.request.Request(f"{base}/metrics", data=b"", method="POST"), timeout=5)
        assert posted.value.code == 405
        assert json.loads(posted.value.read()) == {"error": "method not allowed"}
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.feature("lab-worker-metrics")
def test_a_registry_server_answers_only_the_metrics_route_over_http() -> None:
    registry = metrics.Registry()
    registry.inc(contract.UNITS_LOST_TOTAL)
    server = joined(metrics.serve_registry("127.0.0.1", 0, registry))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{base}/metrics?scrape=1", timeout=5) as reply:
            body = reply.read()
            headers = dict(reply.headers.items())
            assert (reply.status, headers["Content-Type"], headers["Content-Length"]) == (
                200,
                "text/plain; version=0.0.4; charset=utf-8",
                str(len(body)),
            )
            assert body.decode() == registry.render()
            assert "ci_lab_units_lost_total 1.0\n" in body.decode()
        for path in ("/capacity", "/missing"):
            with pytest.raises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(f"{base}{path}", timeout=5)
            assert (refused.value.code, refused.value.headers["Content-Type"], refused.value.read()) == (
                404,
                "application/json",
                b'{"error": "not found"}',
            )
        with pytest.raises(urllib.error.HTTPError) as posted:
            urllib.request.urlopen(urllib.request.Request(f"{base}/metrics", data=b"", method="POST"), timeout=5)
        assert (posted.value.code, posted.value.read()) == (405, b'{"error": "method not allowed"}')
    finally:
        server.shutdown()
        server.server_close()


def samples(registry: metrics.Registry) -> list[str]:
    return [line for line in registry.render().splitlines() if not line.startswith("#")]


@pytest.mark.feature("lab-worker-node-mirror-age")
def test_a_registry_server_runs_its_observers_before_each_metrics_answer_and_for_no_other_route() -> None:
    registry = metrics.Registry()
    calls: list[str] = []

    def first() -> None:
        calls.append("first")
        registry.set(contract.SLOTS_TOTAL, float(len(calls)))

    server = joined(metrics.serve_registry("127.0.0.1", 0, registry, first, lambda: calls.append("second")))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        for path in ("/capacity", "/missing"):
            with pytest.raises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(f"{base}{path}", timeout=5)
            assert refused.value.code == 404
        with pytest.raises(urllib.error.HTTPError) as posted:
            urllib.request.urlopen(urllib.request.Request(f"{base}/metrics", data=b"", method="POST"), timeout=5)
        assert posted.value.code == 405
        assert calls == []
        with urllib.request.urlopen(f"{base}/metrics", timeout=5) as reply:
            assert "\nci_lab_slots_total 1.0\n" in reply.read().decode()
        assert calls == ["first", "second"]
        with urllib.request.urlopen(f"{base}/metrics", timeout=5) as reply:
            assert "\nci_lab_slots_total 3.0\n" in reply.read().decode()
        assert calls == ["first", "second", "first", "second"]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.feature("lab-worker-node-mirror-age")
def test_a_node_mirror_age_is_labelled_with_its_node_and_never_below_zero(tmp_path: Path) -> None:
    registry = metrics.Registry()
    (tmp_path / metrics.FETCHED_AT).write_text("1000\n")

    metrics.observe_mirror(registry, tmp_path, 1_030_500, "ci-node-1")
    assert samples(registry) == ['ci_lab_node_mirror_age_seconds{node="ci-node-1"} 30.5']

    metrics.observe_mirror(registry, tmp_path, 999_000, "ci-node-1")
    assert samples(registry) == ['ci_lab_node_mirror_age_seconds{node="ci-node-1"} 0.0']


@pytest.mark.feature("lab-worker-node-mirror-age")
@pytest.mark.parametrize("stamp", [None, "", "soon\n", "12.5\n"], ids=["missing", "empty", "word", "fraction"])
def test_a_node_mirror_without_a_readable_stamp_drops_only_its_own_sample(tmp_path: Path, stamp: str | None) -> None:
    registry = metrics.Registry()
    registry.set(contract.SLOTS_TOTAL, 3.0)
    registry.set(contract.MIRROR_AGE_SECONDS, 7.0)
    (tmp_path / metrics.FETCHED_AT).write_text("1000\n")
    metrics.observe_mirror(registry, tmp_path, 1_030_000, "ci-node-1")
    if stamp is None:
        (tmp_path / metrics.FETCHED_AT).unlink()
    else:
        (tmp_path / metrics.FETCHED_AT).write_text(stamp)

    metrics.observe_mirror(registry, tmp_path, 1_031_000, "ci-node-1")

    assert samples(registry) == ["ci_lab_slots_total 3.0", "ci_lab_mirror_age_seconds 7.0"]


@pytest.mark.feature("lab-scheduler-cached-snapshot")
def test_concurrent_first_reads_of_the_latest_load_build_it_once() -> None:
    builds: list[int] = []
    entered, gate = threading.Event(), threading.Event()

    def build(now_ms: int) -> Load:
        builds.append(now_ms)
        entered.set()
        assert gate.wait(10)
        return replace(LOAD, slots_busy=len(builds))

    latest = metrics.Latest(build, lambda: 1000, 15_000)
    answers: list[tuple[Load, int]] = []

    def reader() -> None:
        answers.append(latest.read())

    readers = [threading.Thread(target=reader, daemon=True) for _ in range(3)]
    for thread in readers:
        thread.start()
    try:
        assert entered.wait(10)
        time.sleep(0.1)
    finally:
        gate.set()
    for thread in readers:
        thread.join(10)
    assert builds == [1000]
    assert answers == [(replace(LOAD, slots_busy=1), 1000)] * 3


@pytest.mark.feature("lab-scheduler-cached-snapshot")
def test_refresh_starts_one_daemon_build_at_the_interval_while_reads_keep_the_last_load() -> None:
    now = [10**9]
    builds: list[int] = []
    workers: list[threading.Thread] = []
    entered, gate = threading.Event(), threading.Event()

    def build(now_ms: int) -> Load:
        builds.append(now_ms)
        if len(builds) > 1:
            workers.append(threading.current_thread())
            entered.set()
            assert gate.wait(10)
        return replace(LOAD, slots_busy=len(builds))

    latest = metrics.Latest(build, lambda: now[0], 15_000)
    latest.refresh()
    assert builds == []
    now[0] = 1000
    first = latest.read()
    assert first == (replace(LOAD, slots_busy=1), 1000)
    now[0] = 15_999
    latest.refresh()
    now[0] = 16_000
    with latest.building:
        caller = threading.Thread(target=latest.refresh, daemon=True)
        caller.start()
        caller.join(10)
        assert not caller.is_alive()
    assert builds == [1000]
    answers: list[tuple[Load, int]] = []

    def reader() -> None:
        answers.append(latest.read())

    try:
        latest.refresh()
        assert entered.wait(10)
        reading = threading.Thread(target=reader, daemon=True)
        reading.start()
        reading.join(10)
        assert answers == [first]
        assert [(worker.name, worker.daemon) for worker in workers] == [("ci-lab-load-refresh", True)]
    finally:
        gate.set()
    for worker in workers:
        worker.join(10)
        assert not worker.is_alive()
    assert latest.building.acquire(timeout=10)
    latest.building.release()
    assert builds == [1000, 16_000]
    assert latest.read() == (replace(LOAD, slots_busy=2), 16_000)


@pytest.mark.feature("lab-scheduler-cached-snapshot")
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_failed_refresh_keeps_the_last_load_and_the_next_waits_an_interval() -> None:
    now = [1000]
    builds: list[int] = []
    workers: list[threading.Thread] = []

    def build(now_ms: int) -> Load:
        builds.append(now_ms)
        if len(builds) > 1:
            workers.append(threading.current_thread())
        if len(builds) == 2:
            raise ConnectionError("the queue store went away")
        return replace(LOAD, slots_busy=len(builds))

    latest = metrics.Latest(build, lambda: now[0], 15_000)
    first = latest.read()
    now[0] = 16_000
    latest.refresh()
    assert latest.building.acquire(timeout=10)
    latest.building.release()
    workers[0].join(10)
    assert not workers[0].is_alive()
    assert latest.read() == first
    now[0] = 30_999
    latest.refresh()
    assert builds == [1000, 16_000]
    now[0] = 31_000
    latest.refresh()
    assert latest.building.acquire(timeout=10)
    latest.building.release()
    workers[1].join(10)
    assert not workers[1].is_alive()
    assert builds == [1000, 16_000, 31_000]
    assert latest.read() == (replace(LOAD, slots_busy=3), 31_000)


@pytest.mark.feature("lab-scheduler-cached-snapshot")
def test_a_failed_first_build_fails_its_read_and_the_next_read_builds_again() -> None:
    builds: list[int] = []

    def build(now_ms: int) -> Load:
        builds.append(now_ms)
        if len(builds) == 1:
            raise ConnectionError("the queue store went away")
        return replace(LOAD, slots_busy=len(builds))

    latest = metrics.Latest(build, lambda: 1000, 15_000)
    with pytest.raises(ConnectionError):
        latest.read()
    assert latest.read() == (replace(LOAD, slots_busy=2), 1000)
    assert latest.read() == (replace(LOAD, slots_busy=2), 1000)
    assert builds == [1000, 1000]


@pytest.mark.feature("lab-scheduler-cached-snapshot")
def test_the_load_age_counts_the_seconds_since_the_served_build_started_never_below_zero() -> None:
    registry = metrics.Registry()
    metrics.observe_age(registry, 1000, 3500)
    assert "\nci_lab_load_age_seconds 2.5\n" in registry.render()
    metrics.observe_age(registry, 4000, 3500)
    assert "\nci_lab_load_age_seconds 0.0\n" in registry.render()


@pytest.mark.feature("lab-scheduler-cached-snapshot")
def test_the_served_port_runs_its_actions_between_requests_and_a_port_without_actions_runs_none() -> None:
    ran: list[int] = []
    acting = joined(metrics.serve("127.0.0.1", 0, lambda: LOAD, metrics.Registry(), lambda: ran.append(1)))
    plain = joined(metrics.serve("127.0.0.1", 0, lambda: LOAD, metrics.Registry()))
    try:
        acting.service_actions()
        acting.service_actions()
        plain.service_actions()
        assert ran == [1, 1]
    finally:
        acting.server_close()
        plain.server_close()


@pytest.mark.feature("lab-scheduler-first-build-at-bind")
def test_start_builds_the_first_load_on_a_daemon_thread_with_no_read_and_starts_it_once() -> None:
    builds: list[int] = []
    workers: list[threading.Thread] = []
    entered, gate = threading.Event(), threading.Event()

    def build(now_ms: int) -> Load:
        builds.append(now_ms)
        workers.append(threading.current_thread())
        entered.set()
        assert gate.wait(10)
        return replace(LOAD, slots_busy=len(builds))

    latest = metrics.Latest(build, lambda: 1000, 15_000)
    latest.start()
    try:
        assert entered.wait(10)
        latest.start()
    finally:
        gate.set()
    with latest.building:
        latest.start()
    latest.start()
    assert builds == [1000]
    assert [(worker.name, worker.daemon) for worker in workers] == [("ci-lab-load-refresh", True)]
    assert workers[0] is not threading.current_thread()
    assert latest.peek() == (replace(LOAD, slots_busy=1), 1000)


@pytest.mark.feature("lab-scheduler-first-build-at-bind")
def test_peek_answers_at_once_while_the_first_build_runs_and_then_the_finished_load() -> None:
    entered, gate = threading.Event(), threading.Event()

    def build(now_ms: int) -> Load:
        entered.set()
        assert gate.wait(10)
        return replace(LOAD, slots_busy=now_ms)

    latest = metrics.Latest(build, lambda: 1000, 15_000)
    assert latest.peek() is None
    latest.start()
    answers: list[tuple[Load, int] | None] = []
    try:
        assert entered.wait(10)

        def peek() -> None:
            answers.append(latest.peek())

        peeker = threading.Thread(target=peek, daemon=True)
        peeker.start()
        peeker.join(10)
        assert answers == [None]
    finally:
        gate.set()
    with latest.building:
        assert latest.peek() == (replace(LOAD, slots_busy=1000), 1000)


@pytest.mark.feature("lab-scheduler-first-build-at-bind")
def test_before_the_first_build_capacity_answers_not_built_and_metrics_the_registry_alone() -> None:
    calls: list[int] = []

    def unbuilt() -> Load | None:
        calls.append(1)
        return None

    capacity_answer = metrics.respond(unbuilt, metrics.Registry(), "GET", "/capacity")
    assert capacity_answer == (503, "application/json", b'{"error": "the load snapshot is not built yet"}')
    registry = metrics.Registry()
    status, content_type, body = metrics.respond(unbuilt, registry, "GET", "/metrics")
    assert (status, content_type) == (200, "text/plain; version=0.0.4; charset=utf-8")
    assert body.decode() == metrics.Registry().render() == registry.render()
    assert [line for line in body.decode().splitlines() if line and not line.startswith("#")] == []
    assert calls == [1, 1]

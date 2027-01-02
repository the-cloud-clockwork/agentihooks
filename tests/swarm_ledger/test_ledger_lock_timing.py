import json
import sqlite3
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from scripts.swarm_ledger import lock_timing, request_metrics
from scripts.swarm_ledger.repository import postgres


class Clock:
    def __init__(self) -> None:
        self.wall = 100.0
        self.cpu = 10.0
        self.queued: float | None = 2.0

    def advance(self, wall: float, cpu: float = 0.0, queued: float = 0.0) -> None:
        self.wall += wall
        self.cpu += cpu
        if self.queued is not None:
            self.queued += queued

    def read(self) -> lock_timing.Stamp:
        at = datetime(2026, 12, 27, tzinfo=UTC) + timedelta(seconds=self.wall)
        return lock_timing.Stamp(self.wall, self.cpu, self.queued, at.isoformat())


class Raw:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.fail_lock = False
        self.fail_commit = False
        self.address = "PRIVATE CONNECTION ADDRESS"
        self.queries: list[str] = []

    def get_backend_pid(self) -> int:
        return 42

    def get_transaction_status(self) -> int:
        return postgres.errors().extensions.TRANSACTION_STATUS_IDLE

    def cursor(self) -> "Raw":
        return self

    def execute(self, sql: str, parameters: tuple = ()) -> None:
        self.queries.append(sql)
        self.clock.advance(3.0, 0.1, 0.2)
        if self.fail_lock:
            self.fail_lock = False
            raise postgres.errors().errors.LockNotAvailable()

    def commit(self) -> None:
        self.clock.advance(0.7, 0.05, 0.1)
        if self.fail_commit:
            raise postgres.errors().OperationalError("commit refused")

    def rollback(self) -> None:
        self.clock.advance(0.3, 0.02, 0.05)


def connection(raw: Raw) -> postgres.Connection:
    found = postgres.Connection.__new__(postgres.Connection)
    found.raw = raw
    found.export = None
    found._after_commit = []
    return found


@pytest.fixture
def measured(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Clock, list[dict[str, Any]]]]:
    clock = Clock()
    records: list[dict[str, Any]] = []
    monkeypatch.setattr(lock_timing, "sample", clock.read)
    monkeypatch.setattr(request_metrics.time, "perf_counter", lambda: clock.wall)
    monkeypatch.setattr(request_metrics.time, "thread_time", lambda: clock.cpu)
    monkeypatch.setattr(lock_timing, "emit", records.append)
    monkeypatch.setattr(postgres, "application_name", lambda: "controller@test-host")
    yield clock, records
    assert lock_timing.CURRENT.get() is None


@pytest.mark.feature("ledger-lock-holder-timing")
def test_slow_hold_starts_after_grant_and_ends_after_commit_before_callbacks(
    measured: tuple[Clock, list[dict[str, Any]]],
) -> None:
    clock, records = measured
    raw = Raw(clock)
    found = connection(raw)
    found.lock_ledger("test-ledger")
    lock_timing.operation("apply_ops")
    assert request_metrics.CURRENT.get() is None
    with request_metrics.step("mutation_apply"):
        clock.advance(1.5, 0.6, 0.4)
    assert not records

    def callback() -> None:
        assert len(records) == 1
        clock.advance(20.0, 5.0, 1.0)

    found.on_commit(callback)
    found.commit()
    assert len(records) == 1
    record = records[0]
    assert record["backend_pid"] == 42
    assert record["application"] == "controller@test-host"
    assert record["family"] == "ledger"
    assert record["ledger"] == "test-ledger"
    assert record["operation"] == "apply_ops"
    assert record["outcome"] == "commit"
    assert record["wall_ms"] == pytest.approx(2200)
    assert record["cpu_ms"] == pytest.approx(650)
    assert record["scheduler_wait_ms"] == pytest.approx(500)
    assert record["other_wait_ms"] == pytest.approx(1050)
    assert record["phases"]["mutation_apply"]["wall_ms"] == pytest.approx(1500)
    assert record["phases"]["mutation_apply"]["cpu_ms"] == pytest.approx(600)
    assert record["phases"]["commit"]["wall_ms"] == pytest.approx(700)
    assert record["native_thread_id"] == threading.get_native_id()
    assert (
        datetime.fromisoformat(record["released_at"]) - datetime.fromisoformat(record["acquired_at"])
    ).total_seconds() == pytest.approx(2.2)
    encoded = json.dumps(record)
    assert raw.address not in encoded
    assert all(query not in encoded for query in raw.queries)


@pytest.mark.feature("ledger-lock-holder-timing")
def test_normal_holds_emit_nothing_even_after_slow_acquisition_and_retry(
    measured: tuple[Clock, list[dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, records = measured
    raw = Raw(clock)
    monkeypatch.setattr(raw, "commit", lambda: clock.advance(0.2, 0.05, 0.1))
    raw.fail_lock = True
    found = connection(raw)
    found.lock_ledger("test-ledger")
    clock.advance(0.1, 0.01)
    found.commit()
    assert not records


@pytest.mark.feature("ledger-lock-holder-timing")
def test_rollback_records_the_release_and_its_phase_once(
    measured: tuple[Clock, list[dict[str, Any]]],
) -> None:
    clock, records = measured
    found = connection(Raw(clock))
    found.lock()
    clock.advance(1.1, 0.4, 0.2)
    found.rollback()
    found.rollback()
    assert len(records) == 1
    assert records[0]["family"] == "global"
    assert records[0]["outcome"] == "rollback"
    assert records[0]["wall_ms"] == pytest.approx(1400)
    assert records[0]["phases"]["rollback"]["wall_ms"] == pytest.approx(300)


@pytest.mark.feature("ledger-lock-holder-timing")
def test_failed_commit_remains_held_until_rollback_confirms_release(
    measured: tuple[Clock, list[dict[str, Any]]],
) -> None:
    clock, records = measured
    raw = Raw(clock)
    found = connection(raw)
    found.lock_ledger("test-ledger")
    clock.advance(1.1, 0.3, 0.2)
    raw.fail_commit = True
    with pytest.raises(sqlite3.DatabaseError):
        found.commit()
    assert not records
    assert lock_timing.CURRENT.get() is not None
    found.rollback()
    assert len(records) == 1
    assert records[0]["outcome"] == "rollback"
    assert records[0]["wall_ms"] == pytest.approx(2100)


@pytest.mark.parametrize("missing", [True, False])
@pytest.mark.feature("ledger-lock-holder-timing")
def test_missing_or_regressing_scheduler_data_is_unknown_not_inferred(
    measured: tuple[Clock, list[dict[str, Any]]], missing: bool
) -> None:
    clock, records = measured
    found = connection(Raw(clock))
    found.lock_ledger("test-ledger")
    clock.advance(1.2, 0.4)
    clock.queued = None if missing else 0.0
    found.commit()
    assert records[0]["scheduler_wait_ms"] is None
    assert records[0]["other_wait_ms"] is None
    assert records[0]["cpu_ms"] == pytest.approx(450)


@pytest.mark.feature("ledger-lock-holder-timing")
def test_output_failure_never_changes_commit_or_callback(
    measured: tuple[Clock, list[dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, _ = measured
    found = connection(Raw(clock))
    found.lock_ledger("test-ledger")
    clock.advance(1.2, 0.4)
    called: list[bool] = []
    found.on_commit(lambda: called.append(True))

    def refused(record: dict[str, Any]) -> None:
        raise OSError("diagnostic output unavailable")

    monkeypatch.setattr(lock_timing, "emit", refused)
    found.commit()
    assert called == [True]


@pytest.mark.feature("ledger-lock-holder-timing")
def test_concurrent_holders_keep_their_phase_counters_and_identity_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clocks = threading.local()
    barrier = threading.Barrier(2)
    records: list[dict[str, Any]] = []
    monkeypatch.setattr(lock_timing, "sample", lambda: clocks.clock.read())
    monkeypatch.setattr(lock_timing, "emit", records.append)

    def write(name: str) -> None:
        clocks.clock = Clock()
        found = connection(Raw(clocks.clock))
        found.lock_ledger(name)
        with request_metrics.step(name):
            barrier.wait(timeout=15)
            clocks.clock.advance(1.2, 0.4, 0.2)
        found.commit()
        assert lock_timing.CURRENT.get() is None

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(write, ("first", "second")))
    assert len(records) == 2
    assert {record["ledger"] for record in records} == {"first", "second"}
    assert len({record["native_thread_id"] for record in records}) == 2
    for record in records:
        other = "first" if record["ledger"] == "second" else "second"
        assert record["ledger"] in record["phases"]
        assert other not in record["phases"]


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_slow_holder_emits_exactly_one_json_line(caplog: pytest.LogCaptureFixture) -> None:
    record = {"wall_ms": 1200, "phases": {"mutation_apply": {"cpu_ms": 500}}}
    lock_timing.emit(record)
    messages = [row.message for row in caplog.records if row.message.startswith("ledger-lock ")]
    assert len(messages) == 1
    assert json.loads(messages[0].removeprefix("ledger-lock ")) == record


@pytest.mark.feature("ledger-lock-holder-timing")
def test_scheduler_counter_reads_this_threads_runqueue_and_tolerates_its_absence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def counters(path: Any) -> str:
        assert str(path) == "/proc/thread-self/schedstat"
        return "8000000000 2500000000 4\n"

    monkeypatch.setattr(lock_timing.Path, "read_text", counters)
    assert lock_timing.sample().queued == pytest.approx(2.5)

    def absent(path: Any) -> str:
        raise OSError("schedstat unavailable")

    monkeypatch.setattr(lock_timing.Path, "read_text", absent)
    assert lock_timing.sample().queued is None


@pytest.mark.feature("ledger-lock-holder-timing")
def test_connection_cleanup_confirms_release_after_failed_commit(
    measured: tuple[Clock, list[dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, records = measured
    raw = Raw(clock)
    found = connection(raw)

    class DelayedCondition:
        def __enter__(self) -> None:
            clock.advance(20.0, 5.0, 1.0)

        def __exit__(self, kind: Any, value: Any, traceback: Any) -> None:
            pass

        def notify(self) -> None:
            pass

    found.pool = postgres.Pool.__new__(postgres.Pool)
    found.pool.idle = []
    found.pool.opened = 1
    monkeypatch.setattr(found.pool, "lock", DelayedCondition(), raising=False)
    monkeypatch.setattr(raw, "closed", False, raising=False)
    found.lock_ledger("test-ledger")
    clock.advance(1.1, 0.3, 0.2)
    raw.fail_commit = True
    with pytest.raises(sqlite3.DatabaseError):
        found.commit()
    assert not records
    found.close()
    assert len(records) == 1
    assert records[0]["outcome"] == "close"
    assert records[0]["wall_ms"] == pytest.approx(2100)
    assert lock_timing.CURRENT.get() is None


@pytest.mark.feature("ledger-lock-holder-timing")
def test_unavailable_holder_sample_never_changes_a_write(
    measured: tuple[Clock, list[dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, records = measured

    def unavailable() -> lock_timing.Stamp:
        raise OSError("holder sample unavailable")

    monkeypatch.setattr(lock_timing, "sample", unavailable)
    found = connection(Raw(clock))
    found.lock_ledger("test-ledger")
    clock.advance(1.2, 0.4)
    found.commit()
    assert not records
    assert lock_timing.CURRENT.get() is None

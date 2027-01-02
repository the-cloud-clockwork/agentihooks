import gc
import json
import sqlite3
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from scripts.swarm_ledger import lock_timing
from tests.swarm_ledger.test_ledger_lock_timing import Clock, Raw, connection
from tests.swarm_ledger.test_ledger_lock_timing import measured as measured

pytestmark = pytest.mark.unit


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_hold_names_its_caller_and_operation_kinds_without_recording_payloads(
    measured: tuple[Clock, list[dict[str, Any]]],
) -> None:
    clock, records = measured
    found = connection(Raw(clock))
    found.lock_ledger("test-ledger")
    lock_timing.operation("apply_ops", ["task_update", "task_update", "events_ack", "PRIVATE PAYLOAD"])
    clock.advance(1.1)
    found.commit()
    record = records[0]
    assert record["operations"] == {"task_update": 2, "events_ack": 1, "unknown": 1}
    assert record["thread_name"] == threading.current_thread().name
    assert record["caller"].endswith(".test_a_hold_names_its_caller_and_operation_kinds_without_recording_payloads")
    assert "PRIVATE PAYLOAD" not in json.dumps(record)


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_rollback_names_the_exception_type_without_its_message(
    measured: tuple[Clock, list[dict[str, Any]]],
) -> None:
    clock, records = measured
    found = connection(Raw(clock))
    with pytest.raises(ValueError, match="PRIVATE PAYLOAD"), found:
        found.lock_ledger("test-ledger")
        clock.advance(1.1)
        raise ValueError("PRIVATE PAYLOAD")
    assert records[0]["exception"] == "builtins.ValueError"
    assert "PRIVATE PAYLOAD" not in json.dumps(records)


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_failed_commit_keeps_its_exception_until_rollback_releases_the_lock(
    measured: tuple[Clock, list[dict[str, Any]]],
) -> None:
    clock, records = measured
    raw = Raw(clock)
    found = connection(raw)
    found.lock_ledger("test-ledger")
    clock.advance(1.1)
    raw.fail_commit = True
    with pytest.raises(sqlite3.DatabaseError):
        found.commit()
    assert not records
    found.rollback()
    assert records[0]["outcome"] == "rollback"
    assert records[0]["exception"] == "sqlite3.DatabaseError"
    assert "commit refused" not in json.dumps(records)


@pytest.fixture
def paused(measured: tuple[Clock, list[dict[str, Any]]]) -> Iterator[tuple[Clock, list[dict[str, Any]]]]:
    """Only forced collections run, and each takes 0.4 seconds of the clock."""
    clock, _ = measured

    def slow(moment: str, info: dict[str, int]) -> None:
        if moment == "start":
            clock.advance(0.4)

    was = gc.isenabled()
    gc.disable()
    gc.callbacks.append(slow)
    try:
        yield measured
    finally:
        gc.callbacks.remove(slow)
        if was:
            gc.enable()


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_slow_hold_says_what_the_collector_did_inside_it(paused: tuple[Clock, list[dict[str, Any]]]) -> None:
    clock, records = paused
    found = connection(Raw(clock))
    gc.collect()
    found.lock_ledger("test-ledger")
    gc.collect()
    gc.collect()
    gc.collect(0)
    found.commit()
    gc.collect()
    (record,) = records
    assert record["collections"] == {
        2: {"count": 2, "wall_ms": pytest.approx(800)},
        0: {"count": 1, "wall_ms": pytest.approx(400)},
    }


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_collection_outside_the_hold_or_in_another_thread_is_not_in_its_line(
    paused: tuple[Clock, list[dict[str, Any]]],
) -> None:
    clock, records = paused
    found = connection(Raw(clock))
    gc.collect()
    found.lock_ledger("test-ledger")
    other = threading.Thread(target=gc.collect)
    other.start()
    other.join()
    found.commit()
    (record,) = records
    assert record["collections"] == {}


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_collector_reading_that_fails_never_changes_the_write(
    paused: tuple[Clock, list[dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, records = paused
    found = connection(Raw(clock))
    found.lock_ledger("test-ledger")

    def broken() -> float:
        raise OSError("no clock")

    with monkeypatch.context() as patched:
        patched.setattr(lock_timing.time, "perf_counter", broken)
        gc.collect()
    found.commit()
    (record,) = records
    assert record["outcome"] == "commit"
    assert record["collections"] == {}

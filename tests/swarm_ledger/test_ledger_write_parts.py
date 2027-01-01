import io
import json
import logging
import sqlite3
import threading
import urllib.error
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import lock_timing, request_metrics, write_parts
from scripts.swarm_ledger.api import client
from scripts.swarm_ledger.repository import postgres
from tests.swarm_ledger.narrow_write_cases import claim_op
from tests.swarm_ledger.test_ledger_lock_timing import Clock, Raw, connection
from tests.swarm_ledger.test_ledger_lock_timing import measured as measured
from tests.swarm_ledger.test_task_update_narrow_write import LARGE, large

OPERATIONS = "/api/v1/ledgers/swarm-one/operations"
Held = tuple[lock_timing.Hold, list[dict[str, Any]]]
Measured = tuple[Clock, list[dict[str, Any]]]


def refusal(code: int, name: str) -> urllib.error.HTTPError:
    body = json.dumps({"error": {"code": name, "details": {}}}).encode()
    return urllib.error.HTTPError(OPERATIONS, code, "refused", Message(), io.BytesIO(body))


def slow_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    marked = [row.message for row in caplog.records if row.message.startswith("ledger-write ")]
    return [json.loads(message.removeprefix("ledger-write ")) for message in marked]


@pytest.mark.feature("ledger-write-parts")
def test_a_slow_write_names_its_waits_and_its_work_in_one_line_and_to_its_caller(
    measured: Measured, caplog: pytest.LogCaptureFixture
) -> None:
    clock, _ = measured
    with caplog.at_level(logging.WARNING), write_parts.collecting() as parts:
        with request_metrics.command("POST", OPERATIONS):
            with request_metrics.waiting():
                clock.advance(1.5)
            with request_metrics.step("connect"):
                clock.advance(0.25)
            with request_metrics.step("apply_locked"), request_metrics.postgres():
                clock.advance(0.5)
            with request_metrics.step("publish"):
                pass
    [line] = slow_lines(caplog)
    assert parts == [
        {
            "request": "POST operations",
            "outcome": "ok",
            "wall_ms": 2250,
            "waited_ms": 1750,
            "worked_ms": 500,
            "lock_ms": 1500,
            "database_ms": 500,
            "steps": {"connect": 250, "apply_locked": 500},
        }
    ]
    assert {key: line[key] for key in parts[0]} == parts[0]
    assert line["ledger"] == "swarm-one"
    assert line["native_thread_id"] == threading.get_native_id()


@pytest.mark.feature("ledger-write-parts")
def test_a_short_write_and_a_slow_read_leave_no_line(measured: Measured, caplog: pytest.LogCaptureFixture) -> None:
    clock, _ = measured
    with caplog.at_level(logging.WARNING), write_parts.collecting() as parts:
        with request_metrics.command("POST", OPERATIONS):
            clock.advance(0.5)
        with request_metrics.command("GET", "/api/v1/ledgers/swarm-one/tasks/t1"):
            clock.advance(9.0)
    assert slow_lines(caplog) == []
    assert [(part["request"], part["wall_ms"]) for part in parts] == [
        ("POST operations", 500),
        ("GET tasks/:item", 9000),
    ]


@pytest.mark.feature("ledger-write-parts")
def test_a_refused_request_names_its_status_and_an_error_its_kind(measured: Measured) -> None:
    with write_parts.collecting() as parts:
        with pytest.raises(urllib.error.HTTPError), request_metrics.command("POST", OPERATIONS):
            raise refusal(409, "revision_conflict")
        with pytest.raises(sqlite3.OperationalError), request_metrics.command("POST", OPERATIONS):
            raise sqlite3.OperationalError("PRIVATE PAYLOAD")
    assert [part["outcome"] for part in parts] == ["409", "OperationalError"]


@pytest.mark.feature("ledger-write-parts")
def test_each_retry_of_a_write_names_its_cause_and_its_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    answers: list[Any] = [refusal(409, "revision_conflict"), {"applied": ["one"]}]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)

    def clock() -> float:
        return sum(slept)

    def transport(slug: str, path: str, payload: dict[str, Any] | None) -> dict[str, Any]:
        if path != "operations":
            return {"revision": "r1"}
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def longest(low: float, high: float) -> float:
        return high

    monkeypatch.setattr(client.time, "sleep", sleep)
    monkeypatch.setattr(client.time, "perf_counter", clock)
    monkeypatch.setattr(client.random, "uniform", longest)
    edit = {"op": "task_update", "id": "one", "by": "swarm", "item": "tasks/t1", "fields": {"state": "claimed"}}
    with write_parts.collecting() as parts:
        assert client.ResourceClient("", {}, transport=transport).mutate("swarm-one", [edit]) == {"applied": ["one"]}
    assert parts == [{"retry": "revision_conflict", "pause_ms": 250}]
    assert slept == [0.25]


@pytest.mark.feature("ledger-write-parts")
def test_parts_reach_only_the_caller_that_collects_them() -> None:
    write_parts.add({"retry": "nobody"})
    with write_parts.collecting() as outer:
        write_parts.add({"retry": "outer"})
        with write_parts.collecting() as inner:
            write_parts.add({"retry": "inner"})
    write_parts.add({"retry": "nobody"})
    assert (outer, inner) == ([{"retry": "outer"}], [{"retry": "inner"}])


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_slow_hold_counts_its_database_statements_by_phase(measured: Measured) -> None:
    clock, records = measured
    found = connection(Raw(clock))
    found.lock_ledger("test-ledger")
    with request_metrics.step("apply_locked"):
        found.execute("SELECT 1")
        with request_metrics.step("row_reads"):
            found.execute("SELECT 2")
            found.execute("SELECT 3")
        found.execute("SELECT 4")
    found.commit()
    twice = {"count": 2, "wall_ms": pytest.approx(6000), "longest_ms": pytest.approx(3000)}
    assert records[0]["statements"] == {"apply_locked": twice, "row_reads": twice}


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Iterator[Held]:
    records: list[dict[str, Any]] = []
    monkeypatch.setattr(lock_timing, "emit", records.append)
    hold = lock_timing.begin(Raw(Clock()), "controller@test-host", "ledger", "test-ledger")
    assert hold is not None
    hold.started = lock_timing.Stamp(hold.started.wall - 5, 0, None, hold.started.at)
    yield hold, records
    lock_timing.finish(hold, "commit")


def joined(hold: lock_timing.Hold) -> None:
    watcher = hold.watcher
    assert watcher is not None
    watcher.join(10)
    assert not watcher.is_alive()


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_hold_past_its_limit_looks_once_at_its_own_backend_and_keeps_what_it_waited_on(
    held: Held, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold, records = held
    asked: list[int] = []
    monkeypatch.setattr(lock_timing, "LOOK_AFTER_S", 0)

    def look(backend: int) -> dict[str, Any]:
        asked.append(backend)
        return {"wait_type": "IO", "wait_event": "DataFileRead"}

    with request_metrics.step("row_writes"):
        lock_timing.watch(hold, look)
        joined(hold)
    lock_timing.finish(hold, "commit")
    assert asked == [42]
    [record] = records
    seen = record["backend"]
    assert (seen["phase"], seen["wait_type"], seen["wait_event"]) == ("row_writes", "IO", "DataFileRead")
    assert seen["held_ms"] >= 5000


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_look_that_fails_names_its_error_kind_and_lets_the_next_one_in(
    held: Held, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold, records = held
    monkeypatch.setattr(lock_timing, "LOOK_AFTER_S", 0)

    def look(backend: int) -> dict[str, Any]:
        raise OSError("PRIVATE CONNECTION ADDRESS")

    lock_timing.watch(hold, look)
    joined(hold)
    lock_timing.finish(hold, "commit")
    assert records[0]["backend"]["failed"] == "OSError"
    assert "PRIVATE" not in json.dumps(records)
    assert not lock_timing.LOOKING.locked()


@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_hold_that_ends_in_time_or_beside_another_look_is_never_looked_at(
    held: Held, monkeypatch: pytest.MonkeyPatch, busy: bool
) -> None:
    hold, records = held
    monkeypatch.setattr(lock_timing, "LOOK_AFTER_S", 0 if busy else 30)
    monkeypatch.setattr(lock_timing, "LOOKING", threading.Lock())
    asked: list[int] = []

    def look(backend: int) -> dict[str, Any]:
        asked.append(backend)
        return {}

    if busy:
        lock_timing.LOOKING.acquire()
    lock_timing.watch(hold, look)
    if not busy:
        lock_timing.finish(hold, "commit")
    joined(hold)
    lock_timing.finish(hold, "commit")
    assert asked == []
    assert records[0]["backend"] is None


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_hold_that_ends_before_its_look_is_answered_says_so(held: Held, monkeypatch: pytest.MonkeyPatch) -> None:
    hold, records = held
    monkeypatch.setattr(lock_timing, "LOOK_AFTER_S", 0)
    asked, answer = threading.Event(), threading.Event()

    def look(backend: int) -> dict[str, Any]:
        asked.set()
        answer.wait(10)
        return {"wait_event": "late"}

    lock_timing.watch(hold, look)
    assert asked.wait(10)
    lock_timing.finish(hold, "commit")
    answer.set()
    joined(hold)
    assert records[0]["backend"]["failed"] == "unanswered"


@pytest.mark.feature("ledger-write-parts")
def test_a_part_that_cannot_be_told_never_changes_the_write(
    measured: Measured, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*args: Any) -> None:
        raise OSError("no room for the line")

    monkeypatch.setattr(request_metrics, "told", refused)
    with pytest.raises(ValueError, match="the write's own error"), request_metrics.command("POST", OPERATIONS):
        raise ValueError("the write's own error")


class Backend:
    def __init__(self) -> None:
        self.closed = False
        self.session: dict[str, bool] = {}
        self.asked: list[tuple[str, tuple[Any, ...]]] = []

    def set_session(self, **options: bool) -> None:
        self.session = options

    def cursor(self) -> "Backend":
        return self

    def __enter__(self) -> "Backend":
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def execute(self, sql: str, parameters: tuple[Any, ...]) -> None:
        self.asked.append((sql, parameters))

    def fetchone(self) -> tuple[Any, ...]:
        return "active", "Lock", "transactionid", 1900, "records@host", 7

    def close(self) -> None:
        self.closed = True


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_backend_look_is_one_query_on_a_short_connection_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = Backend()
    given: list[tuple[str, int]] = []

    def connect(address: str, **options: Any) -> Backend:
        given.append((address, options["connect_timeout"]))
        return raw

    monkeypatch.setattr(postgres.errors(), "connect", connect)
    look = postgres.backend_look("address", 42)
    assert given == [("address", 2)]
    assert raw.closed and raw.session == {"readonly": True, "autocommit": True}
    assert raw.asked == [(postgres.BACKEND_LOOK, (42,))]
    assert {name: look[name] for name in postgres.LOOKED} == {
        "state": "active",
        "wait_type": "Lock",
        "wait_event": "transactionid",
        "state_ms": 1900,
        "blockers": "records@host",
        "active": 7,
    }


@pytest.mark.feature("ledger-lock-holder-timing")
def test_a_lock_on_a_pooled_connection_is_watched_at_its_database(monkeypatch: pytest.MonkeyPatch) -> None:
    watched: list[Any] = []

    def watch(hold: lock_timing.Hold, look: Any) -> None:
        watched.append((hold.backend_pid, look.func, look.args))

    monkeypatch.setattr(lock_timing, "watch", watch)
    found = connection(Raw(Clock()))
    found.pool = postgres.Pool("address")
    found.lock_ledger("test-ledger")
    found.commit()
    assert watched == [(42, postgres.backend_look, ("address",))]


@pytest.mark.feature("claim-write-phase-timing")
def test_every_step_after_a_claim_is_applied_has_a_phase_of_its_own(tmp_path: Path, measured: Measured) -> None:
    clock, records = measured
    writer = large(tmp_path, tasks=3)
    backend = connection(Raw(clock))
    backend.lock_ledger(LARGE)
    clock.advance(1.1)
    assert writer.apply_task_update(LARGE, claim_op()) is not None
    backend.commit()
    named = {
        "writer_check",
        "diff",
        "placing",
        "row_writes",
        "generation_read",
        "summary_read",
        "ledger_update",
    }
    assert named <= records[0]["phases"].keys()

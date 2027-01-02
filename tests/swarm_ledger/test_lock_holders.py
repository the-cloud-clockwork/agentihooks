import ast
import inspect
import json
import os
import threading
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import ledger_locks, lock_timing, request_metrics, write_parts
from scripts.swarm_ledger.repository import postgres
from tests.swarm_ledger.test_ledger_lock_timing import Clock, Raw, connection

OPERATIONS = "/api/v1/ledgers/swarm-one/operations"
Rows = list[tuple[Any, ...]]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lock_timing, "NAME_AFTER_S", 0.05)
    monkeypatch.setattr(lock_timing, "NAME_EVERY_S", 0.01)
    monkeypatch.setattr(lock_timing, "NAMING", threading.Lock())


def until(met: Callable[[], bool]) -> None:
    end = time.monotonic() + 10
    while not met():
        assert time.monotonic() < end, "the awaited state never came"
        time.sleep(0.005)


def written(wait: Callable[[], None]) -> dict[str, Any]:
    with write_parts.collecting() as parts, request_metrics.command("POST", OPERATIONS):
        wait()
    [part] = parts
    json.dumps(part)
    return part


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_a_write_behind_its_own_process_names_the_held_operation() -> None:
    lock: Any = ledger_locks.LedgerLock()
    taken, done = threading.Event(), threading.Event()

    def hold() -> None:
        with lock_timing.named("apply_ops", "leave", "PRIVATE PAYLOAD"), request_metrics.locked(lock.ledger("one")):
            taken.set()
            done.wait(10)

    holder = threading.Thread(target=hold, name="other-write")
    holder.start()
    assert taken.wait(10)
    threading.Timer(0.2, done.set).start()

    def wait() -> None:
        with lock_timing.named("apply_task_update"), request_metrics.locked(lock.ledger("one")):
            pass

    [named] = written(wait).get("holders", [])
    holder.join(10)
    assert (named["where"], named["process"], named["thread"]) == ("this process", os.getpid(), "other-write")
    assert named["operation"] == "apply_ops leave"
    assert named["to_ms"] - named["from_ms"] >= 50


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_two_short_holds_in_a_row_in_one_process_are_both_named() -> None:
    queue = lock_timing.Queue()
    first, second = lock_timing.Holder(("apply_ops",)), lock_timing.Holder(("expire_alerts",))
    for holder in (first, first, second, None):
        queue.behind(holder)
        time.sleep(0.01)
    assert [row["operation"] for row in queue.seen] == ["apply_ops", "expire_alerts"]
    assert queue.seen[0]["to_ms"] <= queue.seen[1]["from_ms"]


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_the_whole_store_lock_and_a_ledger_lock_name_each_other() -> None:
    for held, wanted in (("whole", "one"), ("one", "whole")):
        lock: Any = ledger_locks.LedgerLock()
        locks: dict[str, Any] = {"whole": lock, "one": lock.ledger("one")}
        taken, done = threading.Event(), threading.Event()

        def hold(mine: Any = locks[held], taken: threading.Event = taken, done: threading.Event = done) -> None:
            with lock_timing.named("transaction"), request_metrics.locked(mine):
                taken.set()
                done.wait(10)

        thread = threading.Thread(target=hold)
        thread.start()
        assert taken.wait(10)
        threading.Timer(0.15, done.set).start()

        def wait(other: Any = locks[wanted]) -> None:
            with lock_timing.named("apply_ops"), request_metrics.locked(other):
                pass

        assert [row["operation"] for row in written(wait).get("holders", [])] == ["transaction"]
        thread.join(10)


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_a_short_wait_and_a_free_lock_name_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lock_timing, "NAME_AFTER_S", 30)
    lock: Any = ledger_locks.LedgerLock()

    def free() -> None:
        with lock_timing.named("apply_ops"), request_metrics.locked(lock.ledger("one")):
            request_metrics.behind([{"operation": "expire_alerts"}])

    assert "holders" not in written(free)


def row(backend: int, started: str, program: str, process: int, *names: str) -> tuple[Any, ...]:
    return backend, started, program, process, [lock_timing.code(name) for name in names]


def watched(look: Callable[[int], Generator[Rows]], until_s: float) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    with lock_timing.naming(look, 42, seen):
        time.sleep(until_s)
    return seen


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_two_short_database_holds_in_a_row_are_both_named() -> None:
    first = row(7, "t1", "warm_writer@hive-one", 300, "apply_ops", "leave")
    second = row(8, "t2", "controller@hub", 1, "apply_task_update")
    answers: list[Rows] = [[first], [first], [second], []]
    asked: list[int] = []

    def look(backend: int) -> Generator[Rows]:
        asked.append(backend)
        yield from answers
        while True:
            yield []

    seen = watched(look, 0.5)
    assert asked == [42]
    assert [(each["where"], each["process"], each["program"], each["operation"]) for each in seen] == [
        ("database", 300, "warm_writer@hive-one", "apply_ops leave"),
        ("database", 1, "controller@hub", "apply_task_update"),
    ]
    assert seen[0]["from_ms"] <= seen[0]["to_ms"] <= seen[1]["from_ms"]


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_a_stuck_look_never_holds_the_write_and_adds_nothing_later() -> None:
    asked, answer = threading.Event(), threading.Event()

    def look(backend: int) -> Generator[Rows]:
        asked.set()
        answer.wait(10)
        yield [row(7, "t1", "late@host", 300)]

    seen: list[dict[str, Any]] = []
    with lock_timing.naming(look, 42, seen):
        assert asked.wait(10)
    assert lock_timing.NAMING.locked()
    answer.set()
    until(lambda: not lock_timing.NAMING.locked())
    assert seen == []


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_a_failed_or_refused_look_says_so_without_an_address() -> None:
    asked: list[int] = []
    seen: list[dict[str, Any]] = []

    def look(backend: int) -> Generator[Rows]:
        asked.append(backend)
        raise OSError("PRIVATE CONNECTION ADDRESS")
        yield []

    lock_timing._name(look, 42, seen, threading.Event(), lock_timing.NAME_AFTER_S)

    assert asked == [42]
    assert seen == [{"where": "database", "failed": "OSError"}]
    assert lock_timing.NAMING.acquire(blocking=False)
    lock_timing.NAMING.release()


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_a_held_naming_lock_refuses_a_second_look_without_reading() -> None:
    asked: list[int] = []
    seen: list[dict[str, Any]] = []

    def look(backend: int) -> Generator[Rows]:
        asked.append(backend)
        yield []

    with lock_timing.NAMING:
        lock_timing._name(look, 42, seen, threading.Event(), lock_timing.NAME_AFTER_S)
        assert lock_timing.NAMING.locked()

    assert seen == [{"where": "database", "failed": "another look runs"}]
    assert asked == []


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_a_lock_granted_in_time_is_never_looked_at() -> None:
    asked: list[int] = []
    seen: list[dict[str, Any]] = []
    ended = threading.Event()
    ended.set()

    def look(backend: int) -> Generator[Rows]:
        asked.append(backend)
        yield []

    lock_timing._name(look, 42, seen, ended, lock_timing.NAME_AFTER_S)

    assert seen == []
    assert asked == []
    assert not lock_timing.NAMING.locked()


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_a_hold_that_ends_in_the_pause_after_an_answer_asks_no_second_time() -> None:
    ended = threading.Event()
    asked: list[str] = []

    class Seen(list[dict[str, Any]]):
        def append(self, found: dict[str, Any]) -> None:
            super().append(found)
            ended.set()

    def look() -> Generator[Rows]:
        asked.append("first")
        yield [row(7, "t1", "warm_writer@hive-one", 300, "apply_ops")]
        asked.append("second")
        yield []

    answers, seen = look(), Seen()
    lock_timing._name(lambda backend: answers, 42, seen, ended, lock_timing.NAME_AFTER_S)

    assert [(each["process"], each["program"], each["operation"]) for each in seen] == [
        (300, "warm_writer@hive-one", "apply_ops")
    ]
    assert asked == ["first"]
    assert inspect.getgeneratorstate(answers) == inspect.GEN_CLOSED
    assert not lock_timing.NAMING.locked()


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_a_hold_that_ends_while_an_answer_arrives_notes_nothing() -> None:
    ended = threading.Event()
    seen: list[dict[str, Any]] = []

    def look() -> Generator[Rows]:
        ended.set()
        yield [row(7, "t1", "late@host", 300, "apply_ops")]

    answers = look()
    lock_timing._name(lambda backend: answers, 42, seen, ended, lock_timing.NAME_AFTER_S)

    assert seen == []
    assert inspect.getgeneratorstate(answers) == inspect.GEN_CLOSED
    assert not lock_timing.NAMING.locked()


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_a_look_that_fails_after_the_hold_ended_adds_nothing() -> None:
    ended = threading.Event()
    asked: list[int] = []
    seen: list[dict[str, Any]] = []

    def look(backend: int) -> Generator[Rows]:
        asked.append(backend)
        ended.set()
        raise OSError("the connection closed with the hold")
        yield []

    lock_timing._name(look, 42, seen, ended, lock_timing.NAME_AFTER_S)

    assert asked == [42]
    assert seen == []
    assert not lock_timing.NAMING.locked()


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_a_named_writer_marks_its_process_and_operation_in_the_lock_statement_itself() -> None:
    named, plain = Raw(Clock()), Raw(Clock())
    named_connection, plain_connection = connection(named), connection(plain)
    try:
        with lock_timing.named("apply_ops", "leave"):
            marked = lock_timing.marked(postgres.LEDGER_WRITE)
            named_connection.lock_ledger("one")
        plain_connection.lock_ledger("one")
        assert (named.queries[0], plain.queries[0]) == (marked, postgres.LEDGER_WRITE)
        assert marked.startswith("SELECT ") and marked.endswith(postgres.LEDGER_WRITE.removeprefix("SELECT "))
        assert f"({lock_timing.PROCESS_MARK}, {os.getpid()})" in marked
        assert marked.count(f"({lock_timing.NAME_MARK}, ") == 2
    finally:
        plain_connection.rollback()
        named_connection.rollback()


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_a_long_queue_keeps_its_first_holders_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lock_timing, "NAME_AFTER_S", 0)

    def wait() -> None:
        request_metrics.behind([{"operation": str(at)} for at in range(50)])

    assert [each["operation"] for each in written(wait)["holders"]] == [str(at) for at in range(20)]


@pytest.mark.feature("ledger-lock-wait-names-holder")
def test_every_operation_named_at_a_lock_is_one_the_line_may_show() -> None:
    given: set[str] = set()
    for source in Path(ledger_locks.__file__).parent.rglob("*.py"):
        for call in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(call, ast.Call) and ast.unparse(call.func) == "lock_timing.named":
                given |= {str(name.value) for name in call.args if isinstance(name, ast.Constant)}
    assert given == set(lock_timing.WRITES)


@pytest.mark.feature("ledger-lock-fresh-session-proof")
@pytest.mark.parametrize("seed", range(20))
def test_the_probe_file_passes_in_shuffled_order(seed: int) -> None:
    import subprocess
    import sys

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/swarm/test_ledger_lock_hold_check.py",
            "-n",
            "0",
            "--random-order",
            "--random-order-bucket=global",
            f"--random-order-seed={seed}",
            "-q",
            "--tb=short",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    print(f"Shuffled round {seed}: {result.stdout}", flush=True)
    assert result.returncode == 0, result.stdout + result.stderr

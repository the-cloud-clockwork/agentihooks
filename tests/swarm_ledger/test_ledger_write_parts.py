import io
import json
import logging
import sqlite3
import threading
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import request_metrics, write_parts
from scripts.swarm_ledger.api import client
from tests.swarm_ledger.narrow_write_cases import claim_op
from tests.swarm_ledger.test_ledger_lock_timing import Clock, Raw, connection
from tests.swarm_ledger.test_ledger_lock_timing import measured as measured
from tests.swarm_ledger.test_task_update_narrow_write import LARGE, large

OPERATIONS = "/api/v1/ledgers/swarm-one/operations"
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

    def transport(slug: str, path: str, payload: dict[str, Any] | None) -> dict[str, Any]:
        if path != "operations":
            return {"revision": "r1"}
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def longest(low: float, high: float) -> float:
        return high

    monkeypatch.setattr(client.time, "sleep", slept.append)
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

import json
import threading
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
def test_a_rollback_names_the_exception_and_its_origin_without_its_message(
    measured: tuple[Clock, list[dict[str, Any]]],
) -> None:
    clock, records = measured
    found = connection(Raw(clock))
    with pytest.raises(ValueError, match="PRIVATE PAYLOAD"), found:
        found.lock_ledger("test-ledger")
        clock.advance(1.1)
        raise ValueError("PRIVATE PAYLOAD")
    assert records[0]["exception"]["type"] == "builtins.ValueError"
    assert records[0]["exception"]["origin"].endswith(
        ".test_a_rollback_names_the_exception_and_its_origin_without_its_message"
    )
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
    with pytest.raises(Exception):
        found.commit()
    assert not records
    found.rollback()
    assert records[0]["outcome"] == "rollback"
    assert records[0]["exception"]["type"] == "sqlite3.DatabaseError"
    assert "commit refused" not in json.dumps(records)

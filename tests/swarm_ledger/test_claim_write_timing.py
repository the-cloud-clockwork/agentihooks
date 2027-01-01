import json
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger.repository import mutation, task_write
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository
from tests.swarm_ledger.narrow_write_cases import CLAIMANT, claim_op
from tests.swarm_ledger.test_ledger_lock_timing import Clock, Raw, connection
from tests.swarm_ledger.test_ledger_lock_timing import measured as measured
from tests.swarm_ledger.test_task_update_narrow_write import LARGE, large


@pytest.mark.feature("claim-write-phase-timing")
@pytest.mark.parametrize(
    "target,method,phase",
    [
        (task_write, "read", "row_reads"),
        (task_write, "admitted", "row_reads"),
        (task_write, "claim_context", "row_reads"),
        (SQLiteLedgerRepository, "event_log", "event_load"),
        (mutation, "narrow", "mutation_apply"),
        (SQLiteLedgerRepository, "admit", "writer_check"),
        (task_write, "diff", "diff"),
        (task_write, "placed", "placing"),
        (task_write, "write_rows", "row_writes"),
        (task_write, "stored_generation", "generation_read"),
        (Raw, "commit", "commit"),
    ],
)
def test_a_slow_claim_phase_is_named_in_one_safe_hold_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    measured: tuple[Clock, list[dict[str, Any]]],
    target: Any,
    method: str,
    phase: str,
) -> None:
    clock, records = measured
    writer = large(tmp_path, tasks=3)
    operation = claim_op()
    operation["id"] = "PRIVATE CLAIM PAYLOAD"
    original = getattr(target, method)

    def delayed(*args: Any, **kwargs: Any) -> Any:
        clock.advance(1.2, 0.2, 0.1)
        return original(*args, **kwargs)

    monkeypatch.setattr(target, method, delayed)
    backend = connection(Raw(clock))
    backend.lock_ledger(LARGE)
    try:
        written = writer.apply_task_update(LARGE, operation)
    finally:
        backend.commit()
    assert written is not None and not written.rejected
    assert written.task["claimed_by"] == CLAIMANT
    assert writer.get_document(LARGE)["tasks"][0]["claimed_by"] == CLAIMANT
    assert len(records) == 1
    record = records[0]
    assert record["operation"] == "apply_task_update"
    assert record["operations"] == {"task_update": 1}
    assert record["caller"].endswith(".test_a_slow_claim_phase_is_named_in_one_safe_hold_line")
    assert record["backend_pid"] == 42
    assert record["outcome"] == "commit"
    assert {"row_reads", "event_load", "mutation_apply", "commit"} <= record["phases"].keys()
    assert record["phases"][phase]["wall_ms"] >= 1199.99
    assert record["phases"][phase]["cpu_ms"] >= 199.99
    assert "PRIVATE CLAIM PAYLOAD" not in json.dumps(record)
    assert "PRIVATE CONNECTION ADDRESS" not in json.dumps(record)

import gc
from typing import Any

import pytest

from scripts.feature_checks import ledger_lock_hold
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import lock_timing
from scripts.swarm_ledger.repository import postgres


@pytest.mark.feature("ledger-lock-fresh-session-proof")
def test_the_registered_check_runs_the_installed_writer_in_a_bare_child() -> None:
    assert fresh_proof.CHECKS["ledger-lock-hold-reported"] is ledger_lock_hold.holds
    assert ledger_lock_hold.holds()


@pytest.mark.feature("ledger-lock-fresh-session-proof")
def test_the_probe_uses_the_installed_operation_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lock_timing, "operation", lambda *args: None)
    assert not ledger_lock_hold.probe()
    assert lock_timing.CURRENT.get() is None


@pytest.mark.feature("ledger-lock-fresh-session-proof")
def test_a_named_writer_does_not_leave_a_hold_for_the_next_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.swarm_ledger.test_lock_holders import (
        test_a_named_writer_marks_its_process_and_operation_in_the_lock_statement_itself,
    )

    test_a_named_writer_marks_its_process_and_operation_in_the_lock_statement_itself()
    test_the_probe_uses_the_installed_operation_tag(monkeypatch)


@pytest.mark.feature("ledger-lock-fresh-session-proof")
@pytest.mark.parametrize("boundary", ["begin", "finish", "emit"])
def test_the_probe_refuses_missing_acquisition_release_or_output(
    monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    monkeypatch.setattr(lock_timing, boundary, lambda *args: None)
    assert not ledger_lock_hold.probe()
    assert lock_timing.CURRENT.get() is None


@pytest.mark.feature("ledger-lock-fresh-session-proof")
@pytest.mark.parametrize("field,value", [("operation", ""), ("wall_ms", 0), ("wall_ms", None)])
def test_the_probe_refuses_a_report_without_the_operation_or_held_duration(
    monkeypatch: pytest.MonkeyPatch, field: str, value: Any
) -> None:
    emit = lock_timing.emit
    monkeypatch.setattr(lock_timing, "emit", lambda record: emit({**record, field: value}))
    assert not ledger_lock_hold.probe()


@pytest.mark.feature("ledger-lock-fresh-session-proof")
def test_the_probe_refuses_a_report_emitted_before_the_write_commits(monkeypatch: pytest.MonkeyPatch) -> None:
    commit = postgres.Connection.commit

    def early(connection: postgres.Connection) -> None:
        lock_timing.finish(getattr(connection, "_hold", None), "commit")
        commit(connection)

    monkeypatch.setattr(postgres.Connection, "commit", early)
    assert not ledger_lock_hold.probe()


@pytest.mark.feature("ledger-lock-fresh-session-proof")
def test_the_claim_probe_requires_the_installed_operation_and_each_phase() -> None:
    assert ledger_lock_hold.claim_probe()
    assert lock_timing.CURRENT.get() is None


@pytest.mark.feature("ledger-lock-fresh-session-proof")
@pytest.mark.parametrize("field", ["operation", "caller", "operations", "backend_pid", "phases"])
def test_the_claim_probe_refuses_missing_identity_or_phases(monkeypatch: pytest.MonkeyPatch, field: str) -> None:
    emit = lock_timing.emit
    monkeypatch.setattr(
        lock_timing, "emit", lambda record: emit({key: value for key, value in record.items() if key != field})
    )
    assert not ledger_lock_hold.claim_probe()


@pytest.mark.feature("ledger-lock-fresh-session-proof")
@pytest.mark.parametrize("phase", ["row_reads", "event_load", "mutation_apply", "commit"])
def test_the_claim_probe_refuses_a_missing_phase(monkeypatch: pytest.MonkeyPatch, phase: str) -> None:
    emit = lock_timing.emit
    monkeypatch.setattr(
        lock_timing,
        "emit",
        lambda record: emit(
            {**record, "phases": {key: value for key, value in record["phases"].items() if key != phase}}
        ),
    )
    assert not ledger_lock_hold.claim_probe()


@pytest.mark.feature("ledger-lock-fresh-session-proof")
def test_the_collector_probe_finds_one_collection_in_the_line_of_its_hold() -> None:
    was = gc.isenabled()
    assert ledger_lock_hold.collector_probe()
    assert gc.isenabled() is was
    assert lock_timing.CURRENT.get() is None


@pytest.mark.feature("ledger-lock-fresh-session-proof")
@pytest.mark.parametrize("found", [None, {2: {"count": 1, "wall_ms": 1.0}}])
def test_the_probe_refuses_a_hold_without_a_collection_that_names_one_or_says_nothing(
    monkeypatch: pytest.MonkeyPatch, found: Any
) -> None:
    emit = lock_timing.emit
    monkeypatch.setattr(lock_timing, "emit", lambda record: emit({**record, "collections": found}))
    assert not ledger_lock_hold.probe()


@pytest.mark.feature("ledger-lock-fresh-session-proof")
@pytest.mark.parametrize(
    "found", [None, {}, {2: {"count": 2, "wall_ms": 1.0}}, {2: {"count": 1, "wall_ms": 0}}, {2: {"count": 1}}]
)
def test_the_collector_probe_refuses_a_line_without_the_count_and_time_of_its_collection(
    monkeypatch: pytest.MonkeyPatch, found: Any
) -> None:
    emit = lock_timing.emit
    monkeypatch.setattr(lock_timing, "emit", lambda record: emit({**record, "collections": found}))
    assert not ledger_lock_hold.collector_probe()


@pytest.mark.feature("ledger-lock-fresh-session-proof")
def test_the_probe_refuses_a_line_that_shows_a_collection_made_before_the_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    begin = lock_timing.Hold.__init__

    def forgetful(hold: lock_timing.Hold, *args: Any, **values: Any) -> None:
        begin(hold, *args, **values)
        hold.collected_before = {}

    monkeypatch.setattr(lock_timing.Hold, "__init__", forgetful)
    assert not ledger_lock_hold.probe()

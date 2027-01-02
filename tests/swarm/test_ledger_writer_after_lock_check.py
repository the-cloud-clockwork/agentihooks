from typing import Any

import pytest

from scripts.feature_checks import ledger_writer_after_lock
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger_core
from scripts.swarm_ledger.repository import entry

pytestmark = pytest.mark.unit


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_registered_check_observes_committed_unlocked_writer_preparation() -> None:
    assert fresh_proof.CHECKS["ledger-writer-after-lock"] is ledger_writer_after_lock.check
    assert ledger_writer_after_lock.check() is True


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_check_refuses_writer_preparation_moved_back_inside_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    prepare = entry.Entry.prepare

    def held(value: Any) -> None:
        with ledger_core.LOCK.ledger(ledger_writer_after_lock.SLUG):
            prepare(value)

    monkeypatch.setattr(entry.Entry, "prepare", held)
    assert ledger_writer_after_lock.probe() is False

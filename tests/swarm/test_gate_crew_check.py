import pytest

from scripts.feature_checks import gate_crew
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import storage
from scripts.swarm_ledger.repository import gate_read

pytestmark = pytest.mark.unit


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_the_check_is_registered_and_holds() -> None:
    assert fresh_proof.CHECKS["gate-reads-crew-that-matters"] is gate_crew.holds
    assert gate_crew.holds() is True


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_the_check_fails_when_the_gate_reads_the_whole_crew(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate_read, "needed", lambda *_: None)
    assert gate_crew.holds() is False


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_the_check_fails_when_the_gate_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(storage, "read_gate", lambda *_: None)
    assert gate_crew.holds() is False

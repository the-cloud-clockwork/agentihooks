"""The fresh session check that the controller skips a swarm whose ledger does not exist."""

import pytest

from scripts.feature_checks import controller_lost_ledger
from scripts.swarm import controller, fresh_proof, ledger_client
from scripts.swarm.health import missing_ledger

pytestmark = pytest.mark.unit


@pytest.mark.feature("controller-skips-lost-ledger")
@pytest.mark.parametrize("fault", ["", "read as a refusal", "ends the pass", "no name", "no finding"])
def test_the_lost_ledger_check_needs_the_skip_the_other_tick_and_the_finding(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    def unreachable(ledger: object, slug: str) -> bool:
        raise ledger_client.LedgerUnreachable(f"ledger {slug}: no answer")

    if fault == "read as a refusal":
        monkeypatch.setattr(ledger_client, "ledger_missing", lambda exc: False)
    elif fault == "ends the pass":
        monkeypatch.setattr(controller, "tickable", unreachable)
    elif fault == "no name":
        monkeypatch.setattr(controller, "print", lambda *args, **kwargs: None, raising=False)
    elif fault == "no finding":
        monkeypatch.setattr(missing_ledger, "note", lambda *args: None)

    assert fresh_proof.CHECKS["controller-skips-lost-ledger"] is controller_lost_ledger.ticks_on
    assert controller_lost_ledger.ticks_on() is not bool(fault)

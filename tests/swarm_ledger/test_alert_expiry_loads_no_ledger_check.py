"""The fresh session check of the alert expiry answers no once a page server loads the ledger to end an alert."""

import pytest

from scripts.feature_checks import alert_expiry_loads_no_ledger
from scripts.swarm import fresh_proof
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

pytestmark = pytest.mark.unit


@pytest.mark.feature("ledger-alert-expiry-narrow-write")
def test_the_registered_check_passes_on_the_expiry_as_it_is() -> None:
    assert fresh_proof.CHECKS["alert-expiry-loads-no-ledger"] is alert_expiry_loads_no_ledger.holds
    assert alert_expiry_loads_no_ledger.holds() is True


@pytest.mark.feature("ledger-alert-expiry-narrow-write")
def test_the_check_fails_once_the_expiry_takes_the_whole_write(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(repository: SQLiteLedgerRepository, slug: str) -> bool:
        return False

    monkeypatch.setattr(SQLiteLedgerRepository, "expire_alerts", refused, raising=False)
    assert alert_expiry_loads_no_ledger.ended() is False


@pytest.mark.feature("ledger-alert-expiry-narrow-write")
def test_the_check_fails_once_the_expiry_leaves_the_alert_open(monkeypatch: pytest.MonkeyPatch) -> None:
    def idle(repository: SQLiteLedgerRepository, slug: str) -> bool:
        return True

    monkeypatch.setattr(SQLiteLedgerRepository, "expire_alerts", idle, raising=False)
    assert alert_expiry_loads_no_ledger.ended() is False

import pytest

from scripts.hub.outages import Outages
from scripts.swarm import fresh_proof

CHECK = "outage-watch-sees-hives"


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_the_registered_check_proves_the_installed_watch() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_the_check_refuses_a_watch_that_reads_the_unscoped_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Outages, "_beats", lambda self, _slug: self._bus.state("hive-presence"))
    assert not fresh_proof.CHECKS[CHECK]()

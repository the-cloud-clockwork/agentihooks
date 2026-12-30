import pytest

from scripts.events import nats
from scripts.feature_checks.registered import hub_versions_newest_only
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "hub-versions-newest-only"


@pytest.mark.feature("hub-versions-store-history")
def test_hub_versions_check_passes_on_the_shipped_history() -> None:
    assert fresh_proof.CHECKS[CHECK] is hub_versions_newest_only.check
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("hub-versions-store-history")
@pytest.mark.parametrize("history", [64, None])
def test_hub_versions_check_refuses_an_old_or_missing_history(
    monkeypatch: pytest.MonkeyPatch, history: int | None
) -> None:
    if history is None:
        monkeypatch.delitem(nats.STATE_LIMITS, "hub-versions")
    else:
        monkeypatch.setitem(nats.STATE_LIMITS, "hub-versions", {"history": history})
    assert fresh_proof.CHECKS[CHECK]() is False

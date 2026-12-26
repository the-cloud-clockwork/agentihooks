"""The fresh session check that a brain connector's delivery leaves one record and its feed read an age."""

from collections.abc import Callable

import pytest

from hooks.observability import consultation
from scripts.feature_checks import brain_connector_counted
from scripts.swarm import fresh_proof, metrics_fleet

pytestmark = pytest.mark.unit
Count = Callable[[str, str | None, str], None]
KEPT: Count = consultation.connector


def uncounted(session: str, pack: str | None, purpose: str) -> None:
    return None


def counted_twice(session: str, pack: str | None, purpose: str) -> None:
    KEPT(session, pack, purpose)
    KEPT(session, pack, purpose)


@pytest.mark.feature("connector-brain-counted")
def test_the_registered_check_fails_once_a_delivery_is_not_one_record_or_the_feed_has_no_age(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = fresh_proof.CHECKS["brain-connector-counted"]
    assert check is brain_connector_counted.counted
    assert check() is True
    for broken in (uncounted, counted_twice):
        with monkeypatch.context() as planted:
            planted.setattr(consultation, "connector", broken)
            assert check() is False
    monkeypatch.setattr(metrics_fleet, "feed_at_ms", lambda: 0)
    assert check() is False

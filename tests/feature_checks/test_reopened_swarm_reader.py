"""The fresh session check that a reopened swarm never gets the reader of its deleted log."""

import pytest

from scripts.events import scope
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

NAME = "reopened-swarm-new-reader"


@pytest.mark.feature("event-fetch-visits-every-log")
def test_the_registered_check_passes_on_the_merged_reader() -> None:
    assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("event-fetch-visits-every-log")
def test_the_check_fails_when_a_deleted_log_is_not_held(monkeypatch: pytest.MonkeyPatch) -> None:
    dropped = property(lambda _: (), lambda _, logs: None)
    monkeypatch.setattr(scope.MergedConsumer, "_held", dropped, raising=False)
    assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("event-fetch-visits-every-log")
def test_the_check_fails_when_the_event_of_the_reopened_swarm_is_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scope.MergedConsumer, "_take", lambda *_: [])
    assert fresh_proof.CHECKS[NAME]() is False

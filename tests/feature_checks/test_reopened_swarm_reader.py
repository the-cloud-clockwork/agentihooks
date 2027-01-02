"""The fresh session check that a reopened swarm never gets the reader of its deleted log."""

import pytest

from scripts.events import scope
from scripts.events.bus import Consumer, EventLog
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
def test_the_check_fails_when_the_reopened_swarm_gets_the_deleted_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    bind = scope.MergedConsumer._bind
    readers: list[Consumer] = []

    def reuse(self: scope.MergedConsumer, log: EventLog) -> Consumer:
        readers.append(readers[0] if readers else bind(self, log))
        self._consumers[id(log)] = readers[0]
        return readers[0]

    monkeypatch.setattr(scope.MergedConsumer, "_bind", reuse)
    assert fresh_proof.CHECKS[NAME]() is False
    assert len(readers) == 2

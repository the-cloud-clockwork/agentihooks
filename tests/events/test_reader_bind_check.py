"""The fresh session check of the bind answers no on a build that writes unchanged settings or keeps old ones."""

import pytest

from scripts.events import nats
from scripts.feature_checks import reader_binds_unwritten
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("hub-reader-binds-without-a-write")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["reader-binds-unwritten"] is reader_binds_unwritten.unchanged_unwritten
    assert reader_binds_unwritten.unchanged_unwritten() is True


@pytest.mark.feature("hub-reader-binds-without-a-write")
@pytest.mark.parametrize("equal", [False, True])
def test_the_check_fails_once_every_bind_writes_or_none_does(monkeypatch: pytest.MonkeyPatch, equal: bool) -> None:
    monkeypatch.setattr(nats, "_holds", lambda stored, wanted: equal)
    assert reader_binds_unwritten.unchanged_unwritten() is False

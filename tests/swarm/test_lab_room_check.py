import pytest

from scripts.ci_lab import leases
from scripts.swarm import fresh_proof

CHECK = "lab-heavy-unit-room"


@pytest.mark.feature("lab-heavy-unit-room-check")
@pytest.mark.parametrize("kept", [None, False, True])
def test_the_check_fails_once_no_worker_keeps_room_or_every_worker_does(
    monkeypatch: pytest.MonkeyPatch, kept: bool | None
) -> None:
    if kept is not None:
        monkeypatch.setattr(leases.Room, "keep", lambda self, worker, now_ms: kept)
    assert fresh_proof.CHECKS[CHECK]() is (kept is None)

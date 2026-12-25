import pytest

from scripts.ci_lab import lease_api
from scripts.swarm import fresh_proof

CHECK = "lab-lease-backlog"


@pytest.mark.feature("lab-lease-backlog-check")
@pytest.mark.parametrize("room", [None, 5])
def test_the_check_fails_once_the_lease_server_keeps_room_for_only_a_few_connections(
    monkeypatch: pytest.MonkeyPatch, room: int | None
) -> None:
    if room is not None:
        monkeypatch.setattr(lease_api.Server, "request_queue_size", room)
    assert fresh_proof.CHECKS[CHECK]() is (room is None)

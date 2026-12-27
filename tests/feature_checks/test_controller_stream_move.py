import pytest

from scripts.feature_checks.controller_stream_move import MOVE
from scripts.hive import nats_grant
from scripts.swarm import fresh_proof

CHECK = "controller-stream-move"


@pytest.mark.feature("controller-moves-streams-off-a-server")
def test_the_registered_check_proves_the_installed_rights() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("controller-moves-streams-off-a-server")
def test_the_check_refuses_a_controller_without_the_right(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = tuple(subject for subject in nats_grant.CONTROLLER_PUBLISH if ".PEER." not in subject)
    monkeypatch.setattr(nats_grant, "CONTROLLER_PUBLISH", kept)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("controller-moves-streams-off-a-server")
@pytest.mark.parametrize("wide", [MOVE, "$JS.API.STREAM.>"], ids=["the exact subject", "a wide wildcard"])
def test_the_check_refuses_a_hive_member_with_the_right(monkeypatch: pytest.MonkeyPatch, wide: str) -> None:
    monkeypatch.setattr(nats_grant, "MEMBER_PUBLISH", (*nats_grant.MEMBER_PUBLISH, wide))
    assert not fresh_proof.CHECKS[CHECK]()

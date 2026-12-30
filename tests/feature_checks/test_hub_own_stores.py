import pytest

from scripts.hive import nats_grant
from scripts.hub import outages
from scripts.swarm import fresh_proof

CHECK = "hub-own-stores"
RIGHT = f"$KV.{outages.BUCKET}.>"


@pytest.mark.feature("hub-grant-names-every-reactor-store")
def test_the_registered_check_proves_the_installed_rights() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("hub-grant-names-every-reactor-store")
def test_the_check_refuses_a_hub_without_the_right_on_its_store(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = tuple(subject for subject in nats_grant.CONTROLLER_PUBLISH if subject != RIGHT)
    assert len(kept) == len(nats_grant.CONTROLLER_PUBLISH) - 1
    monkeypatch.setattr(nats_grant, "CONTROLLER_PUBLISH", kept)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("hub-grant-names-every-reactor-store")
@pytest.mark.parametrize("wide", [RIGHT, "$KV.>"], ids=["the store", "every store"])
def test_the_check_refuses_a_hive_member_with_the_right(monkeypatch: pytest.MonkeyPatch, wide: str) -> None:
    monkeypatch.setattr(nats_grant, "MEMBER_PUBLISH", (*nats_grant.MEMBER_PUBLISH, wide))
    assert not fresh_proof.CHECKS[CHECK]()

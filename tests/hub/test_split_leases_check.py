"""The live check of split hub leases answers no once no loop gives its lease to the other hub."""

import pytest

from scripts.feature_checks import hub_split_leases
from scripts.hub.runner import HubRunner
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "hub-split-leases-one-home"


@pytest.mark.feature("hub-split-loops-one-home")
def test_the_registered_check_sees_split_leases_come_back_to_one_hub() -> None:
    assert fresh_proof.CHECKS[CHECK] is hub_split_leases.one_home
    assert hub_split_leases.one_home()


@pytest.mark.feature("hub-split-loops-one-home")
def test_the_registered_check_fails_once_no_lease_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    def kept(_: HubRunner, __: str) -> bool:
        return False

    monkeypatch.setattr(HubRunner, "_gives", kept)
    assert not fresh_proof.CHECKS[CHECK]()

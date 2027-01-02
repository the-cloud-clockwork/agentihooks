import pytest

from scripts.swarm import fresh_proof


@pytest.mark.feature("bundle-cancelled-promotion-fresh-proof")
def test_bundle_cancelled_promotion_check_is_registered() -> None:
    assert "bundle-cancelled-promotion" in fresh_proof.CHECKS

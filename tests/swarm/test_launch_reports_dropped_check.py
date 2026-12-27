import pytest

from scripts.swarm import fresh_proof


@pytest.mark.feature("swarm-launch-check")
def test_registered_cleanup_check_drops_ended_reports_and_keeps_live_and_held() -> None:
    assert fresh_proof.CHECKS["launch-reports-dropped"]()

import pytest

from scripts.feature_checks import launch_reports_dropped
from scripts.swarm import fresh_proof


@pytest.mark.feature("swarm-launch-check")
def test_registered_cleanup_check_drops_ended_reports_and_keeps_live_and_held() -> None:
    assert fresh_proof.CHECKS["launch-reports-dropped"] is launch_reports_dropped.dropped
    assert launch_reports_dropped.dropped()

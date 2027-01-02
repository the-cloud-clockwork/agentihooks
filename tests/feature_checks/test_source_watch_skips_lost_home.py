import pytest

from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("mcp-layer-lifespan")
def test_source_watch_recovery_check_is_registered_and_holds() -> None:
    assert fresh_proof.CHECKS["source-watch-skips-lost-home"]() is True

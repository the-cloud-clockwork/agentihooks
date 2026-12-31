"""The session check that a profile home whose bundle is gone keeps the documents it was rendered with."""

import pytest

from scripts.feature_checks import lost_layer_catalogue
from scripts.swarm import fresh_proof
from tests.feature_checks.test_landed_fix_checks import changed

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("landed-fix-session-checks")
def test_the_lost_layer_check_fails_once_the_home_is_built_without_its_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.mcp_serving import lifespan

    check = fresh_proof.CHECKS["lost-layer-keeps-catalogue"]
    assert check is lost_layer_catalogue.kept
    assert check() is True
    changed(monkeypatch, lifespan, "source_home", " or _layer_gone(rendered)", "")
    assert check() is False

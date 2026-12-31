from pathlib import Path
from uuid import uuid4

import pytest

from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.feature("mcp-layer-lifespan"), pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("mcp-layer-lifespan")
def test_the_list_change_check_is_registered_and_holds() -> None:
    from scripts.feature_checks import mcp_list_change

    assert fresh_proof.CHECKS["mcp-list-change-told"] is mcp_list_change.read
    assert mcp_list_change.read() is True


@pytest.mark.feature("mcp-layer-lifespan")
def test_the_list_change_check_refuses_missing_notifications(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import mcp_list_change
    from scripts.mcp_serving import lifespan

    monkeypatch.setattr(lifespan, "NOTIFICATIONS", ())
    assert mcp_list_change.probe(tmp_path) is False


@pytest.mark.feature("mcp-list-change-once-without-sessions")
def test_the_list_change_check_refuses_a_server_that_tells_a_client_with_every_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_list_change
    from scripts.mcp_serving import lifespan

    async def another() -> str:
        return uuid4().hex

    monkeypatch.setattr(lifespan, "calling_client", another)
    assert mcp_list_change.probe(tmp_path) is False

from pathlib import Path

import pytest

from hooks.mcp import _peer
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("mcp-http-caller-identity")
def test_the_registered_check_keeps_two_live_callers_separate() -> None:
    assert fresh_proof.CHECKS["mcp-caller-by-address"]() is True


@pytest.mark.feature("mcp-http-caller-identity")
def test_the_check_refuses_two_callers_named_as_one(monkeypatch: pytest.MonkeyPatch) -> None:
    resolve = _peer.holder

    def aliased(client: _peer.Endpoint, server: _peer.Endpoint, proc: Path = _peer.PROC) -> int:
        return resolve(("127.0.0.1", client[1]), ("127.0.0.1", server[1]), proc)

    monkeypatch.setattr(_peer, "holder", aliased)
    assert fresh_proof.CHECKS["mcp-caller-by-address"]() is False

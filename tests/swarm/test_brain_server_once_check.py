"""The live check of the one brain server answers no once a served home keeps the direct one."""

from typing import Any

import pytest

from scripts import tool_deps
from scripts.feature_checks import brain_server_once
from scripts.profiles import brain_server
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "brain-server-once-per-home"


@pytest.mark.feature("brain-server-once-per-home")
def test_the_registered_check_sees_one_brain_server() -> None:
    assert fresh_proof.CHECKS[CHECK] is brain_server_once.lists_brain_once
    assert brain_server_once.lists_brain_once()


@pytest.mark.feature("brain-server-once-per-home")
def test_the_registered_check_fails_once_a_served_home_keeps_the_direct_brain(monkeypatch: pytest.MonkeyPatch) -> None:
    def unchanged(servers: dict[str, dict[str, Any]], _tools: object) -> dict[str, dict[str, Any]]:
        return servers

    monkeypatch.setattr(brain_server, "without_direct", unchanged)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("brain-server-once-per-home")
def test_the_registered_check_asks_no_other_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_deps, "servers_run_elsewhere", lambda: True)
    assert fresh_proof.CHECKS[CHECK]()

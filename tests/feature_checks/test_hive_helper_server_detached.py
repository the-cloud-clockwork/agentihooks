"""The helper of a hive leads no connect into a restart: its herdr server has a session of its own and ends with it."""

import subprocess
from typing import Any

import pytest

from scripts.feature_checks import hive_helper_server_detached
from scripts.swarm import fresh_proof
from scripts.swarm_v2.herdr import hive_session

pytestmark = pytest.mark.unit


@pytest.mark.feature("herdr-follows-hive-pods")
def test_the_registered_check_passes_on_the_helper_as_it_is() -> None:
    assert fresh_proof.CHECKS["hive-helper-server-detached"] is hive_helper_server_detached.holds
    assert hive_helper_server_detached.holds() is True


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.parametrize("fault", ["shared session", "server outlives the helper", "no server"])
def test_the_check_fails_once_the_server_shares_a_session_or_outlives_the_helper(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    started: list[subprocess.Popen[bytes]] = []
    popen = subprocess.Popen

    def start(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        server = popen(argv, **{**kwargs, "start_new_session": fault != "shared session"})
        started.append(server)
        return server

    monkeypatch.setattr(subprocess, "Popen", start)
    if fault == "server outlives the helper":
        monkeypatch.setattr(hive_session.Runtime, "close", lambda self: None)
    elif fault == "no server":
        monkeypatch.setattr(hive_session.Runtime, "ensure", lambda self: None)
    assert hive_helper_server_detached.holds() is False
    assert all(server.returncode is not None for server in started)

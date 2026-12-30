import pytest

from scripts.feature_checks import server_restart_start
from scripts.swarm import fresh_proof

BEFORE_THE_REPAIR = "from scripts import mcp_daemon\nmcp_daemon.renew_start = lambda: None\n"


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_the_registered_check_passes_on_the_installed_self_restart() -> None:
    assert fresh_proof.CHECKS["server-restart-start-renewed"] is server_restart_start.renewed
    assert server_restart_start.renewed() is True


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_the_check_fails_on_a_self_restart_that_keeps_its_old_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_restart_start, "RESTART", BEFORE_THE_REPAIR + server_restart_start.RESTART)
    assert server_restart_start.renewed() is False

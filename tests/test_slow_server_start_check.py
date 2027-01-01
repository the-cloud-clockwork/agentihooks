import pytest

from scripts import owned_launches
from scripts.feature_checks import slow_server_start
from scripts.swarm import fresh_proof

BEFORE_THE_REPAIR = {
    "a session start stops a server that is still starting": "mcp_daemon._await_living = lambda *_: None",
    "init does not wait": "mcp_daemon.await_start = lambda state: state",
    "start and restart do not wait": (
        "mcp_daemon.main = lambda action, *launch: "
        "int(not mcp_daemon.ensure_running('http', *launch, restart=action == 'restart').running)"
    ),
}


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_the_registered_check_passes_on_the_installed_start() -> None:
    assert fresh_proof.CHECKS["slow-server-start-waited"] is slow_server_start.waited
    assert slow_server_start.waited() is True
    recorded = owned_launches.read_records(owned_launches.state_home())
    assert {record["kind"] for record in recorded} == {"tool-server"}


@pytest.mark.feature("mcp-http-daemon-lifecycle")
@pytest.mark.parametrize("fault", BEFORE_THE_REPAIR)
def test_the_check_fails_on_each_part_of_the_start_before_the_repair(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    planted = f"from scripts import mcp_daemon\n{BEFORE_THE_REPAIR[fault]}\n"
    monkeypatch.setattr(slow_server_start, "STARTS", planted + slow_server_start.STARTS)
    assert slow_server_start.waited() is False

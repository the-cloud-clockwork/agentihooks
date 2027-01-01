import pytest

from tests.swarm_ledger.test_remote_control_process import (
    remote_server,
    slow_loading_server,
    test_a_server_that_said_ready_answers_without_loading_code,
    test_readiness_wait_returns_only_a_complete_reply,
    test_tool_free_server_controls_the_swarm_through_its_owning_tick,
)

__all__ = [
    "remote_server",
    "slow_loading_server",
    "test_a_server_that_said_ready_answers_without_loading_code",
    "test_readiness_wait_returns_only_a_complete_reply",
    "test_tool_free_server_controls_the_swarm_through_its_owning_tick",
]

pytestmark = [pytest.mark.usefixtures("tick_github"), pytest.mark.flaky(reruns=0)]


@pytest.fixture(autouse=True, params=range(30))
def turn(request: pytest.FixtureRequest) -> int:
    return request.param

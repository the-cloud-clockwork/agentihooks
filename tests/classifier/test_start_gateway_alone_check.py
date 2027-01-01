from unittest.mock import patch

import pytest

from hooks.classifier import core, down_cache
from scripts.feature_checks import start_asks_gateway_alone
from scripts.swarm import fresh_proof, model_pick, profile_choice


@pytest.mark.feature("start-asks-gateway-alone")
def test_the_registered_check_holds() -> None:
    assert fresh_proof.CHECKS["start-asks-gateway-alone"] is start_asks_gateway_alone.holds
    assert start_asks_gateway_alone.holds() is True


@pytest.mark.feature("start-asks-gateway-alone")
@pytest.mark.parametrize("caller", [profile_choice, model_pick])
def test_the_check_refuses_a_start_question_that_falls_to_a_command_line(caller: object) -> None:
    run = core.cli_backends
    with patch.object(caller, "GATEWAY_ALONE", {"fallbacks": run("claude"), "limit_s": 0.1}):
        assert start_asks_gateway_alone.holds() is False


@pytest.mark.feature("start-asks-gateway-alone")
def test_the_check_refuses_two_waits_in_one_start() -> None:
    with patch.object(core, "START_LATE_TTL_S", 0.0):
        assert start_asks_gateway_alone.holds() is False


@pytest.mark.feature("start-asks-gateway-alone")
def test_the_check_refuses_a_late_start_question_that_marks_the_gateway_down() -> None:
    with patch.object(down_cache, "START_LATE", down_cache.API_DOWN):
        assert start_asks_gateway_alone.holds() is False

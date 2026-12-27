from importlib import import_module

import pytest

from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("copilot-role-home")
def test_the_registered_check_reads_a_rendered_role_in_a_new_process() -> None:
    assert "copilot-role-home" in fresh_proof.CHECKS
    check = import_module("scripts.feature_checks.copilot_role_home")
    assert fresh_proof.CHECKS["copilot-role-home"] is check.read
    assert check.read() is True

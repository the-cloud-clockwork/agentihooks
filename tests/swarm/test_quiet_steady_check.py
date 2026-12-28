"""The live check of steady work answers no once the hook notes nothing or a declared wait leaves the flag."""

from typing import Any
from unittest.mock import patch

import pytest

from hooks.context import swarm_heartbeat
from scripts.feature_checks import quiet_steady_work
from scripts.gates import quiet
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("quiet-gate-knows-steady-work")
@pytest.mark.parametrize(("owner", "name"), [(swarm_heartbeat, "worked"), (quiet, "lift")])
def test_the_steady_work_check_fails_once_work_is_not_noted_or_a_wait_leaves_the_flag(owner: Any, name: str) -> None:
    assert fresh_proof.CHECKS["quiet-gate-knows-steady-work"] is quiet_steady_work.known
    assert quiet_steady_work.known()
    with patch.object(owner, name, lambda *given: None):
        assert not quiet_steady_work.known()

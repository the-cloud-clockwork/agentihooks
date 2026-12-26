"""The live check of a ruling on two machines answers no once the verdict stays behind or a refusal gives way without
one."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import intent_ruling_machines
from scripts.gates import plan_verdicts
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("intent-ruling-every-machine")
@pytest.mark.parametrize(
    ("name", "wrong"),
    [("share", lambda *given: None), ("_replaces", lambda *given: False), ("_replaces", lambda *given: True)],
)
def test_the_ruling_check_fails_once_a_verdict_stays_behind_or_any_newer_one_counts(name: str, wrong: Any) -> None:
    assert fresh_proof.CHECKS["intent-ruling-every-machine"] is intent_ruling_machines.reached
    assert intent_ruling_machines.reached()
    with patch.object(plan_verdicts, name, wrong):
        assert not intent_ruling_machines.reached()

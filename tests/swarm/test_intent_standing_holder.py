from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import intent_standing_holder
from scripts.gates import intent
from scripts.gates.base import Decision
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("intent-standing-holder")
def test_the_fresh_check_detects_stale_reuse_and_an_unconditional_bypass() -> None:
    assert fresh_proof.CHECKS["intent-standing-holder"] is intent_standing_holder.reached
    assert intent_standing_holder.reached()

    def stale(state: Any, who: Any) -> Any:
        return state.read(who.task)

    with patch.object(intent, "_standing", stale):
        assert not intent_standing_holder.reached()
    with patch.object(intent.IntentGate, "decide", return_value=Decision()):
        assert not intent_standing_holder.reached()
    with patch.object(intent, "_same_holder", return_value=True):
        assert not intent_standing_holder.reached()

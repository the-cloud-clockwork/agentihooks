"""The live check of the carried intent verdict answers no once it stays on the tick's machine or outlives its head."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import intent_verdict_hives
from scripts.gates import intent_carry
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("intent-verdict-reaches-hives")
@pytest.mark.parametrize(
    ("name", "wrong"),
    [
        ("publish", lambda *given: None),
        ("keep", lambda *given: None),
        ("COPY_LASTS_MS", 60 * 60_000),
    ],
)
def test_the_intent_verdict_check_fails_once_a_verdict_stays_behind_or_an_old_copy_counts(
    name: str, wrong: Any
) -> None:
    assert fresh_proof.CHECKS["intent-verdict-over-hives"] is intent_verdict_hives.reached
    assert intent_verdict_hives.reached()
    with patch.object(intent_carry, name, wrong):
        assert not intent_verdict_hives.reached()

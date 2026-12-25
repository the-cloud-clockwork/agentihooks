from unittest.mock import patch

import pytest

from scripts import ci_prepush
from scripts.ci_prepush import fresh_checks_proof
from scripts.feature_checks import prepush_fresh_checks
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_the_check_fails_once_the_step_is_gone_or_refuses_none_or_every_landing() -> None:
    assert prepush_fresh_checks.waits()
    with patch.object(ci_prepush, "_fresh_checks_step", return_value=[]):
        assert not prepush_fresh_checks.waits()
    for said in ("", "refused"):
        with patch.object(fresh_checks_proof, "refusal", return_value=said):
            assert not prepush_fresh_checks.waits()


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize("waits", [True, False])
def test_the_registered_fresh_checks_check_answers_with_the_landing_gate(waits: bool) -> None:
    with patch.object(prepush_fresh_checks, "waits", return_value=waits):
        assert fresh_proof.CHECKS["prepush-fresh-checks"]() is waits

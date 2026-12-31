from unittest.mock import patch

import pytest

from scripts import ci_prepush, feature_map
from scripts.feature_checks import prepush_rule_owner
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepush-rule-ownership")
def test_the_registered_check_fails_once_the_stage_is_gone_or_refuses_no_rule_or_every_rule() -> None:
    check = fresh_proof.CHECKS["prepush-rule-owner"]
    assert check is prepush_rule_owner.refuses
    assert check()
    with patch.object(ci_prepush, "_feature_step", return_value=[]):
        assert prepush_rule_owner.verdict(owned=False) == "no step"
        assert not check()
    with patch.object(feature_map, "_rule_coverage"):
        assert not check()
    with patch.object(feature_map, "_rule_coverage", side_effect=ValueError(prepush_rule_owner.REFUSED)):
        assert not check()

from unittest.mock import patch

import pytest

from scripts import ci_prepush, ci_runner_classes
from scripts.feature_checks import prepush_runner_classes
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepush-runner-policy")
def test_the_registered_check_fails_once_the_step_is_gone_or_the_policy_refuses_none_or_every_push() -> None:
    check = fresh_proof.CHECKS["prepush-runner-classes"]
    assert check is prepush_runner_classes.refuses
    assert check()
    with patch.object(ci_prepush, "_runner_classes_step", return_value=[]):
        assert not check()
    for problems in ([], ["refused"]):
        with patch.object(ci_runner_classes, "check", return_value=problems):
            assert not check()

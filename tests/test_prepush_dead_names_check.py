from unittest.mock import patch

import pytest

from scripts import ci_prepush
from scripts.ci_prepush import dead_names
from scripts.feature_checks import prepush_dead_names
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepush-dead-code-list")
def test_the_registered_check_fails_once_the_step_is_gone_or_refuses_none_or_every_removal() -> None:
    check = fresh_proof.CHECKS["prepush-dead-names"]
    assert check is prepush_dead_names.refuses
    assert check()
    with patch.object(ci_prepush, "_dead_names_step", return_value=[]):
        assert not check()
    with patch.object(dead_names, "_unused", return_value=set()):
        assert not check()
    with patch.object(dead_names, "_used", return_value=[]):
        assert not check()

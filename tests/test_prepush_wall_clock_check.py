from unittest.mock import patch

import pytest

from scripts import ci_prepush, ci_wall_clock
from scripts.feature_checks import prepush_wall_clock
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepush-wall-clock-markers")
def test_the_registered_check_fails_once_the_step_is_gone_or_refuses_none_or_every_test() -> None:
    check = fresh_proof.CHECKS["prepush-wall-clock"]
    assert check is prepush_wall_clock.refuses
    assert check()
    with patch.object(ci_prepush, "_wall_clock_step", return_value=[]):
        assert not check()
    for marked in (True, False):
        with patch.object(ci_wall_clock, "marked", return_value=marked):
            assert not check()

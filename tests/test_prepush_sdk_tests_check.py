from unittest.mock import patch

import pytest

from scripts import ci_prepush
from scripts.ci_prepush import sdk_tests
from scripts.feature_checks import prepush_sdk_tests
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepush-sdk-tests")
def test_the_registered_check_fails_once_the_step_is_gone_or_refuses_none_or_every_test() -> None:
    check = fresh_proof.CHECKS["prepush-sdk-tests"]
    assert check is prepush_sdk_tests.refuses
    assert check()
    with patch.object(ci_prepush, "_sdk_tests_step", return_value=[]):
        assert not check()
    for heavy in (True, False):
        with patch.object(sdk_tests, "loads_heavy", return_value=heavy):
            assert not check()

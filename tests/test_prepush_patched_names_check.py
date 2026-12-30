from unittest.mock import patch

import pytest

from scripts import ci_patched_names, ci_prepush
from scripts.feature_checks import prepush_patched_names
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepush-patched-names")
def test_the_registered_check_fails_once_the_step_is_gone_or_refuses_none_or_any_module_of_the_name() -> None:
    check = fresh_proof.CHECKS["prepush-patched-names"]
    assert check is prepush_patched_names.refuses
    assert check()
    with patch.object(ci_prepush, "_patched_names_step", return_value=[]):
        assert not check()
    with patch.object(ci_patched_names, "_taken", return_value=set()):
        assert not check()
    with patch.object(ci_patched_names, "_home", return_value="scripts.gates.tool"):
        assert not check()
    with patch.object(ci_patched_names, "_rows", return_value=iter(())):
        assert not check()

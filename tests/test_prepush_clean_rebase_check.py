from unittest.mock import patch

import pytest

from scripts import ci_prepush
from scripts.feature_checks import prepush_clean_rebase
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_the_registered_check_fails_once_a_landing_reuses_nothing_one_stage_less_or_everything() -> None:
    check, stages = fresh_proof.CHECKS["prepush-clean-rebase"], prepush_clean_rebase.reusable()
    assert check is prepush_clean_rebase.reuses
    assert check()
    for standing in (set[str](), stages - {ci_prepush.SIZE_STEP}, stages):
        with patch.object(ci_prepush, "_standing", return_value=standing):
            assert not check()

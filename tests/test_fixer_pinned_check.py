from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import fixer_pinned
from scripts.swarm import fixer_pin, fresh_proof


@pytest.mark.feature("promotion-fixer-closes-pinned")
def test_the_fresh_check_passes_on_this_code_and_fails_once_every_or_no_fixer_closes() -> None:
    check: Any = fresh_proof.CHECKS["promotion-fixer-closes-pinned"]
    assert check is fixer_pinned.by_a_test_only
    assert check()
    for closes in (True, False):
        with patch.object(fixer_pin.Pins, "judge", return_value=fixer_pin.Verdict(closes)):
            assert not check()

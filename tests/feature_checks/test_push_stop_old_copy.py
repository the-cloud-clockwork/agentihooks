from unittest.mock import patch

import pytest

from scripts.feature_checks import push_stop_old_copy
from scripts.feature_checks.registered.push_stop_old_copy import check


@pytest.mark.feature("push-stop-old-copy")
def test_fresh_stop_with_old_copy_preserves_unpublished_work() -> None:
    assert check is push_stop_old_copy.holds
    assert check()


@pytest.mark.feature("push-stop-old-copy")
@pytest.mark.parametrize("repair", ["covered_copy", "PushStop.waiting_run"])
def test_fresh_check_detects_either_missing_repair(repair: str) -> None:
    value = False if repair == "covered_copy" else ""
    with patch(f"scripts.gates.push_stop.{repair}", return_value=value):
        assert not check()

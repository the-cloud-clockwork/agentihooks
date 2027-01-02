from unittest.mock import patch

import pytest

from hooks.context import serena_edit_guard
from hooks.hook_manager import BlockAction
from scripts.feature_checks.register import Register


@pytest.mark.feature("inherited-worktree-python-deletion")
def test_registered_check_observes_successor_allowance_and_foreign_refusal() -> None:
    check = Register()["inherited-worktree-python-deletion"]
    assert check()
    with patch.object(serena_edit_guard, "check", side_effect=BlockAction("old guard")):
        assert not check()
    with patch.object(serena_edit_guard, "check", return_value=None):
        assert not check()

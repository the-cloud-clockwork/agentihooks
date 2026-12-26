"""The fresh session check of the block answers no once a missed answer ends it or a silent step goes unnamed."""

import importlib
from collections.abc import Callable
from unittest.mock import patch

import pytest

from scripts.storage.errors import StoreGone, StoreSilent
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.feature("block-survives-silent-store")]
CHECK = "block-survives-silent-store"


def ends_at_the_first_miss(step: Callable[[], object], _: float) -> bool:
    step()
    return True


def names_nothing(step: Callable[[], object], _: float) -> bool:
    for _try in range(2):
        try:
            step()
            break
        except (StoreGone, StoreSilent):
            continue
    return True


@pytest.mark.parametrize("broken", [ends_at_the_first_miss, names_nothing])
def test_the_check_fails_once_a_missed_answer_ends_the_block_or_a_silent_step_goes_unnamed(
    broken: Callable[[Callable[[], object], float], bool],
) -> None:
    after_save = importlib.import_module("scripts.swarm.after_save")
    check = importlib.import_module("scripts.feature_checks.close_silent_store")
    assert fresh_proof.CHECKS[CHECK] is check.block_survives
    assert check.block_survives() is True
    with patch.object(after_save, "_taken", broken):
        assert check.block_survives() is False

"""The fresh session check of the close answers no once a missed answer ends it or a silent step goes unnamed."""

import importlib
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "close-survives-silent-store"


def ends_at_the_first_miss(steps: list[tuple[str, Callable[[], object]]]) -> dict[str, str]:
    for _, step in steps:
        step()
    return {}


def names_nothing(steps: list[tuple[str, Callable[[], object]]]) -> dict[str, str]:
    from scripts.storage.errors import StoreGone, StoreSilent

    for _, step in steps:
        for _ in range(2):
            try:
                step()
                break
            except (StoreGone, StoreSilent):
                continue
    return {}


@pytest.mark.feature("close-survives-silent-store")
@pytest.mark.parametrize("broken", [ends_at_the_first_miss, names_nothing])
def test_the_check_fails_once_a_missed_answer_ends_the_close_or_a_silent_step_goes_unnamed(
    broken: Callable[..., Any],
) -> None:
    after_save = importlib.import_module("scripts.swarm.after_save")
    check = importlib.import_module("scripts.feature_checks.close_silent_store")
    assert fresh_proof.CHECKS[CHECK] is check.survives
    assert check.survives() is True
    with patch.object(after_save, "run", broken):
        assert check.survives() is False

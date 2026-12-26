"""The fresh session check of the old lab build answers no once the finding never stands or never clears."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import lab_build_behind
from scripts.swarm import fresh_proof
from scripts.swarm.health import lab_build


def silent(store: Any, slug: str, now_ms: int) -> list[Any]:
    return []


def stuck(store: Any, slug: str, now_ms: int) -> list[Any]:
    return [slug]


@pytest.mark.feature("lab-build-behind")
@pytest.mark.parametrize("broken", [silent, stuck])
def test_the_registered_check_fails_once_an_old_build_is_untold_or_never_clears(broken: Any) -> None:
    assert fresh_proof.CHECKS["lab-build-behind"] is lab_build_behind.told
    assert lab_build_behind.told() is True
    with patch.object(lab_build, "findings", broken):
        assert lab_build_behind.told() is False

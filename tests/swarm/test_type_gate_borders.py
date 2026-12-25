from unittest.mock import patch

import pytest

from scripts import type_gate
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("type-gate-one-context")
def test_the_borders_check_fails_once_the_runs_follow_the_number_of_sources() -> None:
    def even(files: list[str]) -> list[list[str]]:
        size = -(-len(files) // -(-len(files) // 100))
        return [files[start : start + size] for start in range(0, len(files), size)]

    check = fresh_proof.CHECKS["type-gate-borders"]
    assert check()
    with patch.object(type_gate, "runs", even):
        assert not check()

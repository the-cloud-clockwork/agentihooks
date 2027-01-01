"""The registered check of a dev head's required check fails once a mutation gate decides it again, a unit another gate
shares with a mutation gate stops deciding it, or a pull request stops requiring its mutation gates."""

from unittest.mock import patch

import pytest

from scripts.ci_lab import github_gate
from scripts.ci_lab.grade_state import State
from scripts.feature_checks import lab_required_beside
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _none(state: State) -> frozenset[str]:
    return frozenset()


def _every_tier(state: State) -> frozenset[str]:
    return github_gate.MUTATION_JOBS & state.gates.keys()


def _subtracted(state: State) -> list[str]:
    left = {ref for gate in github_gate.beside(state) for ref in state.gates.get(gate, ())}
    return [ref for ref in state.units if ref not in left]


@pytest.mark.feature("lab-required-mutation-beside")
def test_the_required_beside_check_fails_once_a_mutation_gate_decides_or_a_shared_unit_does_not() -> None:
    check = lab_required_beside.beside
    assert fresh_proof.CHECKS["lab-required-mutation-beside"] is check
    assert check()
    with patch.object(github_gate, "beside", _none):
        assert not check()
    with patch.object(github_gate, "beside", _every_tier):
        assert not check()
    with patch.object(github_gate, "deciding", _subtracted):
        assert not check()

"""The live check of the gate's reuse answers no once a changed constant reaches nobody, or everybody."""

import pytest

from scripts import dep_names
from scripts.feature_checks import gate_reuse_marks
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("gate-follows-changed-names")
def test_the_registered_check_sees_the_reader_of_a_changed_constant_rerun_alone() -> None:
    assert fresh_proof.CHECKS["gate-reuses-unmarked-tests"] is gate_reuse_marks.precise
    assert gate_reuse_marks.precise()


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize("found", [set[str](), {gate_reuse_marks.READER, gate_reuse_marks.OTHER}])
def test_the_registered_check_fails_once_the_reader_is_missed_or_every_test_reruns(
    monkeypatch: pytest.MonkeyPatch, found: set[str]
) -> None:
    monkeypatch.setattr(dep_names, "readers", lambda *_: found)
    assert not gate_reuse_marks.precise()

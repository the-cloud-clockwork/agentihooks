"""The live check of the followed file type table answers no once a change is missed, or reruns everybody."""

from typing import Any

import pytest

from scripts import dep_manifest
from scripts.feature_checks import gate_type_table
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("dep-follows-the-file-type-table")
def test_the_registered_check_sees_the_reader_of_a_changed_table_rerun_alone() -> None:
    assert fresh_proof.CHECKS["gate-type-table"] is gate_type_table.followed
    assert gate_type_table.followed()


@pytest.mark.feature("dep-follows-the-file-type-table")
@pytest.mark.parametrize("found", [set[str](), {gate_type_table.READER, gate_type_table.OTHER}])
def test_the_registered_check_fails_once_a_change_is_missed_or_every_test_reruns(
    monkeypatch: pytest.MonkeyPatch, found: set[str]
) -> None:
    def answer(*_: Any) -> set[str]:
        return found

    monkeypatch.setattr(dep_manifest, "outdated", answer)
    assert not gate_type_table.followed()

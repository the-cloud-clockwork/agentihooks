"""The fresh session check of the planner's recorded readers fails once the planner loses either of its answers."""

from typing import Any

import pytest

from scripts import dep_manifest
from scripts.feature_checks import planner_outside_readers
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("planner-names-outside-python-readers")
def test_the_registered_check_sees_only_the_recorded_readers_named() -> None:
    assert fresh_proof.CHECKS["planner-outside-readers"] is planner_outside_readers.kept
    assert planner_outside_readers.kept()


@pytest.mark.feature("planner-names-outside-python-readers")
def test_the_registered_check_fails_once_every_such_file_names_every_test(monkeypatch: pytest.MonkeyPatch) -> None:
    def none(*_: Any) -> dict[str, set[str]]:
        return {}

    monkeypatch.setattr(dep_manifest, "_outside_edits", none)
    assert not planner_outside_readers.kept()


@pytest.mark.feature("planner-names-outside-python-readers")
def test_the_registered_check_fails_once_an_unrecorded_file_names_no_test(monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(*_: Any) -> bool:
        return False

    monkeypatch.setattr(dep_manifest, "global_input", silent)
    assert not planner_outside_readers.kept()

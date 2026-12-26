"""The live check of the gate's record answers no once every file under .github voids it, or none does."""

import pytest

from scripts import dep_manifest
from scripts.feature_checks import gate_record_kept
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "gate-record-outlives-owners"


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_the_registered_check_sees_the_record_outlive_a_changed_owners_file() -> None:
    assert fresh_proof.CHECKS[CHECK] is gate_record_kept.kept
    assert gate_record_kept.kept()


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_the_registered_check_fails_once_every_github_file_voids_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dep_manifest, "Changes", lambda items, _: list(items))
    assert not gate_record_kept.kept()


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_the_registered_check_fails_once_an_installed_file_no_longer_voids_the_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    changes = dep_manifest.Changes
    monkeypatch.setattr(dep_manifest, "GLOBAL_FILES", set[str]())
    monkeypatch.setattr(dep_manifest, "Changes", lambda items, _: changes(items, frozenset()))
    assert not gate_record_kept.kept()

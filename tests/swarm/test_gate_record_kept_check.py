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
    monkeypatch.setattr(dep_manifest, "GLOBAL_FILES", {gate_record_kept.OWNERS, gate_record_kept.LOCK})
    assert not gate_record_kept.kept()


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_the_registered_check_fails_once_an_installed_file_no_longer_voids_the_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Unused(dep_manifest.Changes):
        def __init__(self, items: list[dep_manifest.Change], _: frozenset[str]) -> None:
            super().__init__(items, frozenset())

    monkeypatch.setattr(dep_manifest, "GLOBAL_FILES", set[str]())
    monkeypatch.setattr(dep_manifest, "Changes", Unused)
    assert not gate_record_kept.kept()


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_the_registered_check_sees_the_record_outlive_a_changed_deciding_job() -> None:
    assert fresh_proof.CHECKS["gate-record-outlives-deciding-jobs"] is gate_record_kept.kept_past_deciding_jobs
    assert gate_record_kept.kept_past_deciding_jobs()


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
@pytest.mark.parametrize("counted", [set[str](), {"unit", "split", "select", "admission"}], ids=["none", "every-need"])
def test_the_registered_check_fails_once_every_job_or_none_voids_the_record(
    monkeypatch: pytest.MonkeyPatch, counted: set[str]
) -> None:
    monkeypatch.setattr(dep_manifest, "producers", lambda *_: counted)
    assert not gate_record_kept.kept_past_deciding_jobs()

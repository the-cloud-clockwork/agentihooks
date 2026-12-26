"""The live check of missing helpers answers no once the record forgets one or its appearance reruns every test."""

from typing import Any

import pytest

from scripts import dep_manifest
from scripts.feature_checks import gate_missing_helper
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("missing-helper-reruns-its-askers")
def test_the_registered_check_sees_the_asker_rerun_alone() -> None:
    assert fresh_proof.CHECKS["gate-notices-missing-helper"] is gate_missing_helper.noticed
    assert gate_missing_helper.noticed()


@pytest.mark.feature("missing-helper-reruns-its-askers")
@pytest.mark.parametrize("hit", [set[str](), {gate_missing_helper.ASKED, gate_missing_helper.OTHER}])
def test_the_registered_check_fails_once_the_asker_is_missed_or_every_test_reruns(
    monkeypatch: pytest.MonkeyPatch, hit: set[str]
) -> None:
    def judged(manifest: dict[str, Any], changed: list[Any]) -> tuple[set[str], str | None]:
        return hit, None

    monkeypatch.setattr(dep_manifest, "invalidated", judged)
    assert not gate_missing_helper.noticed()


@pytest.mark.feature("missing-document-reruns-its-askers")
def test_the_registered_document_check_sees_the_asker_rerun_alone() -> None:
    assert fresh_proof.CHECKS["gate-notices-missing-document"] is gate_missing_helper.document_noticed
    assert gate_missing_helper.document_noticed()


@pytest.mark.feature("missing-document-reruns-its-askers")
@pytest.mark.parametrize("hit", [set[str](), {gate_missing_helper.ASKED, gate_missing_helper.OTHER}])
def test_the_registered_document_check_fails_once_the_asker_is_missed_or_every_test_reruns(
    monkeypatch: pytest.MonkeyPatch, hit: set[str]
) -> None:
    def judged(manifest: dict[str, Any], changed: list[Any]) -> tuple[set[str], str | None]:
        return hit, None

    monkeypatch.setattr(dep_manifest, "invalidated", judged)
    assert not gate_missing_helper.document_noticed()


@pytest.mark.feature("second-missing-file-reruns-its-asker")
def test_the_registered_second_file_check_sees_the_asker_rerun_for_each_file() -> None:
    assert fresh_proof.CHECKS["gate-notices-second-missing-file"] is gate_missing_helper.second_file_noticed
    assert gate_missing_helper.second_file_noticed()


@pytest.mark.feature("second-missing-file-reruns-its-asker")
def test_the_registered_second_file_check_fails_once_a_record_keeps_only_the_first_mark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    merge = dep_manifest.merge

    def first_only(parts: list[dict[str, Any]], commit: str, environment: str) -> dict[str, Any]:
        record = merge(parts, commit, environment)
        for found in record["tests"].values():
            found["reasons"] = found.get("reasons", [])[:1]
        return record

    monkeypatch.setattr(dep_manifest, "merge", first_only)
    assert not gate_missing_helper.second_file_noticed()

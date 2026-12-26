"""The fresh session check that the parts of the test dependency record merge into one whole record or into none."""

from pathlib import Path
from typing import Any

import pytest

from scripts import dep_manifest
from scripts.feature_checks import manifest_parts_merged
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "manifest-parts-merged"


@pytest.mark.feature("manifest-shard-parts")
def test_the_parts_check_passes_and_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS[CHECK] is manifest_parts_merged.whole_or_none
    assert manifest_parts_merged.whole_or_none()
    assert capsys.readouterr() == ("", "")


@pytest.mark.feature("manifest-shard-parts")
def test_the_parts_check_fails_once_a_missing_part_still_makes_a_record(monkeypatch: pytest.MonkeyPatch) -> None:
    merged = dep_manifest._merge_parts

    def lenient(folder: Path, _least: int, commit: str, environment: str) -> dict[str, Any] | str:
        return merged(folder, 1, commit, environment)

    monkeypatch.setattr(dep_manifest, "_merge_parts", lenient)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("manifest-shard-parts")
def test_the_parts_check_fails_once_the_merge_loses_a_part(monkeypatch: pytest.MonkeyPatch) -> None:
    merge = dep_manifest.merge

    def first_only(parts: list[dict[str, Any]], commit: str, environment: str) -> dict[str, Any]:
        return merge(parts[:1], commit, environment)

    monkeypatch.setattr(dep_manifest, "merge", first_only)
    assert not fresh_proof.CHECKS[CHECK]()

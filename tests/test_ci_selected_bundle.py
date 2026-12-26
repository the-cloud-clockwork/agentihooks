import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import ci_gate_summary
from tests.test_sonar_arrivals import Service, _arrive, arrivals

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("selected-unit-records-bundle")
def test_selected_bundles_arrive_without_changing_full_unit_scope() -> None:
    assert arrivals.shard_of("durations-3.12-2-3", "selected", 2) == 2
    assert arrivals.shard_of("durations-3.12-2-3", "full", 20) is None
    assert arrivals.shard_of("durations-3.12-3-3", "selected", 2) is None


@pytest.mark.feature("selected-unit-records-bundle")
def test_a_bundle_without_coverage_ends_its_leg_and_leaves_coverage_missing(tmp_path: Path) -> None:
    class MissingCoverage(Service):
        def fetch(self, name: str, folder: Path) -> bool:
            folder.mkdir(parents=True)
            (folder / "flakes.jsonl").touch()
            return True

    left, clock = _arrive(tmp_path, MissingCoverage([{"durations-3.12-1-2": "id"}]), 1, "selected", 2, seconds=3)
    assert left == []
    assert clock.now() == 0
    assert not list(tmp_path.rglob(".coverage"))


@pytest.mark.feature("selected-unit-records-bundle")
def test_summary_counts_bundle_flakes_once_and_uses_the_newest_attempt(tmp_path: Path) -> None:
    for attempt in (2, 10):
        folder = tmp_path / f"durations-3.12-1-{attempt}"
        folder.mkdir()
        (folder / "durations.json").write_text(json.dumps({"test_ok": 1, f"test_attempt_{attempt}": 1}))
        report = {"test": "test_ok", "outcome": "failed" if attempt == 2 else "flaky"}
        (folder / "flakes.jsonl").write_text(json.dumps(report) + "\n")
    assert ci_gate_summary.counts(tmp_path) == {"ran": 2, "flaky": 1, "failed": 0}


@pytest.mark.feature("selected-unit-records-bundle")
def test_summary_keeps_distinct_bundle_legs_that_share_an_attempt(tmp_path: Path) -> None:
    for leg, outcome in ((1, "flaky"), (2, "failed")):
        folder = tmp_path / f"durations-3.12-{leg}-3"
        folder.mkdir()
        (folder / "durations.json").write_text(json.dumps({"same_test": 1}))
        (folder / "flakes.jsonl").write_text(json.dumps({"test": "same_test", "outcome": outcome}) + "\n")
    assert ci_gate_summary.counts(tmp_path) == {"ran": 2, "flaky": 1, "failed": 1}


@pytest.mark.feature("selected-unit-records-bundle")
def test_summary_does_not_resurrect_a_flake_missing_from_the_newest_bundle(tmp_path: Path) -> None:
    old = tmp_path / "durations-3.12-1-1"
    old.mkdir()
    (old / "flakes.jsonl").write_text(json.dumps({"test": "old", "outcome": "failed"}) + "\n")
    newest = tmp_path / "durations-3.12-1-2"
    newest.mkdir()
    (newest / "durations.json").write_text(json.dumps({"new": 1}))
    assert ci_gate_summary.counts(tmp_path) == {"ran": 1, "flaky": 0, "failed": 0}


@pytest.mark.feature("selected-unit-records-bundle")
def test_sonar_normalizes_the_newest_bundle_without_losing_legacy_coverage(tmp_path: Path) -> None:
    out = tmp_path / ".coverage-shards"
    for name in ("branch-coverage-3.12-1-1", "durations-3.12-1-2", "branch-coverage-3.12-2-1"):
        folder = out / name
        folder.mkdir(parents=True)
        (folder / ".coverage").write_text(name)
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    step = next(
        step
        for step in workflow["jobs"]["sonar"]["steps"]
        if step.get("name") == "Take each selected leg's latest branch coverage"
    )
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", step["run"]], cwd=tmp_path, env={**os.environ, "COUNT": "2"}, check=True
    )
    assert (out / "coverage-3.12-1/.coverage").read_text() == "durations-3.12-1-2"
    assert (out / "coverage-3.12-2/.coverage").read_text() == "branch-coverage-3.12-2-1"

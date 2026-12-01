import argparse
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_branch_coverage, ci_branch_plan, ci_gate_summary
from tests.test_ci_branch_plan import ENVIRONMENT, PULL, _record, _run
from tests.test_ci_branch_reuse_workflow import _evaluate
from tests.test_sonar_arrivals import Service, _arrive, arrivals

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("selected-unit-records-bundle")
def test_selected_legs_publish_every_record_in_one_cancel_safe_upload() -> None:
    steps = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["unit-selected"]["steps"]
    uploads = [step for step in steps if step.get("uses") == "./.github/actions/retry-upload"]
    assert len(uploads) == 1
    upload = uploads[0]
    assert (
        upload["with"]["name"] == "durations-${{ matrix.python-version }}-${{ matrix.leg }}-${{ github.run_attempt }}"
    )
    paths = upload["with"]["path"].splitlines()
    assert {
        ".coverage",
        ".coverage.*",
        "record.json",
        "durations.json",
        "elapsed.json",
        "flakes.jsonl",
        "coverage-attempt",
        "js-coverage/",
    } <= set(paths)
    assert "always()" in upload["if"]
    assert upload["with"]["after-cancel"] is True
    assert upload["with"]["include-hidden-files"] is True
    assert upload["with"]["retention-days"] == 14


@pytest.mark.feature("selected-bundle-review-regressions")
def test_selected_records_use_the_artifact_attempt_without_a_stamp(tmp_path: Path) -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    steps = workflow["jobs"]["unit-selected"]["steps"]
    upload = next(step for step in steps if step.get("name") == "Upload selected test records")
    prepare = steps[steps.index(upload) - 1]
    assert "coverage-attempt" not in upload["with"]["path"].splitlines()
    assert "coverage-attempt" not in prepare["run"]
    normalize = next(
        step
        for step in workflow["jobs"]["sonar"]["steps"]
        if step.get("name") == "Take each selected leg's latest branch coverage"
    )
    assert "coverage-attempt" not in normalize["run"]
    assert prepare["if"] == upload["if"]
    (tmp_path / "branch-record").mkdir()
    (tmp_path / "branch-record/record.json").write_text('{"attempt":3}')
    (tmp_path / ".coverage").write_text("database")
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", prepare["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_RUN_ATTEMPT": "3"},
        check=True,
    )
    assert (tmp_path / "record.json").read_text() == '{"attempt":3}'
    assert not (tmp_path / "coverage-attempt").exists()


@pytest.mark.feature("selected-unit-records-bundle")
@pytest.mark.parametrize(
    ("cancelled", "outcome", "expected"),
    [
        (False, "skipped", True),
        (False, "", True),
        (False, "success", True),
        (True, "skipped", False),
        (True, "", False),
        (True, "cancelled", True),
    ],
)
def test_selected_legs_publish_a_terminal_bundle_after_preparation_failure(
    cancelled: bool, outcome: str, expected: bool
) -> None:
    steps = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["unit-selected"]["steps"]
    for name in ("Stamp coverage with its attempt", "Upload selected test records"):
        step = next(step for step in steps if step.get("name") == name)
        condition = (
            step["if"]
            .removeprefix("always() && ")
            .replace("!cancelled()", "('yes' == 'no')" if cancelled else "('yes' == 'yes')")
        )
        assert _evaluate(condition, {"matrix.python-version": "3.12", "steps.tests.outcome": outcome}) is expected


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
def test_branch_planning_accepts_bundles_and_historical_records(monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = {"name": "durations-3.12-1-1", "expired": False, "id": 1}
    legacy = {"name": "branch-record-3.12-2-1", "expired": False, "id": 2}

    def paged(endpoint: str, key: str) -> tuple[list[dict[str, Any]], int]:
        if key == "artifacts":
            return [bundle, legacy], 1
        return [
            {
                "name": f"unit-selected (3.12, {leg})",
                "run_attempt": 1,
                "steps": [{"name": "Run the selected tests", "status": "completed", "conclusion": "success"}],
            }
            for leg in (1, 2)
        ], 1

    monkeypatch.setattr(ci_branch_plan, "_paged", paged)
    items, required, _ = ci_branch_plan._listing("actions", {"id": 7, "run_attempt": 1})
    assert items == [bundle, legacy]
    assert required == {bundle["name"], legacy["name"]}
    run = _run(7)
    record = _record(run, "a" * 40)
    args = argparse.Namespace(pull=PULL, environment=ENVIRONMENT)
    assert ci_branch_plan._invalid(record, bundle["name"], run, args) is None
    assert (
        ci_branch_plan._invalid(record, "durations-3.12-1-2", run, args)
        == "its leg and attempt do not match the artifact"
    )


@pytest.mark.feature("selected-unit-records-bundle")
def test_a_missing_branch_record_warning_names_legacy_and_bundled_records(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run(7)
    monkeypatch.setattr(ci_branch_plan, "_settled", lambda actions, args: ([run], 1))
    monkeypatch.setattr(ci_branch_plan, "_listing", lambda actions, prior: ([], {"branch-record-3.12-1-1"}, 1))
    assert ci_branch_plan.considered(argparse.Namespace(repository="owner/repo")) == ([], set())
    warning = capsys.readouterr().out
    assert "branch-record-3.12-1-1" in warning
    assert "durations-3.12-1-1" in warning


@pytest.mark.feature("selected-unit-records-bundle")
def test_branch_coverage_reads_only_the_requested_attempt_of_bundles_and_legacy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    items = [
        {"id": 1, "name": "durations-3.12-1-1", "expired": False},
        {"id": 2, "name": "durations-3.12-1-2", "expired": False},
        {"id": 3, "name": "branch-coverage-3.12-2-2", "expired": False},
        {"id": 4, "name": "durations-3.12-3-2", "expired": True},
        {"id": 5, "name": "durations-3.12-4", "expired": False},
    ]
    monkeypatch.setattr(ci_branch_coverage, "_api", lambda endpoint: json.dumps({"artifacts": items}).encode())
    assert ci_branch_coverage.artifacts("owner/repo", 7, 2) == items[1:3]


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

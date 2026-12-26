import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import __main__ as cli
from scripts.ci_lab import audit_compare, scheduler
from scripts.ci_lab.grade_hash import closed_fields
from tests.ci_lab.test_audit_runtime import RUN, Harness, graded_before_the_times_moved
from tests.ci_lab.test_scheduler import FIRST_TEST, OTHER_TEST


def _store(harness: Harness, run: str, **changed: Any) -> None:
    state = replace(harness.source, run=run, **changed)
    harness.client.hset(scheduler.GRADES + run, mapping=closed_fields(asdict(state)))


@pytest.mark.feature("lab-audit-compare")
@pytest.mark.parametrize("named", [True, False])
def test_a_push_grade_holds_the_units_its_own_times_cut_and_nothing_is_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], named: bool
) -> None:
    harness, environ = graded_before_the_times_moved(tmp_path, monkeypatch)
    keys, stored = sorted(harness.client.keys("*")), harness.objects.keys("lab/")
    argv = ["--run", RUN] if named else []
    assert audit_compare.main(argv, {**environ, scheduler.REPOSITORY: f"{harness.source.repo}.git"}) == 0
    assert json.loads(capsys.readouterr().out) == {
        "run": RUN,
        "head": harness.source.head,
        "units": len(harness.units),
        "tests": 3,
        "times": harness.source.times,
        "moved": len([FIRST_TEST, OTHER_TEST]),
    }
    assert harness.queue.pending() == []
    assert (sorted(harness.client.keys("*")), harness.objects.keys("lab/")) == (keys, stored)


@pytest.mark.feature("lab-audit-compare")
def test_a_grade_that_lacks_a_unit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness, environ = graded_before_the_times_moved(tmp_path, monkeypatch)
    lost = next(ref for ref in harness.source.units if ref.startswith("test:"))
    harness.client.delete(scheduler.GRADES + RUN)
    _store(harness, RUN, units={ref: slot for ref, slot in harness.source.units.items() if ref != lost})
    assert audit_compare.main(["--repo", harness.source.repo], environ) == 2
    assert capsys.readouterr().err == "audit source does not hold the complete suite\n"


@pytest.mark.feature("lab-audit-compare")
def test_the_newest_finished_push_to_dev_is_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    harness, _ = graded_before_the_times_moved(tmp_path, monkeypatch)
    others: list[dict[str, Any]] = [
        {"started_ms": 4},
        {"lane": "engineer-1"},
        {"tier": 2},
        {"repo": "https://github.com/other/name"},
        {"conclusion": ""},
        {"superseded": True},
        {"promotion": "a" * 40},
    ]
    for number, changed in enumerate(others):
        _store(harness, f"grade-v1-other-{number}", **{"started_ms": 9, **changed})
    assert audit_compare.newest(harness.client, harness.source.repo) == RUN
    _store(harness, "grade-v1-later", started_ms=6, conclusion="failure")
    assert audit_compare.newest(harness.client, harness.source.repo) == "grade-v1-later"
    with pytest.raises(ValueError, match="^no finished grade of a push to dev of nobody is stored$"):
        audit_compare.newest(harness.client, "nobody")


@pytest.mark.feature("lab-audit-compare")
def test_a_named_grade_that_is_not_stored_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness, environ = graded_before_the_times_moved(tmp_path, monkeypatch)
    assert audit_compare.main(["--run", "gone", "--repo", harness.source.repo], environ) == 2
    assert capsys.readouterr().err == "audit source grade is missing\n"


@pytest.mark.feature("lab-audit-compare")
def test_a_named_grade_of_another_repository_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness, environ = graded_before_the_times_moved(tmp_path, monkeypatch)
    other = "https://github.com/other/name.git"
    assert audit_compare.main(["--run", RUN, "--repo", other], environ) == 2
    assert capsys.readouterr().err == f"grade {RUN} is of {harness.source.repo}, not of {other}\n"


@pytest.mark.feature("lab-audit-compare")
def test_the_lab_command_line_runs_the_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(argv: Sequence[str], environ: Mapping[str, str]) -> int:
        assert (list(argv), environ) == (["--run", "one"], {"MARK": "compare"})
        return 17

    monkeypatch.setattr(audit_compare, "main", run)
    assert cli.main(["audit-compare", "--run", "one"], {"MARK": "compare"}) == 17
    assert "audit-compare" in cli.NEED_STORE

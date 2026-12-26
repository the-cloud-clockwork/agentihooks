"""The fresh session check of the graded commit answers no when any one reader of the CI lab takes the tip of dev."""

from types import ModuleType
from typing import Any

import pytest

from scripts.ci_lab import gate_runs, manifests, shadow_report
from scripts.feature_checks import lab_graded_commit
from scripts.swarm import fresh_proof

CHECK = "lab-graded-commit-read"


def tip(run: dict[str, Any]) -> str:
    """Read a run the way every reader did before: by the commit it started on."""
    return str(run["head_sha"])


@pytest.mark.feature("lab-reads-graded-commit")
def test_the_registered_check_passes_on_the_installed_lab() -> None:
    assert fresh_proof.CHECKS[CHECK] is lab_graded_commit.judged
    assert lab_graded_commit.judged() is True


@pytest.mark.feature("lab-reads-graded-commit")
@pytest.mark.parametrize("reader", [shadow_report, manifests, gate_runs], ids=["report", "manifests", "inbox"])
def test_the_check_fails_when_one_reader_takes_the_tip_of_dev(
    monkeypatch: pytest.MonkeyPatch, reader: ModuleType
) -> None:
    monkeypatch.setattr(reader, "graded_head", tip)
    assert lab_graded_commit.judged() is False


@pytest.mark.feature("lab-reads-graded-commit")
def test_the_check_fails_when_the_report_takes_a_newer_run_that_graded_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(lab_graded_commit.RESERVED, "conclusion", "success")
    assert lab_graded_commit.judged() is False

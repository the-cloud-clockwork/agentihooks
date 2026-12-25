"""The live check of the waiting gate answers no once any one of its three repairs is taken out."""

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts import ci_gate_dispatch as gate
from scripts.feature_checks import gate_newest_proven
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
NAMES_A_COMMIT = '"$GITHUB_REF" == refs/heads/dev && -z "$GATE_HEAD"'


def _any_newer(repository: str, head: str, runs: list[dict[str, Any]]) -> str:
    return next((gate.graded_head(run) for run in runs), "")


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
def test_the_waiting_gate_check_passes_and_is_registered() -> None:
    assert fresh_proof.CHECKS["gate-keeps-newest-proven"] is gate_newest_proven.kept
    assert gate_newest_proven.kept()


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize(
    "newer", [lambda *_: "", _any_newer], ids=["an-older-start-replaces-it", "an-unproven-or-older-gate-holds"]
)
def test_the_check_fails_once_the_waiting_gate_is_not_kept_for_the_newest_proven_commit(
    newer: Callable[..., str],
) -> None:
    with patch.object(gate, "newer_gate", newer):
        assert not gate_newest_proven.kept()


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
@pytest.mark.parametrize("again", [True, False], ids=["always-green", "always-red"])
def test_the_check_fails_once_a_refused_start_ends_the_same_with_and_without_a_newer_round(again: bool) -> None:
    with patch.object(gate, "newer_round", lambda *_: again):
        assert not gate_newest_proven.kept()


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
@pytest.mark.parametrize(
    ("job", "old", "new"),
    [
        ("feature-suite", "    needs: admission\n", ""),
        ("tick-scale", "    needs: admission\n", ""),
        ("tick-pattern-tree", "    needs: admission\n", ""),
        ("launch-hotfix", " && needs.admission.result == 'success'", ""),
        ("mutation-probe", "!cancelled() && ", "!cancelled() || "),
        ("admission", NAMES_A_COMMIT, "-n ''"),
    ],
)
def test_the_check_fails_once_a_job_reads_the_sent_commit_before_admission_or_admission_takes_a_run_without_one(
    tmp_path: Path, job: str, old: str, new: str
) -> None:
    workflows = tmp_path / ".github/workflows"
    shutil.copytree(ROOT / ".github/workflows", workflows)
    assert gate_newest_proven.kept(tmp_path)
    text = (workflows / "test.yml").read_text()
    before, start, rest = text.partition(f"\n  {job}:\n")
    assert old in rest
    (workflows / "test.yml").write_text(before + start + rest.replace(old, new, 1))
    assert not gate_newest_proven.kept(tmp_path)

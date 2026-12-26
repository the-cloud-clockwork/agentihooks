"""The live check of the waiting gate answers no once any one of its repairs is taken out."""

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
RESERVED = ("admission", "reuse", "lab-authority", "lab-verdict", "gate-required", "test-summary")


NEWER_GATE = gate.newer_gate


def _first_only(repository: str, head: str, runs: list[dict[str, Any]]) -> str:
    return NEWER_GATE(repository, head, runs[:1])


def _older_too(repository: str, head: str, runs: list[dict[str, Any]]) -> str:
    return next((commit for run in runs if gate.graded(repository, commit := gate.graded_head(run))), "")


def _unproven_too(repository: str, head: str, runs: list[dict[str, Any]]) -> str:
    with patch.object(gate, "graded", lambda *_: True):
        return NEWER_GATE(repository, head, runs)


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
def test_the_waiting_gate_check_passes_and_is_registered() -> None:
    assert fresh_proof.CHECKS["gate-keeps-newest-proven"] is gate_newest_proven.kept
    assert gate_newest_proven.kept()


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize(
    "newer",
    [lambda *_: "", _first_only, _older_too, _unproven_too],
    ids=["an-older-start-replaces-it", "only-one-gate-is-read", "an-older-gate-holds", "an-unproven-gate-holds"],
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
        ("refresh-durations", " && needs.admission.result == 'success'", ""),
        ("lint", "!cancelled() && ", "!cancelled() || "),
        ("admission", NAMES_A_COMMIT, "-n ''"),
        ("admission", '"$GITHUB_ACTOR" != "tcc-main-ci[bot]"', "-n ''"),
        ("admission", '"$GITHUB_ACTOR" != "tcc-main-ci[bot]"', "-n x"),
        ("admission", '"$GITHUB_TRIGGERING_ACTOR" != "tcc-main-ci[bot]"', "-n ''"),
        ("admission", '&& "$graded" == "$(folder "$GITHUB_SHA")"', ""),
        *((job, " && !(github.ref == 'refs/heads/dev' && github.run_attempt == 1)", "") for job in RESERVED),
        ("queue-order", "    if: github.event_name == 'merge_group'\n", "    env: {H: '${{ inputs.head }}'}\n"),
        (
            "feature-suite",
            "    needs: admission\n    if: github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'\n"
            "    uses: ./.github/workflows/feature-suite.yml\n",
            "    uses: ./.github/workflows/probe.yml\n    with: {commit: '${{ github.event.inputs.head }}'}\n",
        ),
    ],
)
def test_the_check_fails_once_a_job_reads_the_sent_commit_before_admission_or_admission_takes_a_run_without_one(
    tmp_path: Path, job: str, old: str, new: str
) -> None:
    workflows = tmp_path / ".github/workflows"
    shutil.copytree(ROOT / ".github/workflows", workflows)
    (workflows / "probe.yml").write_text("on: {workflow_call: {inputs: {commit: {type: string}}}}\n")
    assert gate_newest_proven.kept(tmp_path)
    text = (workflows / "test.yml").read_text()
    before, start, rest = text.partition(f"\n  {job}:\n")
    assert old in rest
    (workflows / "test.yml").write_text(before + start + rest.replace(old, new, 1))
    assert not gate_newest_proven.kept(tmp_path)


@pytest.mark.feature("gate-reserved-at-the-push")
@pytest.mark.parametrize(
    ("old", "new"),
    [
        (" && github.run_attempt != 1 && 'promotion-dev'", " && 'promotion-dev'"),
        ("github.actor == 'tcc-main-ci[bot]' && github.run_attempt", "github.run_attempt"),
        (" || github.triggering_actor != 'tcc-main-ci[bot]') && 'max'", ") && 'max'"),
    ],
    ids=["a-reservation-joins-the-gate-group", "a-hand-start-joins-it", "a-hand-rerun-replaces-the-waiting-gate"],
)
def test_the_check_fails_once_the_reserved_block_is_weakened(tmp_path: Path, old: str, new: str) -> None:
    workflows = tmp_path / ".github/workflows"
    shutil.copytree(ROOT / ".github/workflows", workflows)
    text = (workflows / "test.yml").read_text()
    assert text.count(old) == 1
    (workflows / "test.yml").write_text(text.replace(old, new))
    assert not gate_newest_proven.kept(tmp_path)


@pytest.mark.feature("gate-reserved-at-the-push")
@pytest.mark.parametrize(
    "replaced",
    [{"reservations": lambda runs: []}, {"workflow_files": lambda repository, commit: "same"}],
    ids=["the-reservation-is-not-read", "the-workflow-files-are-not-compared"],
)
def test_the_check_fails_once_a_start_overlooks_the_reservation_or_its_workflow_files(
    replaced: dict[str, Callable[..., Any]],
) -> None:
    with patch.multiple(gate, **replaced), patch.object(gate.time, "sleep"):
        assert not gate_newest_proven.kept()

"""The fresh session check of the kept cluster log answers no once a key shows or the proof stops saving the log."""

from pathlib import Path

import pytest

from scripts.feature_checks import cluster_log_kept, pages_from_home
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
PROOF = (cluster_log_kept.ROOT / cluster_log_kept.SCRIPT).read_text()


@pytest.mark.feature("hive-proof-keeps-cluster-log")
def test_the_registered_check_passes_on_this_tree() -> None:
    assert fresh_proof.CHECKS["hive-proof-cluster-log"] is cluster_log_kept.kept
    assert cluster_log_kept.kept() is True


@pytest.mark.feature("hive-proof-keeps-cluster-log")
def test_a_package_without_the_proof_script_reads_it_from_dev(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pages = {cluster_log_kept.DEV: PROOF.replace(" --retain", "")}
    monkeypatch.setattr(pages_from_home, "read", pages.__getitem__)
    assert cluster_log_kept.kept(tmp_path) is False
    pages[cluster_log_kept.DEV] = PROOF
    assert cluster_log_kept.kept(tmp_path) is True


@pytest.mark.feature("hive-proof-keeps-cluster-log")
@pytest.mark.parametrize("lost", cluster_log_kept.SAVED)
def test_a_proof_that_saves_only_one_log_fails_the_check(lost: str) -> None:
    assert cluster_log_kept.saves(PROOF) is True
    assert cluster_log_kept.saves(PROOF.replace(lost, "")) is False


@pytest.mark.feature("hive-proof-keeps-cluster-log")
def test_a_proof_with_no_start_through_the_helper_fails_the_check() -> None:
    assert cluster_log_kept.saves(PROOF.replace(cluster_log_kept.HELPER, "other.sh")) is False


@pytest.mark.feature("hive-proof-failed-start-ends-at-once")
def test_the_registered_check_of_a_failed_start_passes_on_this_tree() -> None:
    assert fresh_proof.CHECKS["hive-proof-failed-start"] is cluster_log_kept.ends_at_once
    assert cluster_log_kept.ends_at_once() is True


@pytest.mark.feature("hive-proof-failed-start-ends-at-once")
@pytest.mark.parametrize("lost", cluster_log_kept.ENDS)
def test_a_proof_that_loses_a_part_of_the_early_end_fails_the_check(
    lost: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pages_from_home, "read", {cluster_log_kept.DEV: PROOF.replace(lost, "")}.__getitem__)
    assert cluster_log_kept.ends_at_once(tmp_path) is False


@pytest.mark.feature("hive-proof-keeps-cluster-log")
def test_a_key_the_redactor_prints_fails_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cluster_log_kept, "PLANTED", ("plain words", "more words"))
    assert cluster_log_kept.hides() is False

"""The fresh session check of the daily lab sandbox run answers no once the run or the notice of its failure is gone."""

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.feature_checks import lab_sandbox_daily
from scripts.swarm import dev_push_watch, fresh_proof

pytestmark = pytest.mark.unit
RUN_STEP = "      - name: Run the lab sandbox tests under real bubblewrap"


@pytest.mark.feature("lab-sandbox-daily")
@pytest.mark.parametrize(
    ("kept", "broken"),
    [
        ("  schedule:\n", "  push:\n"),
        ("'refs/heads/dev' || github.sha", "'refs/heads/main' || github.sha"),
        ("tests/ci_lab/test_sandbox.py ", ""),
        ("sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0\n", "true\n"),
        ("bwrap --dev-bind / / --unshare-net true\n", "true\n"),
        ("if grep -q SKIPPED ", "if false "),
        ("            exit 1\n", "            exit 0\n"),
        (f"{RUN_STEP}\n", f"{RUN_STEP}\n        if: false\n"),
        (f"{RUN_STEP}\n", f"{RUN_STEP}\n        continue-on-error: true\n"),
    ],
    ids=[
        "no-schedule",
        "grades-main",
        "test-left-out",
        "userns-refused",
        "no-probe",
        "skip-passes",
        "skip-exits-green",
        "step-off",
        "failure-forgiven",
    ],
)
def test_the_check_fails_once_the_daily_run_proves_less(tmp_path: Path, kept: str, broken: str) -> None:
    assert fresh_proof.CHECKS["lab-sandbox-daily"] is lab_sandbox_daily.holds
    folder = tmp_path / "workflows"
    folder.mkdir()
    daily = folder / "lab-sandbox.yml"
    shutil.copy(lab_sandbox_daily.WORKFLOWS / daily.name, daily)
    with patch.object(lab_sandbox_daily, "WORKFLOWS", folder):
        assert lab_sandbox_daily.holds() is True
        text = daily.read_text(encoding="utf-8")
        assert text.count(kept) == 1
        daily.write_text(text.replace(kept, broken), encoding="utf-8")
        assert lab_sandbox_daily.holds() is False


@pytest.mark.feature("lab-sandbox-daily")
def test_the_check_fails_once_no_failed_run_of_this_repository_is_told() -> None:
    others = tuple(pair for pair in dev_push_watch.SCHEDULED_RUNS if pair[0] != dev_push_watch.REPO)
    with patch.object(dev_push_watch, "SCHEDULED_RUNS", others):
        assert lab_sandbox_daily.holds() is False

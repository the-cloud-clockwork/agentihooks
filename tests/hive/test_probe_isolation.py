"""One pytest process runs the hive recovery offer test before the real configuration snapshot smoke test."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RECOVERY = "tests/hive/test_master_login_recovery.py::test_a_hive_offers_a_recovery_only_login_without_restoring_it"
SNAPSHOT = "tests/hive/test_config_probes.py::test_smoke_the_real_snapshot_publishes_every_section_as_names_and_states"


@pytest.mark.feature("hive-probe-state-isolated-per-test")
def test_the_real_snapshot_stays_green_after_the_recovery_offer_test_in_one_process() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-v", "-p", "no:cacheprovider", "-p", "no:random_order", "-o", "addopts="]
        + [RECOVERY, SNAPSHOT],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert result.returncode == 0, result.stdout[-4000:]
    assert result.stdout.index(f"{RECOVERY} PASSED") < result.stdout.index(f"{SNAPSHOT} PASSED"), result.stdout

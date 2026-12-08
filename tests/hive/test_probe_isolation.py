"""One pytest process runs the hive recovery offer test before the real configuration snapshot smoke test."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RECOVERY = "tests/hive/test_master_login_recovery.py::test_a_hive_offers_a_recovery_only_login_without_restoring_it"
SNAPSHOT = "tests/hive/test_config_probes.py::test_smoke_the_real_snapshot_publishes_every_section_as_names_and_states"
IN_ORDER = (
    "import sys, pytest\n"
    "for node in sys.argv[1:]:\n"
    "    if code := pytest.main(['-v', '-p', 'no:cacheprovider', '-o', 'addopts=', node]):\n"
    "        sys.exit(code)\n"
)


@pytest.mark.feature("hive-probe-state-isolated-per-test")
def test_the_real_snapshot_stays_green_after_the_recovery_offer_test_in_one_process() -> None:
    result = subprocess.run(
        [sys.executable, "-c", IN_ORDER, RECOVERY, SNAPSHOT],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert result.returncode == 0, result.stdout[-4000:]
    passed = [line.split(" PASSED")[0] for line in result.stdout.splitlines() if " PASSED" in line]
    assert passed == [RECOVERY, SNAPSHOT], result.stdout[-4000:]

"""Hive configuration probe state never carries from one test to a later one in the same pytest process."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.hive import config_probes

ROOT = Path(__file__).resolve().parents[2]
RECOVERY = "tests/hive/test_master_login_recovery.py::test_a_hive_offers_a_recovery_only_login_without_restoring_it"
SNAPSHOT = "tests/hive/test_config_probes.py::test_smoke_the_real_snapshot_publishes_every_section_as_names_and_states"
PLANTER = "tests/hive/test_probe_isolation.py::test_each_hive_test_starts_with_an_empty_probe_map"
KEEPER = "tests/test_master_login_one_store.py::test_the_hive_keeper_tends_every_slot_that_holds_a_login_file"
BEAT = "tests/hive/test_daemon.py::test_beat_publishes_the_master_login_account"
IN_ORDER = (
    "import sys, pytest\n"
    "for node in sys.argv[1:]:\n"
    "    if code := pytest.main(['-v', '-p', 'no:cacheprovider', '-o', 'addopts=', node]):\n"
    "        sys.exit(code)\n"
)


def _in_order(*nodes: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", IN_ORDER, *nodes], cwd=ROOT, capture_output=True, text=True, timeout=50
    )


def _passed(stdout: str) -> list[str]:
    return [line.split(" PASSED")[0] for line in stdout.splitlines() if " PASSED" in line]


@pytest.mark.feature("hive-probe-state-isolated-per-test")
def test_each_hive_test_starts_with_an_empty_probe_map() -> None:
    assert config_probes.RUNNING == {}
    live = Mock()
    live.is_alive.return_value = True
    config_probes.RUNNING["openbao"] = live


@pytest.mark.feature("hive-probe-state-isolated-per-test")
def test_a_live_probe_left_by_one_test_does_not_reach_the_next_snapshot() -> None:
    result = _in_order(PLANTER, SNAPSHOT)
    assert result.returncode == 0, result.stdout[-4000:]
    assert _passed(result.stdout) == [PLANTER, SNAPSHOT], result.stdout[-4000:]


@pytest.mark.feature("hive-probe-state-isolated-per-test")
def test_the_real_snapshot_stays_green_after_the_recovery_offer_test_in_one_process() -> None:
    result = _in_order(RECOVERY, SNAPSHOT)
    assert result.returncode == 0, result.stdout[-4000:]
    assert _passed(result.stdout) == [RECOVERY, SNAPSHOT], result.stdout[-4000:]


def test_the_beat_names_the_signed_in_account_after_the_keeper_test_in_one_process() -> None:
    result = _in_order(KEEPER, BEAT)
    assert result.returncode == 0, result.stdout[-4000:]

import subprocess
import sys

import pytest


@pytest.mark.feature("drain-order-by-hook")
def test_session_fixture_restores_the_next_hooks_identity() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/context/test_session_primitives.py::test_the_state_is_written_again_when_the_compaction_is_confirmed",
            "tests/swarm/test_drain_order_check.py::test_the_check_is_registered_and_passes_on_this_code",
            "tests/inbox/test_realtime.py::test_the_hook_shows_every_claimed_item_with_a_blank_line_between",
            "-n",
            "0",
            "--reruns",
            "0",
            "--tb=short",
        ],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr

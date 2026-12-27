"""The checks of the mutation planner and of the test planner's processes pass in either order in one process."""

import subprocess
import sys

import pytest

PLAY = """
import sys

from scripts.feature_checks.register import Register

assert "concurrent.futures.process" not in sys.modules
checks = Register()
for name in sys.argv[1:]:
    assert checks[name](), name
"""
MUTATION, PROCESSES = "mutation-price-from-kept-rows", "planner-reads-ahead"


@pytest.mark.feature("fresh-checks-own-files")
@pytest.mark.parametrize("order", [(MUTATION, PROCESSES), (PROCESSES, MUTATION)])
def test_the_planner_checks_pass_in_either_order(order: tuple[str, str]) -> None:
    played = subprocess.run([sys.executable, "-c", PLAY, *order], capture_output=True, text=True, timeout=60)
    assert played.returncode == 0, played.stdout + played.stderr

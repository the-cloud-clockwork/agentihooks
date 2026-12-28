"""The fresh session checks of the mutation statistics give their answer where no test package is installed."""

import subprocess
import sys
from pathlib import Path

import pytest

from tests.swarm.hold_discovery import tracked

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
PLAYED = """
import sys
from importlib import import_module
from unittest.mock import Mock

from scripts.feature_checks.mutation_traces_reaching import TEST_ONLY

name, function, module, lost, value = sys.argv[1:]
missing = dict.fromkeys((*TEST_ONLY, "libcst", "coverage"))
sys.modules.update(missing)
check = getattr(import_module(f"scripts.feature_checks.{name}"), function)
print(check())
sys.modules.update({name: Mock() for name in TEST_ONLY})
broken = import_module(f"scripts.ci_mutation.{module}")
sys.modules.update(missing)
setattr(broken, lost, eval(value))
print(check())
"""


def played(*names: str) -> str:
    """What a check answers without the packages, first on the code as it is and then with one part of it broken."""
    plain = tracked(ROOT / "scripts", ROOT).parent
    command = [sys.executable, "-c", PLAYED, *names]
    done = subprocess.run(command, cwd=plain, capture_output=True, text=True, timeout=60, check=False)
    return done.stdout or done.stderr


@pytest.mark.feature("mutation-statistics-part-retried-once")
def test_the_check_of_a_part_run_again_answers_without_the_packages() -> None:
    assert played("mutation_part_again", "run_again", "runner", "failing_tests", "lambda log: []") == "True\nFalse\n"


@pytest.mark.feature("mutation-stats-count-fixed-job-time")
def test_the_check_of_the_fixed_job_time_answers_without_the_packages() -> None:
    assert played("stats_job_count", "counted", "plan", "STATS_JOB_FIXED_SECONDS", "0.0") == "True\nFalse\n"

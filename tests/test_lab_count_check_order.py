import subprocess
import sys

import pytest


@pytest.mark.feature("lab-tally-outside-writer-turn")
@pytest.mark.parametrize("preloaded", [False, True])
def test_the_lab_count_mutation_still_reaches_the_queue_after_the_shared_stats_check(preloaded: bool) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import importlib
import sys

from scripts.feature_checks import lab_shared_stats

importlib.import_module("scripts.ci_lab")
if sys.argv[1] == "True":
    importlib.import_module("scripts.ci_lab.queue")
assert lab_shared_stats.taken()
from scripts.ci_lab import queue, queue_steps

print("queue uses package steps:", queue.queue_steps is queue_steps, flush=True)
print("package uses named steps:", queue_steps is importlib.import_module("scripts.ci_lab.queue_steps"), flush=True)
from tests.swarm.test_fresh_checks import (
    test_the_lab_count_check_fails_once_a_count_waits_for_the_turn_or_an_attempt_counts_twice,
)

test_the_lab_count_check_fails_once_a_count_waits_for_the_turn_or_an_attempt_counts_twice()
""",
            str(preloaded),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr

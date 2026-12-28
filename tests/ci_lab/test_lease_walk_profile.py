import cProfile
import io
import pstats

import pytest

from tests.ci_lab.test_lease_api import Clock
from tests.ci_lab.test_lease_walk import (
    test_an_empty_call_over_a_live_size_queue_ends_inside_its_wait_and_reads_each_job_once as empty_call,
)


@pytest.mark.timeout(240)
def test_empty_call_profile() -> None:
    profile = cProfile.Profile()
    profile.runcall(empty_call, Clock())
    output = io.StringIO()
    pstats.Stats(profile, stream=output).strip_dirs().sort_stats("cumulative").print_stats(35)
    pytest.fail(output.getvalue())

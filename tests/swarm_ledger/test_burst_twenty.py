"""Runs the repaired burst twenty times; lives only on a proof branch."""

from typing import Any

import pytest

from tests.swarm_ledger import test_server_backlog as burst
from tests.swarm_ledger.test_server_backlog import listening  # noqa: F401


@pytest.mark.parametrize("turn", range(20))
def test_the_burst(listening: Any, turn: int) -> None:  # noqa: F811
    burst.test_sixteen_writers_during_mixed_reads_complete_without_resets(listening)

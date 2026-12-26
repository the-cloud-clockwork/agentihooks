"""Throwaway: the test of both levels twenty times in a row, removed again before the landing."""

import pytest

from tests import test_mcp_probe as probe_tests

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]
server = probe_tests.server


@pytest.mark.parametrize("turn", range(20))
def test_both_levels_again(server: probe_tests.Server, capsys: pytest.CaptureFixture[str], turn: int) -> None:
    probe_tests.test_the_command_probes_both_levels_and_exits_with_the_faults(server, capsys)

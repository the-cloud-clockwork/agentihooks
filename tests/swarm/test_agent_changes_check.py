"""The registered check of the followed agent list fails once a changed row reads everything or a lost connection is
trusted."""

from unittest.mock import patch

import pytest

from scripts.feature_checks import agent_list_changes
from scripts.inbox import record_bell, record_store
from scripts.swarm import fresh_proof


@pytest.mark.feature("record-list-copies")
def test_the_agent_list_check_fails_once_one_change_reads_everything_or_a_lost_connection_reads_little() -> None:
    check = fresh_proof.CHECKS["agent-list-reads-changes"]
    assert check is agent_list_changes.followed
    assert check()
    with patch.object(record_store.Copies, "older", return_value=None):
        assert not check()
    with patch.object(record_bell, "cuts", return_value=0):
        assert not check()

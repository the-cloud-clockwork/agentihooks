"""The fresh session check of task comments answers no once the read or the delivery is broken."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import task_comments_reach
from scripts.swarm import fresh_proof, operator_mail
from scripts.swarm_ledger import ledger

pytestmark = pytest.mark.unit


@pytest.mark.feature("inbox-master-task-comments")
def test_the_registered_check_passes_on_the_installed_code() -> None:
    assert fresh_proof.CHECKS["task-comments-reach-holder"] is task_comments_reach.reached
    assert task_comments_reach.reached() is True


@pytest.mark.feature("inbox-master-task-comments")
def test_the_check_fails_once_a_masters_comment_is_dropped() -> None:
    with patch.object(operator_mail, "relays", return_value=False):
        assert task_comments_reach.reached() is False


@pytest.mark.feature("inbox-master-task-comments")
def test_the_check_fails_once_the_read_prints_the_wrong_end() -> None:
    def oldest(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        return rows[:limit]

    with patch.object(ledger, "newest_comments", side_effect=oldest):
        assert task_comments_reach.reached() is False

"""The fresh session check of the withdrawn item answers no once its notice is not owed, or is sent a second time."""

import importlib
from typing import Any
from unittest.mock import patch

import pytest

from scripts.inbox import exits
from scripts.inbox.store import InboxStore, new_item_id
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.feature("ended-agent-sender-told")]
CHECK = "ended-agent-sender-told"


def owes_nothing(inbox: InboxStore, *args: Any, owed: str = "", **kwargs: Any) -> Any:
    return inbox.redirect(args[0], args[1], "", *args[2:], **kwargs)


def sends_again(inbox: InboxStore, owed: dict[str, str]) -> None:
    for item_id, text in owed.items():
        inbox.send(exits.BY, inbox.get(item_id).sender, text, fyi=True, item_id=new_item_id())


@pytest.mark.parametrize(
    ("owner", "name", "broken"), [(InboxStore, "withdraw", owes_nothing), (exits, "_tell_owed", sends_again)]
)
def test_the_check_fails_once_no_notice_is_owed_or_one_is_sent_twice(owner: Any, name: str, broken: Any) -> None:
    check = importlib.import_module("scripts.feature_checks.ended_agent_sender")
    assert fresh_proof.CHECKS[CHECK] is check.told_once
    assert check.told_once() is True
    with patch.object(owner, name, broken):
        assert check.told_once() is False

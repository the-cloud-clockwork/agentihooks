from typing import Any

import pytest

from scripts.ci_lab import head_order
from scripts.ci_lab.webhooks import HeadEvent
from tests.store_double import StoreDouble

REPO = "https://github.com/acme/widgets"
HEAD = "a" * 40


def _event(sent_ms: int, action: str = "synchronize", number: int = 7) -> HeadEvent:
    return HeadEvent("pull_request", REPO, HEAD, "b" * 40, "dev", action, "feature", number, sent_ms)


@pytest.mark.parametrize(
    ("event", "late"),
    [
        (_event(1999), True),
        (_event(2000), False),
        (_event(2001), False),
        (_event(0), False),
        (_event(1999, "rerequested"), True),
        (_event(2000, "rerequested"), True),
        (_event(2001, "rerequested"), False),
        (_event(1999, number=8), False),
    ],
    ids=["older", "same", "newer", "untimed", "older-rerun", "same-rerun", "newer-rerun", "another-pull-request"],
)
def test_an_event_is_late_when_a_newer_one_of_its_lane_and_pull_request_was_taken(event: HeadEvent, late: bool) -> None:
    client: Any = StoreDouble()
    head_order.taken(client, _event(2000), "feature")
    assert head_order.late(client, event, "feature") is late
    assert head_order.late(client, event, "other") is False


def test_the_newest_time_is_kept_for_seven_days_and_an_untimed_event_writes_none() -> None:
    client: Any = StoreDouble()
    head_order.taken(client, _event(0), "feature")
    assert client.keys("*") == []
    head_order.taken(client, _event(2000), "feature")
    key = f"agentihooks-ci:order:{REPO}|feature|7"
    assert client.get(key) == "2000"
    assert 6 * 86_400_000 < client.pttl(key) <= 7 * 86_400_000


def test_the_line_of_a_late_event_names_its_head_and_lane() -> None:
    line = f"left out {HEAD} on feature: a newer event of its lane came before it"
    assert head_order.left_out(_event(1), "feature") == line

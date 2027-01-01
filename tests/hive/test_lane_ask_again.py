"""A lane whose admit ask got no answer asks the hub again at once, for a bounded time."""

import json
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import admission, lanes
from tests.hive.test_lanes import offer

pytestmark = pytest.mark.unit

ADMITTED = {"name": "eng@rig-0001", "task": {"id": "t1"}}
UNHEARD = "no responders for 'slots.rig.hive-a'"


class Hubs:
    """A bus whose hubs answer one ask after another with the given outcomes, the last one for good, on its own
    clock."""

    def __init__(self, *outcomes: Any, took: float = 0.0) -> None:
        self.outcomes, self.took, self.now = list(outcomes), took, 0.0
        self.asked: list[tuple[float, int]] = []

    def for_swarm(self, _: str) -> "Hubs":
        return self

    def request(self, _subject: str, data: bytes, timeout_ms: int) -> bytes:
        assert json.loads(data)["op"] == "admit"
        self.asked.append((self.now, timeout_ms))
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, Exception):
            self.now += timeout_ms / 1000 if "timed out" in str(outcome) else 0.0
            raise outcome
        self.now += self.took
        return json.dumps({"ok": True, "result": outcome}).encode()

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def lane(monkeypatch: pytest.MonkeyPatch) -> Callable[[Hubs], Callable[[], Any]]:
    def built(hubs: Hubs) -> Callable[[], Any]:
        monkeypatch.setattr(lanes.time, "monotonic", lambda: hubs.now)
        monkeypatch.setattr(lanes.time, "sleep", hubs.sleep)
        monkeypatch.setattr(lanes, "placed", lambda _, task: task)
        monkeypatch.setattr(lanes.serena_router_daemon, "ensure", lambda: True)
        monkeypatch.setattr(lanes.mcp_daemon, "ensure", lambda: True)
        config = Mock(repo_origin="")
        return lambda: lanes.LaneTasks(hubs, "hive-a", lambda _: config).request(offer())

    return built


def silent() -> TimeoutError:
    return TimeoutError("request to 'slots.rig.hive-a' timed out after 10000 ms")


@pytest.mark.feature("hive-asks-again-at-once")
def test_an_ask_that_timed_out_is_asked_again_within_half_a_second(lane: Callable[[Hubs], Callable[[], Any]]) -> None:
    hubs = Hubs(silent(), ADMITTED)

    assert lane(hubs)().name == "eng@rig-0001"

    first, second = hubs.asked
    assert first == (0.0, 10_000)
    assert 10.0 < second[0] <= 10.5


@pytest.mark.feature("hive-asks-again-at-once")
def test_an_ask_no_hub_heard_or_still_admitting_is_repeated_until_the_hub_answers(
    lane: Callable[[Hubs], Callable[[], Any]],
) -> None:
    hubs = Hubs(TimeoutError(UNHEARD), {"held": admission.ADMITTING}, ADMITTED)

    assert lane(hubs)().name == "eng@rig-0001"
    assert len(hubs.asked) == 3


@pytest.mark.feature("hive-asks-again-at-once")
@pytest.mark.parametrize("unanswered", [TimeoutError(UNHEARD), silent(), {"held": admission.ADMITTING}])
def test_repeated_asks_end_five_seconds_after_the_first_went_unanswered(
    lane: Callable[[Hubs], Callable[[], Any]], unanswered: Any
) -> None:
    hubs = Hubs(unanswered)

    with pytest.raises(admission.Unanswered):
        lane(hubs)()

    first = 10.0 if "timed out" in str(unanswered) else 0.0
    assert len(hubs.asked) > 1
    assert first < hubs.now <= first + 5.25


@pytest.mark.feature("hive-asks-again-at-once")
def test_a_repeat_held_for_another_reason_keeps_the_offer_pending_since_the_first_ask_may_still_claim(
    lane: Callable[[Hubs], Callable[[], Any]],
) -> None:
    hubs = Hubs(silent(), {"held": "2 of 2 agents on the hive"}, ADMITTED)

    with pytest.raises(admission.Unanswered, match="2 of 2 agents on the hive"):
        lane(hubs)()

    assert len(hubs.asked) == 2


@pytest.mark.feature("hive-asks-again-at-once")
def test_a_repeat_the_hub_refuses_spawns_nothing(lane: Callable[[Hubs], Callable[[], Any]]) -> None:
    hubs = Hubs(silent(), None)

    assert lane(hubs)() is None
    assert len(hubs.asked) == 2


@pytest.mark.feature("hive-asks-again-at-once")
def test_a_first_ask_held_for_a_reason_is_asked_once(lane: Callable[[Hubs], Callable[[], Any]]) -> None:
    hubs = Hubs({"held": "2 of 2 agents on the hive"})

    with pytest.raises(admission.Held):
        lane(hubs)()

    assert len(hubs.asked) == 1

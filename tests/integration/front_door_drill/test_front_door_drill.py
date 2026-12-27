"""The front door drill tells from the home machine's own notes whether two front doors could act at once."""

from typing import Any

import pytest

from tests.integration.front_door_drill.drill import both_at_once

pytestmark = pytest.mark.unit

OPENED, CLOSED, AFTER = 200, 900, 1000


def record(state: str) -> dict[str, Any]:
    ends: dict[str, Any] = {"before": {"epoch": 4}, "after": {"at": AFTER}, "scenario": state}
    if state == "failover":
        starts = [{"seated_at": OPENED, "hive": "spare"}, {"seated_at": CLOSED, "hive": "root"}]
        return {**ends, "launches": starts, "history": []}
    lines = [(3, 10, "root"), (5, OPENED, "spare"), (7, CLOSED, "root")]
    return {**ends, "launches": [], "history": [{"epoch": epoch, "at": at, "hive": on} for epoch, at, on in lines]}


def may(name: str, at: int, answer: bool) -> dict[str, Any]:
    return {"kind": "may act", "name": name, "at": at, "may": answer}


@pytest.mark.feature("stand-in-evidence")
@pytest.mark.parametrize("state", ["stand-in", "failover"])
def test_a_home_machine_that_stopped_its_front_door_in_time_shows_nothing(state: str) -> None:
    rows = [may("old", 5, True), {"kind": "sent", "name": "old", "at": 50}, may("old", OPENED, False)]
    rows += [{"kind": "launched", "name": "next", "at": 880}, may("next", 890, False), may("next", CLOSED, True)]
    assert both_at_once(record(state), rows) == []


@pytest.mark.feature("stand-in-evidence")
@pytest.mark.parametrize("state", ["stand-in", "failover"])
def test_a_home_front_door_that_might_act_beside_the_other_one_is_named(state: str) -> None:
    late = [may("old", 5, True), may("old", OPENED + 1, False)]
    assert both_at_once(record(state), late) == [f"old might act 5 to {OPENED + 1}"]
    early = [may("next", CLOSED - 1, True)]
    assert both_at_once(record(state), early) == [f"next might act {CLOSED - 1} to {AFTER}"]
    again = [may("old", 5, True), may("old", 100, False), may("old", 500, True)]
    assert both_at_once(record(state), [*again, {"kind": "left", "name": "old", "at": 510}]) == [
        "old might act 500 to 510"
    ]

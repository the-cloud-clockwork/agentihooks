"""The fresh session check that landings on dev lift the hold on new features."""

from typing import Any

import pytest

from scripts.swarm import delivery_week, fresh_proof

pytestmark = pytest.mark.unit


def merged_pulls_only(redis: Any) -> bool:
    report = delivery_week.read(redis) or {}
    return bool(report.get("complete")) and (report.get("merged") or 0) > delivery_week.FLOOR


@pytest.mark.feature("swarm-weekly-delivery-metrics")
@pytest.mark.parametrize(
    ("name", "fault"),
    [
        ("recovered", merged_pulls_only),
        ("_adds_note", lambda *_: True),
        ("FLOOR", 299),
        ("FLOOR", 301),
    ],
    ids=["merged pull requests counted", "every push counted", "lower floor", "higher floor"],
)
def test_the_registered_check_holds_and_fails_on_each_planted_fault(
    monkeypatch: pytest.MonkeyPatch, name: str, fault: Any
) -> None:
    assert fresh_proof._observe("landings-lift-hold") is True
    monkeypatch.setattr(delivery_week, name, fault)
    assert fresh_proof._observe("landings-lift-hold") is False

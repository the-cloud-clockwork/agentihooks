"""The front door give back tick step registers with its group, lane, feature and ports."""

from importlib import import_module

import pytest

from scripts.tick import registry


@pytest.mark.feature("front-door-give-back")
def test_front_door_give_back() -> None:
    """The front door give back step registers in group observe on the tick lane, after recover master."""
    import_module("scripts.tick.steps.observe")
    found = {step.name: step for step in registry.steps()}["front door give back"]
    assert (found.group, found.lane, found.feature, found.effects) == (
        "observe",
        "tick",
        "front-door-give-back",
        frozenset({"coordination", "inbox"}),
    )
    assert "recover master" in found.needs

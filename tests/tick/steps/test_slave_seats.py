"""The slave-seats tick step registers with its group, lane, feature and ports."""

from importlib import import_module

import pytest

from scripts.tick import registry

pytestmark = pytest.mark.unit


@pytest.mark.feature("slave-seat-launch-detached")
def test_slave_seats() -> None:
    """The slave-seats step registers kept and placing in group master seats on the tick lane with its feature."""
    import_module("scripts.tick.steps.masters")
    found = {step.name: step for step in registry.steps()}["slave-seats"]
    assert (
        found.group,
        found.lane,
        found.feature,
        found.effects,
        found.kept,  # pyright: ignore[reportAttributeAccessIssue]
        found.placing,  # pyright: ignore[reportAttributeAccessIssue]
    ) == (
        "master seats",
        "tick",
        "slave-seat-launch-detached",
        frozenset({"coordination", "inbox", "ledger", "runtime", "processes", "source_control"}),
        True,
        True,
    )

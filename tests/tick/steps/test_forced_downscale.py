"""The forced_downscale tick step registers with its group, lane, feature and ports."""

from importlib import import_module

import pytest

from scripts.tick import registry


@pytest.mark.feature("forced-downscale")
def test_forced_downscale() -> None:
    """The forced_downscale step registers in group master seats on the tick lane with its feature and ports."""
    import_module("scripts.tick.steps.downscale")
    found = {step.name: step for step in registry.steps()}["forced_downscale"]
    assert (found.group, found.lane, found.feature, found.effects) == (
        "master seats",
        "tick",
        "forced-downscale",
        frozenset({"coordination", "inbox", "ledger", "runtime", "source_control"}),
    )

"""The rank pass tick step registers with its group, lane, feature and ports, kept and off the placement worker."""

from importlib import import_module

import pytest

from scripts.tick import registry


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_rank_pass() -> None:
    """The rank pass step registers in group placement on the tick lane with its feature and ports, kept and not
    placing."""
    import_module("scripts.tick.steps.place")
    found = {step.name: step for step in registry.steps()}["rank pass"]
    assert (found.group, found.lane, found.feature, found.effects) == (
        "placement",
        "tick",
        "rank-compute-on-a-bounded-cpu-worker",
        frozenset(),
    )
    assert (getattr(found, "kept", False), getattr(found, "placing", True)) == (True, False)

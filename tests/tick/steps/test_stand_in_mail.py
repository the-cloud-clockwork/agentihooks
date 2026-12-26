"""The stand in mail tick step registers with its group, lane, feature and ports."""

from importlib import import_module

import pytest

from scripts.tick import registry


@pytest.mark.feature("stand-in-seat-mail")
def test_stand_in_mail() -> None:
    """The stand in mail step registers in group masters on the tick lane with its feature and ports."""
    import_module("scripts.tick.steps.masters")
    found = {step.name: step for step in registry.steps()}["stand in mail"]
    assert (found.group, found.lane, found.feature, found.effects) == (
        "masters",
        "tick",
        "stand-in-seat-mail",
        frozenset({"coordination", "inbox"}),
    )

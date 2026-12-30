"""The forced_downscale tick step registers with its group, lane, feature and ports."""

from importlib import import_module

import pytest

from scripts.tick import registry
from scripts.tick.steps import CallStep


@pytest.mark.feature("forced-downscale")
def test_forced_downscale() -> None:
    from scripts.swarm import downscale
    from tests.swarm.test_forced_downscale import NOW, SLUG, asks, seeded

    import_module("scripts.tick.steps.downscale")
    found = {step.name: step for step in registry.steps()}["forced_downscale"]
    assert isinstance(found, CallStep)
    store, ledger, runtime = seeded()
    store.update(SLUG, max_agents=2)
    downscale.start(store, SLUG, 2, NOW)
    values = {
        "slug": SLUG,
        "store": store,
        "doc": ledger.state(SLUG),
        "now_ms": NOW,
        "ledger": ledger,
        "runtime": runtime,
    }
    actions = found.call(None, values.__getitem__)
    assert len(actions) == 3
    assert len(asks(store)) == 3
    assert downscale.report(store, SLUG)["remaining"] == 3

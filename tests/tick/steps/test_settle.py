import pytest

from scripts.tick import registry
from scripts.tick.steps import budgets


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_settle() -> None:
    waves = registry.waves()
    by_name = {step.name: (index, step) for index, wave in enumerate(waves) for step in wave}
    index, settle = by_name["settle"]

    assert settle.needs == budgets.SPAWN_NEEDS | {"dispatch seat"}
    assert by_name["quota notice"][0] < by_name["dispatch seat"][0] < index
    assert index < by_name["forced_downscale"][0] == len(waves) - 1

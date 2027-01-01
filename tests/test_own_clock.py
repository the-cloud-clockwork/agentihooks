import time
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType
from unittest.mock import Mock

import pytest

from scripts.swarm_v2 import supervision_processes as trees
from scripts.swarm_v2 import supervision_runtime as runtime
from tests import own_clock

pytestmark = pytest.mark.unit


@pytest.mark.feature("supervision-clock-played-in-its-module")
@pytest.mark.parametrize("module,other", [(runtime, trees), (trees, runtime)])
def test_play_keeps_short_readings_in_one_module(
    module: ModuleType, other: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_monotonic = time.monotonic
    short_clock = Mock(side_effect=[0, 1])
    sleep = Mock()
    own_clock.play(monkeypatch, module, monotonic=short_clock)
    own_clock.play(monkeypatch, module, sleep=sleep)
    with ThreadPoolExecutor(max_workers=1) as pool:
        readings = pool.submit(lambda: [time.monotonic() for _ in range(1000)]).result(timeout=10)
    assert readings == sorted(readings)
    short_clock.assert_not_called()
    assert time.monotonic is real_monotonic
    assert other.time is time
    assert module.time.time is time.time
    assert [module.time.monotonic(), module.time.monotonic()] == [0, 1]
    module.time.sleep(5)
    sleep.assert_called_once_with(5)

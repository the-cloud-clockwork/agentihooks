from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from scripts.hub import readers
from scripts.hub.registry import Reactor, Registry
from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit


@pytest.mark.feature("hub-readers-running-swarms")
def test_hub_reader_states_are_batched_and_new_swarms_refresh_the_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    pipeline = MagicMock()
    pipeline.__enter__.return_value = pipeline
    pipeline.execute.side_effect = [
        ["running", "paused", "stopped", None],
        ["running", "paused", "running", None, "stopping"],
    ]
    redis = SimpleNamespace(pipeline=MagicMock(return_value=pipeline))
    store = cast(RedisStore, SimpleNamespace(redis=redis, key=lambda swarm, _: f"config.{swarm}"))
    now = [0.0]
    monkeypatch.setattr(readers, "monotonic", lambda: now[0])
    source = readers.States(lambda: store)
    swarms = ["active", "paused", "ended", "missing"]
    assert source(swarms) == {"active": "running", "paused": "paused", "ended": "stopped", "missing": None}
    assert source(swarms)["ended"] == "stopped"
    assert pipeline.execute.call_count == 1
    assert source([*swarms, "new"])["ended"] == "running"
    assert pipeline.execute.call_count == 2
    redis.pipeline.assert_called_with(transaction=False)


@pytest.mark.feature("hub-readers-running-swarms")
def test_hub_reader_configuration_uses_registered_durable_names() -> None:
    bus: Any = SimpleNamespace(select_swarms=MagicMock())
    reactors = Registry([Reactor("proof", "swarm.*.execution.started", lambda _: None)])
    source = MagicMock()
    readers.configure(bus, reactors, source)
    selector, names = bus.select_swarms.call_args.args
    assert isinstance(selector, readers.States)
    assert names == ("hub-proof",)

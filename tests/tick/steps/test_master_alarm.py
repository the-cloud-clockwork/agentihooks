from types import SimpleNamespace

import pytest

from scripts.swarm import master_start
from scripts.swarm.store import MASTER, AgentRecord, RedisStore
from scripts.tick.steps.masters import _master_alarm
from tests.swarm.test_master_alarm import agent, notices
from tests.swarm.test_tick import FakeRuntime, store  # noqa: F401
from tests.swarm.test_tick_master import BROKEN, ENGINEER


@pytest.mark.feature("master-outage-notices")
@pytest.mark.parametrize("written", [False, True])
def test_master_alarm(
    store: RedisStore,  # noqa: F811
    written: bool,
) -> None:
    runtime = FakeRuntime()
    agent(store, runtime, ENGINEER)
    backend = AgentRecord("master@a1b2c3-0002", MASTER, MASTER, state="starting", seat="master-2@sw", started_at=1)
    store.put_agent("sw", backend)
    runtime.live.add(backend.name)
    master_start.failed(store, "sw", BROKEN, 2)
    events = [{"by": backend.name, "at": 2}] if written else []
    context = {"slug": "sw", "store": store, "runtime": runtime, "doc": {"_meta": {"events": events}}, "now_ms": 3}
    _master_alarm(SimpleNamespace(skip_refused=lambda function, *args: function(*args)), context.__getitem__)
    assert len(notices(store, ENGINEER)) == (0 if written else 1)

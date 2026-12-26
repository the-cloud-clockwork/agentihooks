import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler.core import Scheduler

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("deployment", ["cloud", "distributed"])
def test_controller_scheduler_keys_use_the_swarm_namespace(monkeypatch, deployment):
    from scripts.swarm.keyspace import ROOT

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", deployment)
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    scheduler = Scheduler(None, machine="controller")
    for suffix in ("entries", "due", "pending", "retired", "dispatch-lock", "wake:one"):
        assert scheduler.key(suffix) == f"{ROOT}:scheduler:controller:{suffix}"


def test_controller_can_register_dispatch_and_retire_a_timer(monkeypatch):
    from tests.store_double import StoreDouble

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    state = RedisStateStore(StoreDouble(), "scheduler")
    entry = Scheduler(state).timer(owner="controller", payload="due", delay=0)
    entry.start()
    assert Scheduler(state).run_due(now=entry.record["due"]) == 1
    assert entry.state == "fired"
    Scheduler(state).retire(entry.id)
    Scheduler(state).run_due()
    assert Scheduler(state).document()["entries"] == {}

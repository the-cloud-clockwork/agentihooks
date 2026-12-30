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


@pytest.mark.feature("hosted-machines-have-no-local-ledger")
@pytest.mark.parametrize("deployment", [None, "local"])
def test_a_hosted_page_preserves_the_machine_scheduler_namespace(deployment: str | None) -> None:
    from hooks._redis import redis_key
    from scripts.scheduler.core import BUCKET, bucket
    from scripts.swarm_ledger import hosted_probe

    environ = {
        hosted_probe.HOSTED_ENV: "https://ledger.example.test",
        "AGENTIHOOKS_HIVE_ID": "test-hive",
    }
    if deployment is not None:
        environ["AGENTIHOOKS_DEPLOYMENT"] = deployment
    assert bucket(environ) == BUCKET
    scheduler = Scheduler(None, machine="workstation")
    for suffix in ("entries", "due", "pending", "retired", "dispatch-lock", "wake:one"):
        assert scheduler.key(suffix, environ) == redis_key("scheduler", f"workstation:{suffix}")


@pytest.mark.feature("hosted-machines-have-no-local-ledger")
def test_a_hosted_page_keeps_existing_machine_records_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import hosted_probe
    from tests.store_double import StoreDouble

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv(hosted_probe.HOSTED_ENV, raising=False)
    state = RedisStateStore(StoreDouble(), "scheduler")
    scheduler = Scheduler(state, machine="workstation")
    for index in range(3):
        scheduler.timer(owner=f"kept-{index}", payload="kept", delay=60).start()
    kept = scheduler.document()
    assert len(kept["entries"]) == 3
    monkeypatch.setenv(hosted_probe.HOSTED_ENV, "https://ledger.example.test")
    assert scheduler.document() == kept

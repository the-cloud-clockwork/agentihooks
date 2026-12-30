from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import cli, master_notice, registry
from scripts.storage import errors
from scripts.swarm import gate_wait
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit


@pytest.mark.feature("worker-start-waits-to-register")
def test_a_set_told_to_wait_that_is_asked_again_after_its_write_records_one_drain_and_names_it_both_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, slept, named = StoreDouble(), list[float](), list[tuple[Any, ...]]()
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setattr(cli, "redis_client", lambda: store)
    monkeypatch.setattr(gate_wait, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=slept.append))

    def drained(swarm: Any, hive: str, record: dict[str, Any]) -> None:
        latest = record["drains"][-1]
        named.append((hive, latest["at"], latest["owner"], latest["reason"]))
        if len(named) == 1:
            raise errors.StoreSilent("the swarm's records did not answer")

    monkeypatch.setattr(master_notice, "drained", drained)

    assert cli.main(["set", "--wait", "--reason", "release roll", "worker-member", "draining=yes"]) == 0

    record = registry.show(store, "worker-member") or {}
    assert [(one["draining"], one["reason"]) for one in record["drains"]] == [("yes", "release roll")]
    assert len(named) == 2 and named[0] == named[1]
    assert slept == [gate_wait.PAUSE_S]

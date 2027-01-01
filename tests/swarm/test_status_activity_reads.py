from unittest.mock import patch

import pytest

from scripts.swarm import status
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_v2 import accounts


@pytest.mark.feature("red-dev-status-read-count")
def test_status_batches_account_discovery_without_losing_findings() -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0))
    redis.mset({f"historical:{number}": "old" for number in range(12_000)})
    holders = {"alpha": "sw/eng-1", "middle": "sw/eng-2", "zulu": "sw/eng-3"}
    for account, holder in holders.items():
        slot = accounts.Slot(account, holder, f"execution-{account}", 7, "reserved", expires_ms=1)
        redis.hset(accounts.account_key(account), holder, accounts.encode(slot))
    foreign = accounts.Slot("foreign", "other/eng-1", "other-execution", 9, "reserved", expires_ms=1)
    redis.hset(accounts.account_key("foreign"), foreign.holder, accounts.encode(foreign))
    from scripts.swarm import fencing

    fencing.read(store, "sw")

    alone = []
    redis.server.on_alone = lambda *command: alone.append(command)
    with patch.object(
        status.swarm_priority, "placement_status", wraps=status.swarm_priority.placement_status
    ) as placement:
        report = status.status_report(store, "sw", {"tasks": []})
    redis.server.on_alone = None

    assert report["account_reconciliation"]["findings"] == [
        {
            "kind": "expired_reservation",
            "action": "release",
            "account": account,
            "holder": holder,
            "execution_id": f"execution-{account}",
            "generation": 7,
            "evidence": "",
        }
        for account, holder in holders.items()
    ]
    assert redis.hget(accounts.account_key("foreign"), foreign.holder) == accounts.encode(foreign)
    print(f"Status standalone reads: {len(alone)}; placement reads: {placement.call_count}")
    assert 0 < len(alone) < 100
    assert placement.call_count == 1
    assert report["ordered_placement"] == {"state": "absent", "tasks": []}

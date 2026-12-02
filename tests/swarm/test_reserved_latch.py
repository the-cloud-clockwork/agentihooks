from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.routing import aggregate
from scripts.swarm import capacity
from scripts.swarm import store as swarm_store
from tests.routing.test_master_login_ceiling import NOW, _worker_environment


@pytest.mark.feature("worker-routes-past-master-reservation")
@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("reader", ["accounts", "worker_accounts"])
@pytest.mark.parametrize("backend", ["local", "global"])
def test_capacity_ignores_the_old_master_closure_without_reading_or_renewing_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, reader: str, backend: str
) -> None:
    import fakeredis

    environ = _worker_environment(monkeypatch, tmp_path, harness, 1, 1)
    client = fakeredis.FakeRedis(decode_responses=True)
    key = f"swarm:reserved-closed:{harness}:shared"
    client.set(key, "master reservation", ex=600)
    reads = Mock(wraps=client.get)
    writes = Mock(wraps=client.set)
    monkeypatch.setattr(client, "get", reads)
    monkeypatch.setattr(client, "set", writes)
    monkeypatch.setattr(swarm_store, "redis_client", lambda environ: client)
    monkeypatch.setattr(aggregate, "enabled", lambda environ: backend == "global")
    report = {
        "harness": harness,
        "account": "shared",
        "kind": "subscription",
        "masters": 1,
        "sessions": 0,
        "quota": {
            "observed_at": NOW,
            "five_hour": {"used": 10.0, "resets_at": NOW + 60},
            "seven_day": {"used": 78.0, "resets_at": NOW + 600},
        },
    }
    monkeypatch.setattr(aggregate, "current", lambda now: {aggregate.name(f"{harness}:shared"): report})
    row = capacity.Account(harness, "shared", "OPEN", 0, 90.0, 22.0, 6, week_resets_at=int(NOW + 600))
    monkeypatch.setattr(capacity, "_claude", lambda *args, **kwargs: [row] if harness == "claude" else [])
    monkeypatch.setattr(capacity, "_codex", lambda *args, **kwargs: [row] if harness == "codex" else [])
    rows = getattr(capacity, reader)(environ, NOW, refresh=False)
    assert len(rows) == 1
    assert rows[0].name == "shared"
    assert rows[0].state == "OPEN"
    assert rows[0].cap is not None and rows[0].cap > 0
    assert rows[0].reserved == ""
    assert all(call.args[0] != key for call in reads.call_args_list)
    assert all(call.args[0] != key for call in writes.call_args_list)
    assert client.get(key) == "master reservation"

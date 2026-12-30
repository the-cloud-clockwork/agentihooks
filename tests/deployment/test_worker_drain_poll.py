import os
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import registry
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit
PROOF = Path(__file__).resolve().parents[2] / "deploy/worker/kind-proof.sh"
HIVE = "drain-proof"
MEMBER = "stopping-pod"
NOW = 100_000


@pytest.fixture(params=[None, "false"])
def client(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Any:
    if request.param is None:
        monkeypatch.delenv("AGENTIHOOKS_HIVE_POD_IDENTITY", raising=False)
    else:
        monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", request.param)
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setenv("HIVE", HIVE)
    monkeypatch.setattr(registry, "wall_ms", lambda: NOW)
    redis = StoreDouble()
    registry.beat(redis, HIVE, {"heartbeat_at": NOW})
    registry.join(redis, HIVE, MEMBER, NOW)
    return redis


def _poll(client: Any) -> None:
    source = PROOF.read_text().split("elif os.environ['STEP'] == 'draining':\n", 1)[1]
    source = source.split("\nelse:\n", 1)[0]
    exec(compile(textwrap.dedent(source), str(PROOF), "exec"), {"os": os, "store": SimpleNamespace(redis=client)})


@pytest.mark.feature("worker-kind-drain-poll")
def test_the_poll_waits_for_the_stopping_pods_real_mark(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    record = registry.show(client, HIVE)
    assert record is not None and "draining" not in record
    sleeps = []

    def mark(seconds: float) -> None:
        sleeps.append(seconds)
        registry.leave(client, HIVE, MEMBER, registry.Drain(MEMBER, registry.STOPPING))

    monkeypatch.setattr(time, "sleep", mark)

    _poll(client)

    assert sleeps == [1]
    assert registry.member_draining(client, HIVE, MEMBER)
    record = registry.show(client, HIVE)
    assert record is not None and record["draining"] == "yes"


@pytest.mark.feature("worker-kind-drain-poll")
def test_the_poll_fails_when_no_stopping_mark_arrives(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps = []
    monkeypatch.setattr(time, "sleep", sleeps.append)

    with pytest.raises(AssertionError, match="the preStop did not mark the hive draining"):
        _poll(client)

    assert sleeps == [1] * 30

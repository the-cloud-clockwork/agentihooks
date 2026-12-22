"""Proof only, never lands: a launch slot row is missing from a count exactly when its life has ended."""

import json
import os
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from scripts.hive import registry
from scripts.routing.reservation import LaunchSlots
from tests.events.nats_server import running
from tests.inbox.records_backend import opened

LIFE_S = 1.0


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("life") / "nats") as found:
        yield found


def scenario(redis: Any, wait: float) -> tuple[float, float, int, int, bool]:
    from hooks.context import account_sessions

    now = int(time.time() * 1000)
    for hive, counts in (
        ("own", {"claude:one": 1, "_executions": {"claude:one": ["mine"]}}),
        ("far", {"claude:one": 5, "interactive:claude:one": 1, "codex:one": 2}),
        ("near", {"claude:one": 3}),
    ):
        registry.update(redis, hive, ["max-agents=8"])
        registry.beat(redis, hive, {"heartbeat_at": now})
        redis.set(f"{registry.key(hive)}:sessions", json.dumps(counts))
    slots = LaunchSlots(redis)
    assert slots.reserve("claude:one", "mine", 20, 60_000)
    asked = time.monotonic()
    assert slots.reserve("claude:one", "starting", 20, int(LIFE_S * 1000))
    stored = time.monotonic()
    assert slots.reserve("codex:two:b", "spawning", 9, 60_000)
    assert slots.reserve("codex:three", "done", 9, 60_000)
    assert slots.release("done")
    time.sleep(wait)
    before = time.monotonic()
    count = account_sessions.sessions_by_account()["one"]
    after = time.monotonic()
    listed = redis.get("agentihooks:launch-slot:starting") is not None
    least, most = before - stored, after - asked
    return least, most, count, slots.reserve_reading("claude:one", "next", 0, 1000).sessions, listed


@pytest.mark.parametrize("load", [0, 1, 2])
def test_a_row_is_missing_exactly_when_its_life_has_ended(url: str, monkeypatch: pytest.MonkeyPatch, load: int) -> None:
    import fakeredis

    from hooks.context import account_sessions

    monkeypatch.delenv("AGENTIHOOKS_RUNTIME_BACKEND", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.setenv("SWARM_HIVE_ID", "own")
    monkeypatch.setattr("hooks._redis.get_redis", lambda: None)
    monkeypatch.setattr(account_sessions, "handed_off_pids", set)
    monkeypatch.setattr(account_sessions, "live_sessions", lambda proc, skip, environ=None: {11: "one"})
    monkeypatch.setattr(account_sessions, "_codex_processes", lambda proc: ({}, {}))
    monkeypatch.setattr(account_sessions, "managed_held", set)
    done = threading.Event()

    def burn() -> None:
        while not done.is_set():
            sum(range(2000))

    for _ in range(load * (os.cpu_count() or 1)):
        threading.Thread(target=burn, daemon=True).start()
    rows, wrong = [], []
    try:
        for number, wait in enumerate((0, 0, 0, 0, 0.3, 0.6, 1.1, 1.3)):
            with opened(url, f"life-{load}-{number}") as records:
                for name, client in (("redis", fakeredis.FakeRedis(decode_responses=True)), ("records", records)):
                    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None, client=client: client)
                    least, most, count, _, _ = scenario(client, wait)
                    rows.append(f"MEASURED load={load} {name} wait={wait} age={least:.3f}..{most:.3f} count={count}")
                    if (most < LIFE_S and count != 10) or (least > LIFE_S and count != 9) or count not in (9, 10):
                        wrong.append(rows[-1])
    finally:
        done.set()
    assert not wrong, "MISCOUNT " + " | ".join(wrong)
    pytest.fail("EVERY COUNT FOLLOWS THE LIFE\n" + "\n".join(rows))

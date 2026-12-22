"""unread-keys at production size against the runner's real Redis; numbers go out as warnings."""

import os
import threading
import time
import warnings
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.swarm import unread_keys
from scripts.swarm.keyspace import ROOT

pytestmark = pytest.mark.unit

FILL = """
for i = tonumber(ARGV[2]), tonumber(ARGV[3]) do
    if ARGV[1] == 'list' then redis.call('RPUSH', KEYS[1] .. i, ARGV[4])
    elseif ARGV[1] == 'hash' then redis.call('HSET', KEYS[1], i, ARGV[4])
    else redis.call('SET', KEYS[1] .. i, ARGV[4]) end
end
"""
WAKES, HISTORY, FIELDS, READ = 429_439, 130_948, 429_301, 1_297_000
HASH = f"{ROOT}:hive:068ce20686954481:scheduler:automation-vm:entries"


def _fill(client: Any, kind: str, key: str, count: int, value: str) -> None:
    for start in range(0, count, 20_000):
        client.eval(FILL, 1, key, kind, start, min(start + 20_000, count) - 1, value)


class Pings:
    def __init__(self, url: str) -> None:
        from redis import Redis

        self.client, self.worst, self.stop = Redis.from_url(url), 0.0, threading.Event()
        self.thread = threading.Thread(target=self._run)

    def _run(self) -> None:
        while not self.stop.is_set():
            started = time.monotonic()
            self.client.ping()
            self.worst = max(self.worst, time.monotonic() - started)
            time.sleep(0.002)

    def __enter__(self) -> "Pings":
        self.thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self.stop.set()
        self.thread.join()


def test_production_size(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from redis import Redis

    url = os.environ["AGENTIHOOKS_EVENTS_SMOKE_REDIS_URL"]
    client: Any = Redis.from_url(url, decode_responses=True)
    client.flushdb()
    notes = [f"redis {client.info('server')['redis_version']}"]
    _fill(client, "list", f"{ROOT}:hive:068ce20686954481:scheduler:automation-vm:wake:", WAKES, "x" * 60)
    _fill(client, "list", f"{ROOT}:swarm:state:names:history:", HISTORY, "x" * 400)
    _fill(client, "hash", HASH, FIELDS, "x" * 450)
    _fill(client, "string", f"{ROOT}:inbox:item:", READ, "x" * 100)
    client.hset(f"{ROOT}:swarm:state:fencing:current", "rig", "{}")
    machine = HASH.replace(":", ".")
    RedisStateStore(client, "scheduler-068ce20686954481").create(machine, b'{"entries": {}}')
    beside = 3
    notes.append(f"{client.dbsize()} keys, {client.info('memory')['used_memory_human']}")
    monkeypatch.setattr(unread_keys, "redis_client", lambda: client)
    expected = WAKES + HISTORY + 1

    for argv, line in (([], "to give"), (["--apply"], "given"), (["--apply"], "again")):
        with Pings(url) as pings:
            started = time.monotonic()
            assert unread_keys.main(argv) == 0
            took = time.monotonic() - started
        last = capsys.readouterr().out.splitlines()[-1]
        notes.append(f"{argv or 'count'} {took:.1f} s, worst ping {pings.worst * 1000:.0f} ms: {last}")
        assert last.startswith(f"unread-keys: {0 if line == 'again' else expected} keys")
        assert took < 180 and pings.worst < 1
    assert client.dbsize() == expected + READ + beside
    assert 7 * 86400 - 600 < client.ttl(HASH) <= 7 * 86400
    assert client.ttl(f"{ROOT}:inbox:item:7") == -1

    with Pings(url) as pings:
        started = time.monotonic()
        for page in unread_keys.pages(client):
            with client.pipeline(transaction=False) as pipe:
                for key in page:
                    if not key.startswith(f"{ROOT}:inbox:"):
                        pipe.expire(key, 1, xx=True)
                pipe.execute()
        while client.dbsize() > READ + beside and time.monotonic() - started < 300:
            time.sleep(0.5)
        took = time.monotonic() - started
    notes.append(
        f"all lives ended in {took:.0f} s, worst ping {pings.worst * 1000:.0f} ms, {client.dbsize()} keys left"
    )
    warnings.warn("PROOF " + " | ".join(notes), stacklevel=1)
    client.flushdb()
    assert took < 300

from typing import Any

import pytest

from scripts import cli_delegates
from scripts.events.redis_state import RedisStateStore
from scripts.swarm import unread_keys

pytestmark = pytest.mark.unit

UNREAD = {
    "scheduler-wakes": [
        "agentihooks:hive:068ce20686954481:scheduler:automation-vm:wake:9f",
        "agentihooks:scheduler:hub-1:wake:9f",
        "agenticore:inst-1:scheduler:root:wake:9f",
    ],
    "scheduler-hashes": [
        "agentihooks:hive:068ce20686954481:scheduler:automation-vm:entries",
        "agentihooks:scheduler:hub-1:retired",
        "agenticore:inst-1:scheduler:root:due",
        "agentihooks:scheduler:hub-1:pending",
    ],
    "state-history": [
        "agentihooks:swarm:state:names:history:seq.323133",
        "agentihooks:swarm:state:scheduler-06db8fa06259f56a:history:delivered.ab",
        "agentihooks-hive:state:credentials:history:service.ab",
    ],
    "order-acks": ["agentihooks:hive:root:orders:acks", "agentihooks:hive:root:run-orders:acks"],
    "reclaims": ["agentihooks:swarm:rig:reclaims"],
    "fencing-imports": [
        "agentihooks:swarm:rig:executions",
        "agentihooks:swarm:rig:executions-archive",
        "agentihooks:swarm:rig:controller-intents",
    ],
    "fleet-panic": [
        "agentihooks:swarm:fleet:merged-fixes",
        "agentihooks:swarm:fleet:errors",
        "agentihooks:swarm:fleet:passes-ok",
        "agentihooks:swarm:fleet:passes-failed",
    ],
}
READ = [
    "agentihooks:swarm:state:names:current",
    "agentihooks:swarm:state:names:revision",
    "agentihooks:scheduler:hub-1:run-orders-sent",
    "agentihooks:hive:root:orders",
    "agentihooks:hive:root:launch-orders:rig:exe-1:1",
    "agentihooks:inbox:history:rig-eng-1",
    "agentihooks:swarm:rig:history",
    "agentihooks:swarm:rig:agents",
    "agentihooks:swarm:rig:panic:errors",
    "agentihooks:swarm:{rig}:fence:executions",
    "agentihooks:swarm:rig:control-epoch",
    "agentihooks:swarm:fleet:panic",
    "agentihooks:seat:master@rig:history",
    "agentihooks-ci:verdict:test:ab",
    "outside:scheduler:hub-1:wake:9f",
]
UNIMPORTED = [
    "agentihooks:swarm:unimported:executions",
    "agentihooks:hive:068ce20686954481:scheduler:away:entries",
    "agentihooks:scheduler:automation-vm:entries",
    "agentihooks:scheduler:half:retired",
]
IMPORTED = {
    "scheduler-068ce20686954481": ["agentihooks:hive:068ce20686954481:scheduler:automation-vm"],
    "scheduler": ["agentihooks:scheduler:hub-1", "agenticore:inst-1:scheduler:root"],
}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Any:
    import fakeredis

    found = fakeredis.FakeRedis(decode_responses=True)
    for key in [*READ, *UNIMPORTED, *(key for keys in UNREAD.values() for key in keys)]:
        found.set(key, "held")
    for bucket, machines in IMPORTED.items():
        for machine in machines:
            RedisStateStore(found, bucket).create(f"{machine}:entries".replace(":", "."), b'{"entries": {}}')
    RedisStateStore(found, "scheduler").create("agentihooks.scheduler.half.entries", b"{}")
    found.hset("agentihooks:swarm:state:fencing:current", "rig", "{}")
    found.expire("agentihooks:swarm:rig:reclaims", 60)
    monkeypatch.setattr(unread_keys, "redis_client", lambda: found)
    return found


@pytest.mark.feature("unread-redis-keys")
def test_the_count_names_every_unread_family_and_writes_nothing(
    client: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    lives = {key: client.ttl(key) for key in client.keys("*")}
    assert unread_keys.main([]) == 0
    assert {key: client.ttl(key) for key in client.keys("*")} == lives
    assert capsys.readouterr().out.splitlines() == [
        "scheduler-wakes: 3 keys, 0 expire already, 0 kept, 3 to give a 7 day life",
        "scheduler-hashes: 7 keys, 0 expire already, 3 kept, 4 to give a 7 day life",
        "state-history: 3 keys, 0 expire already, 0 kept, 3 to give a 7 day life",
        "order-acks: 2 keys, 0 expire already, 0 kept, 2 to give a 7 day life",
        "reclaims: 1 keys, 1 expire already, 0 kept, 0 to give a 7 day life",
        "fencing-imports: 4 keys, 0 expire already, 1 kept, 3 to give a 7 day life",
        "fleet-panic: 4 keys, 0 expire already, 0 kept, 4 to give a 7 day life",
        "unread-keys: 19 keys to give a 7 day life; nothing was written, add --apply",
    ]


@pytest.mark.feature("unread-redis-keys")
def test_apply_gives_seven_days_once_and_leaves_every_read_key_alone(
    client: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    assert unread_keys.main(["--apply"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "unread-keys: 19 keys given a 7 day life"
    given = [key for keys in UNREAD.values() for key in keys if not key.endswith(":reclaims")]
    assert all(7 * 86400 - 60 <= client.ttl(key) <= 7 * 86400 for key in given)
    assert client.ttl("agentihooks:swarm:rig:reclaims") <= 60
    assert {client.ttl(key) for key in [*READ, *UNIMPORTED]} == {-1}
    client.expire(given[0], 100)
    assert unread_keys.main(["--apply"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "unread-keys: 0 keys given a 7 day life"
    assert client.ttl(given[0]) <= 100


@pytest.mark.feature("unread-redis-keys")
def test_named_families_alone_are_counted_and_written(client: Any, capsys: pytest.CaptureFixture[str]) -> None:
    assert unread_keys.main(["order-acks", "order-acks", "--apply"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "order-acks: 2 keys, 0 expire already, 0 kept, 2 given a 7 day life",
        "unread-keys: 2 keys given a 7 day life",
    ]
    assert client.ttl("agentihooks:swarm:rig:executions") == -1
    with pytest.raises(SystemExit) as refused:
        unread_keys.main(["names"])
    assert refused.value.code == 2
    assert "unknown family names; known: scheduler-wakes, " in capsys.readouterr().err


@pytest.mark.feature("unread-redis-keys")
def test_a_key_the_scan_returns_twice_counts_once(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    key = "agentihooks:hive:root:orders:acks"
    pages = {0: (5, [key]), 5: (0, [key])}

    def scan(cursor: int, count: int) -> tuple[int, list[str]]:
        assert count == unread_keys.PAGE
        return pages[cursor]

    monkeypatch.setattr(client, "scan", scan)
    assert unread_keys.run(client, ["order-acks"], False) == {"order-acks": unread_keys.Count(keys=1, given=1)}


@pytest.mark.feature("unread-redis-keys")
def test_a_lost_connection_asks_for_another_run(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from redis.exceptions import ConnectionError as Lost

    def lost(cursor: int, count: int) -> tuple[int, list[str]]:
        raise Lost("Connection closed by server.")

    monkeypatch.setattr(client, "scan", lost)
    assert unread_keys.main([]) == 1
    assert capsys.readouterr().err == "unread-keys: stopped by ConnectionError; run it again to go on\n"


@pytest.mark.feature("unread-redis-keys")
def test_the_command_is_delegated() -> None:
    assert cli_delegates.delegated_cli(["unread-keys"]) is unread_keys.main

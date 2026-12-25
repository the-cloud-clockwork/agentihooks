import datetime
from typing import Any

import pytest

from scripts import cli_delegates
from scripts.events.redis_state import RedisStateStore
from scripts.swarm import unread_keys
from scripts.swarm.keyspace import ROOT

pytestmark = pytest.mark.unit

UNREAD = {
    "scheduler-wakes": [
        f"{ROOT}:hive:068ce20686954481:scheduler:automation-vm:wake:9f",
        f"{ROOT}:scheduler:hub-1:wake:9f",
        "local:inst-1:scheduler:root:wake:9f",
    ],
    "scheduler-hashes": [
        f"{ROOT}:hive:068ce20686954481:scheduler:automation-vm:entries",
        f"{ROOT}:scheduler:hub-1:retired",
        "local:inst-1:scheduler:root:due",
        f"{ROOT}:scheduler:hub-1:pending",
    ],
    "state-history": [
        f"{ROOT}:swarm:state:names:history:seq.323133",
        f"{ROOT}:swarm:state:scheduler-06db8fa06259f56a:history:delivered.ab",
        f"{ROOT}-hive:state:credentials:history:service.ab",
    ],
    "order-acks": [f"{ROOT}:hive:root:orders:acks", f"{ROOT}:hive:root:run-orders:acks"],
    "reclaims": [f"{ROOT}:swarm:rig:reclaims"],
    "fencing-imports": [
        f"{ROOT}:swarm:rig:executions",
        f"{ROOT}:swarm:rig:executions-archive",
        f"{ROOT}:swarm:rig:controller-intents",
    ],
    "fleet-panic": [
        f"{ROOT}:swarm:fleet:merged-fixes",
        f"{ROOT}:swarm:fleet:errors",
        f"{ROOT}:swarm:fleet:passes-ok",
        f"{ROOT}:swarm:fleet:passes-failed",
    ],
}
READ = [
    f"{ROOT}:swarm:state:names:current",
    f"{ROOT}:swarm:state:names:revision",
    f"{ROOT}:scheduler:hub-1:run-orders-sent",
    f"{ROOT}:hive:root:orders",
    f"{ROOT}:hive:root:launch-orders:rig:exe-1:1",
    f"{ROOT}:inbox:history:rig-eng-1",
    f"{ROOT}:swarm:rig:history",
    f"{ROOT}:swarm:rig:agents",
    f"{ROOT}:swarm:rig:panic:errors",
    f"{ROOT}:swarm:{{rig}}:fence:executions",
    f"{ROOT}:swarm:rig:control-epoch",
    f"{ROOT}:swarm:fleet:panic",
    f"{ROOT}:seat:master@rig:history",
    f"{ROOT}-ci:verdict:test:ab",
    "outside:scheduler:hub-1:wake:9f",
]
UNIMPORTED = [
    f"{ROOT}:swarm:unimported:executions",
    f"{ROOT}:hive:068ce20686954481:scheduler:away:entries",
    f"{ROOT}:scheduler:automation-vm:entries",
    f"{ROOT}:scheduler:half:retired",
]
IMPORTED = {
    "scheduler-068ce20686954481": [f"{ROOT}:hive:068ce20686954481:scheduler:automation-vm"],
    "scheduler": [f"{ROOT}:scheduler:hub-1", "local:inst-1:scheduler:root"],
}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Any:
    from tests.store_double import StoreDouble

    found = StoreDouble()
    for key in [*READ, *UNIMPORTED, *(key for keys in UNREAD.values() for key in keys)]:
        found.set(key, "held")
    for bucket, machines in IMPORTED.items():
        for machine in machines:
            RedisStateStore(found, bucket).create(f"{machine}:entries".replace(":", "."), b'{"entries": {}}')
    RedisStateStore(found, "scheduler").create(f"{ROOT}.scheduler.half.entries", b"{}")
    found.hset(f"{ROOT}:swarm:state:fencing:current", "rig", "{}")
    found.expire(f"{ROOT}:swarm:rig:reclaims", 60)
    monkeypatch.setattr(unread_keys, "redis_client", lambda: found)
    monkeypatch.setattr(unread_keys, "_used_s", lambda _, keys: [0.0 for _ in keys])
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
    assert client.ttl(f"{ROOT}:swarm:rig:reclaims") <= 60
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
    assert client.ttl(f"{ROOT}:swarm:rig:executions") == -1
    with pytest.raises(SystemExit) as refused:
        unread_keys.main(["names"])
    assert refused.value.code == 2
    assert "unknown family names; known: scheduler-wakes, " in capsys.readouterr().err


@pytest.mark.feature("unread-redis-keys")
def test_a_key_the_scan_returns_twice_counts_once(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    key = f"{ROOT}:hive:root:orders:acks"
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
    from scripts.storage.errors import StoreGone as Lost

    def lost(cursor: int, count: int) -> tuple[int, list[str]]:
        raise Lost("Connection closed by server.")

    monkeypatch.setattr(client, "scan", lost)
    assert unread_keys.main([]) == 1
    assert capsys.readouterr().err == "unread-keys: stopped by StoreGone; run it again to go on\n"


@pytest.mark.feature("unread-redis-keys")
def test_the_command_is_delegated() -> None:
    assert cli_delegates.delegated_cli(["unread-keys"]) is unread_keys.main


@pytest.mark.feature("unread-redis-keys")
def test_the_keys_given_seven_days_then_end_in_ten_minutes_and_no_other(
    client: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ends = int(datetime.datetime(2026, 12, 29, 14, 28, tzinfo=datetime.UTC).timestamp() * 1000)
    marked = [key for keys in UNREAD.values() for key in keys if not key.endswith(":reclaims")]
    for key in [*marked, READ[0]]:
        client.pexpireat(key, ends)
    client.pexpireat(marked[0], ends - 1)
    client.pexpireat(marked[1], ends + 120_000)
    before = {key: (client.dump(key), client.pexpiretime(key)) for key in client.keys("*")}
    sooner = ["--given", "2026-12-22T14:28Z", "2026-12-22T14:30Z", "--end-in", "600"]
    assert unread_keys.main(sooner) == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        "unread-keys: 17 keys to end in 600 s; nothing was written, add --apply"
    )
    assert {key: (client.dump(key), client.pexpiretime(key)) for key in client.keys("*")} == before
    assert unread_keys.main([*sooner, "--apply"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "unread-keys: 17 keys made to end in 600 s"
    assert all(540 < client.ttl(key) <= 600 for key in marked[2:])
    kept = before.keys() - set(marked[2:])
    assert {key: (client.dump(key), client.pexpiretime(key)) for key in kept} == {key: before[key] for key in kept}
    assert unread_keys.main([*sooner, "--apply"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "unread-keys: 0 keys made to end in 600 s"


GIVEN_AT = int(datetime.datetime(2026, 12, 22, 14, 28, 20, tzinfo=datetime.UTC).timestamp())
SOONER = ["--given", "2026-12-22T14:28Z", "2026-12-22T14:30Z", "--end-in", "600", "state-history"]


@pytest.mark.feature("unread-redis-keys")
def test_a_key_used_since_it_was_given_seven_days_never_ends_sooner(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    written, quiet, _ = UNREAD["state-history"]
    for key in (written, quiet):
        client.expireat(key, GIVEN_AT + 7 * 86400)
    used = {written: GIVEN_AT + 9 * 3600.0, quiet: GIVEN_AT + 1.0}
    monkeypatch.setattr(unread_keys, "_used_s", lambda _, keys: [used[key] for key in keys])
    assert unread_keys.main(SOONER) == 0
    assert "unread-keys: 1 keys to end in 600 s" in capsys.readouterr().out
    assert unread_keys.main([*SOONER, "--apply"]) == 0
    assert client.pexpiretime(written) // 1000 == GIVEN_AT + 7 * 86400
    assert client.ttl(quiet) <= 600


@pytest.mark.feature("unread-redis-keys")
def test_a_key_written_while_the_command_runs_stops_it_and_ends_nothing(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = UNREAD["state-history"][0]
    client.expireat(key, GIVEN_AT + 7 * 86400)

    def written_meanwhile(_: Any, keys: list[str]) -> list[float]:
        client.set(key, "again")
        return [0.0 for _ in keys]

    monkeypatch.setattr(unread_keys, "_used_s", written_meanwhile)
    assert unread_keys.main([*SOONER, "--apply"]) == 1
    assert "run it again to go on" in capsys.readouterr().err
    assert client.pexpiretime(key) // 1000 == GIVEN_AT + 7 * 86400

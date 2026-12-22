import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events import nats, state, state_copy
from scripts.events.config import BusConfig
from scripts.hive import auth, both_stores, hive_state, registry

from . import nats_server

pytestmark = pytest.mark.unit

RECORDS, LOGINS = hive_state.RECORDS, hive_state.CREDENTIALS
BOTH = ",".join(both_stores.BUCKETS)
HIVES, AGENTS, PADDING = 20, 100, "x" * 7000


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "jetstream") as found:
        yield found


@pytest.fixture
def redis() -> Any:
    import fakeredis

    return fakeredis.FakeRedis(decode_responses=True)


@pytest.fixture
def copies(url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    opened = {bucket: bus.state(bucket, fleet=True) for bucket in both_stores.BUCKETS}
    monkeypatch.setattr(hive_state, "_OPENED", opened)
    monkeypatch.setattr(both_stores, "_PAUSED", {})
    yield
    bus.close()


@pytest.fixture
def target(url: str) -> Iterator[state_copy.NatsTarget]:
    opened = state_copy.NatsTarget(BusConfig(backend="nats", url=url))
    yield opened
    opened.close()


def _process(monkeypatch: pytest.MonkeyPatch, both: str, readers: str, lead: str = "") -> None:
    monkeypatch.setenv(both_stores.BOTH_ENV, both)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, readers)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_WRITE_LEAD", lead)


def _hive(redis: Any, member_id: str) -> str:
    store, digest = hive_state.credentials(redis, auth.PREFIX), auth._digest(member_id)  # pyright: ignore[reportPrivateUsage]
    hive_state.amend(store, f"member.{member_id}", lambda _: {"name": member_id, "ledger": digest, "agents": {}})
    hive_state.amend(store, f"ledger.{digest}", lambda _: member_id)
    hive_state.amend(store, f"holder.{member_id}", lambda _: digest)
    registry.beat(redis, member_id, {"heartbeat_at": 1, "capabilities": [PADDING]})
    hive_state.indexed(redis, member_id, True)
    return digest


@pytest.mark.feature("hive-both-stores")
def test_a_hive_that_joined_on_nats_alone_stays_listed_when_a_process_that_writes_both_lists_another(
    redis: Any, copies: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _process(monkeypatch, BOTH, BOTH)
    hive_state.indexed(redis, "old", True)

    _process(monkeypatch, "", BOTH)
    hive_state.indexed(redis, "alone", True)
    _process(monkeypatch, BOTH, BOTH, "nats")
    hive_state.indexed(redis, "both", True)

    assert hive_state.index(redis) == ["alone", "both", "old"]
    _process(monkeypatch, BOTH, "")
    assert hive_state.index(redis) == ["alone", "both", "old"]


@pytest.mark.feature("hive-both-stores")
def test_every_login_and_record_nats_alone_took_is_back_on_redis_at_twice_the_production_size(
    redis: Any, copies: None, target: state_copy.NatsTarget, monkeypatch: pytest.MonkeyPatch
) -> None:
    _process(monkeypatch, BOTH, BOTH)
    names = [f"{number:016x}" for number in range(HIVES)]
    for name in names:
        _hive(redis, name)
    tokens = {
        (name, agent): auth.issue_agent(redis, name, "rig", f"agent-{agent}")
        for name in names
        for agent in range(AGENTS)
    }

    _process(monkeypatch, "", BOTH)
    revoked, joined = names[0], "f" * 16
    digest = auth._digest(revoked)  # pyright: ignore[reportPrivateUsage]
    alone = hive_state.credentials(redis, auth.PREFIX)
    for key in (f"ledger.{digest}", f"holder.{revoked}", f"member.{revoked}"):
        hive_state.amend(alone, key, lambda _: None)
    hive_state.indexed(redis, revoked, False)
    _hive(redis, joined)
    rotated = auth.issue_agent(redis, names[1], "rig", "agent-0")
    before = {bucket: target.entries(bucket) for bucket in both_stores.BUCKETS}

    _process(monkeypatch, BOTH, BOTH, "nats")
    monkeypatch.setattr(state_copy, "NatsTarget", lambda _: target)
    monkeypatch.setattr(target, "close", lambda: None)
    monkeypatch.setattr(both_stores, "open_copy", lambda bucket: hive_state._OPENED[bucket])  # pyright: ignore[reportPrivateUsage]
    since = time.monotonic()
    print(both_stores.settle_all(redis, True), f"in {time.monotonic() - since:.2f} s")

    for bucket, held in before.items():
        assert target.entries(bucket) == held
        assert state_copy.read_redis(redis, bucket).values == held
    _process(monkeypatch, BOTH, "")
    assert auth.ledger_member(redis, revoked) is None
    assert auth.agent_member(redis, tokens[revoked, 0], "rig", "agent-0") is None
    assert auth.ledger_member(redis, joined) == joined
    assert auth.agent_member(redis, rotated, "rig", "agent-0") == names[1]
    assert auth.agent_member(redis, tokens[names[2], 5], "rig", "agent-5") == names[2]
    assert hive_state.index(redis) == sorted([*names[1:], joined])


class Down:
    def __init__(self, redis: Any) -> None:
        self.redis = redis

    def __getattr__(self, name: str) -> Any:
        return getattr(self.redis, name)

    def pipeline(self, *_: object, **__: object) -> Any:
        from redis.exceptions import ConnectionError as RedisConnectionError

        raise RedisConnectionError("down")


@pytest.mark.feature("hive-both-stores")
def test_a_write_stands_on_nats_while_redis_is_down_and_a_revocation_waits_for_redis(
    redis: Any,
    copies: None,
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _process(monkeypatch, BOTH, BOTH, "nats")
    _hive(redis, "a" * 16)
    down = Down(redis)

    registry.beat(down, "a" * 16, {"heartbeat_at": 2})
    credential = auth.issue_controller(down)

    said = capsys.readouterr().err
    assert "hives: a record write reached NATS but not Redis (ConnectionError)\n" in said
    assert "hive-credentials: a controller write reached NATS but not Redis (ConnectionError)\n" in said
    assert auth.controller(redis, credential)
    assert [hive["heartbeat_at"] for hive in registry.hives(redis)] == [2]
    with pytest.raises(auth.HiveError, match="is incomplete"):
        auth.revoke(down, "a" * 16)
    assert auth.ledger_member(redis, "a" * 16) is None

    auth.revoke(redis, "a" * 16)
    monkeypatch.setattr(both_stores, "_PAUSED", {})
    for bucket in both_stores.BUCKETS:
        held, copy = target.entries(bucket) or {}, hive_state._OPENED[bucket]  # pyright: ignore[reportPrivateUsage]
        both_stores.fill(redis, bucket, held, copy, True, True)
        assert state_copy.read_redis(redis, bucket).values == held


@pytest.mark.feature("hive-both-stores")
def test_an_empty_nats_never_empties_redis_and_the_lead_is_handed_to_every_hive(
    redis: Any, copies: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _process(monkeypatch, "", "")
    registry.beat(redis, "box", {"heartbeat_at": 1})
    with pytest.raises(ValueError, match="hives: its NATS store is empty, so Redis is not emptied after it"):
        both_stores.fill(redis, RECORDS, {}, None, True, True)
    with pytest.raises(ValueError, match="AGENTIHOOKS_HIVE_WRITE_LEAD cannot be redis; it is empty for Redis, or nats"):
        both_stores.nats_leads({both_stores.LEAD_ENV: "redis"})
    grant = {"id": "a", "ledger_credential": "b", "redis_url": "c"}
    assert both_stores.LEAD_ENV not in auth.env_text("https://hive", grant)
    led = auth.env_text("https://hive", {**grant, "hive_write_lead": "nats"})
    assert "AGENTIHOOKS_HIVE_WRITE_LEAD=nats\n" in led

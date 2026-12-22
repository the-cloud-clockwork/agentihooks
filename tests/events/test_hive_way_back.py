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
    assert redis.smembers(hive_state.LEGACY_INDEX) == {*names[1:], joined}

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

if TYPE_CHECKING:
    import fakeredis

from scripts.hive import auth
from scripts.hive import server as hive_server
from scripts.swarm.cli import cmd_set
from scripts.swarm.store import RedisStore, SwarmConfig


@pytest.fixture
def clients() -> tuple[fakeredis.FakeServer, fakeredis.FakeRedis]:
    import fakeredis

    server = fakeredis.FakeServer()
    return server, fakeredis.FakeRedis(server=server, decode_responses=True)


def _login(server: fakeredis.FakeServer, member_id: str, pw: str) -> fakeredis.FakeRedis:
    import fakeredis

    member = fakeredis.FakeRedis(server=server, decode_responses=True, username=f"hive-{member_id}", password=pw)
    member.auth(pw, username=f"hive-{member_id}")
    return member


@pytest.mark.feature("hive-master-key-grants")
def test_a_master_capable_member_runs_swarm_set_on_the_hive_login(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    server, admin = clients
    store = RedisStore(admin)
    store.create(SwarmConfig("proof", "/repo", 2, 1, state="paused"))
    minted = auth.mint(admin, "hive", "redis://example.test/0", master=True)
    refreshed = hive_server._grant("refresh", admin, minted["ledger_credential"], "redis://example.test/0", None)
    member = _login(server, minted["id"], urlsplit(refreshed["redis_url"]).password or "")

    cmd_set(RedisStore(member), argparse.Namespace(slug="proof", pairs=["effort-min=medium", "effort-max=high"]))

    config = store.config("proof")
    assert config.effort_min == "medium"
    assert config.effort_max == "high"


@pytest.mark.feature("hive-master-key-grants")
def test_a_worker_member_cannot_run_swarm_set(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    from redis.exceptions import NoPermissionError

    server, admin = clients
    store = RedisStore(admin)
    store.create(SwarmConfig("proof", "/repo", 2, 1, state="paused"))
    minted = auth.mint(admin, "hive", "redis://example.test/0")
    member = _login(server, minted["id"], urlsplit(minted["redis_url"]).password or "")

    with pytest.raises(NoPermissionError):
        cmd_set(RedisStore(member), argparse.Namespace(slug="proof", pairs=["effort-min=low", "effort-max=high"]))

    config = store.config("proof")
    assert config.effort_min != "low"
    assert config.effort_max != "high"

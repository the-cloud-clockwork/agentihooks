from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from redis.exceptions import RedisError

from scripts.events import nats, record_names
from scripts.events.config import BusConfig
from scripts.hive import nats_grant
from scripts.inbox import record_layout, record_store
from scripts.inbox.record_client import BUCKET, GATE, ON_RECORDS, Script, StoreClient, step
from scripts.inbox.record_store import Answering
from tests.hive.test_nats_grant import _user_creds
from tests.hive.test_nats_grant import signer as signer

OWN = "agentihooks:hive:m1"


@pytest.fixture
def hub(signer: nats_grant.Signer) -> Iterator[StoreClient]:
    bus = nats.open_bus(
        BusConfig(backend="nats", url=signer.url, credentials=_user_creds(signer.account, "hub"), scoped=True)
    )
    bus.for_swarm("rig")
    held = Answering(bus, BUCKET)
    held.provision()
    held.run(lambda one: one.put(GATE, ON_RECORDS.encode()))
    yield StoreClient(None, lambda: held)
    bus.close()


def _login(signer: nats_grant.Signer, master: bool) -> Any:
    scoped = replace(signer, member_swarms={"m1": ("rig",)})
    return nats.open_bus(
        BusConfig(
            backend="nats",
            url=signer.url,
            credentials=nats_grant.mint(scoped, "m1", master),
            provision=False,
            scoped=False,
        )
    )


def test_the_names_agree() -> None:
    assert (record_names.BUCKET, record_names.HEADS, record_names.PARTS) == (
        BUCKET,
        record_layout.HEADS,
        record_layout.PARTS,
    )
    for key in (OWN, "a:b@c.d", "a::b"):
        assert record_layout.head_of(key) == "k." + ".".join(map(record_names.token, key.split(":")))


@pytest.mark.parametrize("master", [False, True])
def test_a_hive_login_runs_the_swarm_commands(signer: nats_grant.Signer, hub: StoreClient, master: bool) -> None:
    hub.set("agentihooks:swarm:rig:config", "{}")
    hub.hset("agentihooks:swarm:rig:agents", mapping={f"a{n}": "x" * 40 for n in range(900)})
    hub.set("agentihooks-hive:nats-revoked", "digest")
    bus = _login(signer, master)
    try:
        client = StoreClient(None, lambda: Answering(bus, BUCKET))
        assert client.get("agentihooks:swarm:rig:config") == "{}"
        assert len(client.hgetall("agentihooks:swarm:rig:agents")) == 900
        client.set(f"{OWN}:quota", "{}", ex=60)
        client.hset(f"{OWN}:big", mapping={f"f{n}": "y" * 40 for n in range(900)})
        assert client.hlen(f"{OWN}:big") == 900
        client.hset("agentihooks:swarm:rig:agents", "a1", "mine")
        assert hub.hget("agentihooks:swarm:rig:agents", "a1") == "mine"
        client.xadd(f"{OWN}:orders", {"a": "b"})
        client.zadd(f"{OWN}:order", {"a": 1})
        with client.pipeline() as pipe:
            pipe.watch(f"{OWN}:quota")
            pipe.multi()
            pipe.set(f"{OWN}:quota", "2")
            pipe.get("agentihooks:swarm:rig:config")
            pipe.execute()

        def body(redis: Any) -> str:
            redis.set(f"{OWN}:step", redis.get("agentihooks:swarm:rig:config"))
            return redis.get(f"{OWN}:quota")

        assert step(client, body, Script("")) == "2"
        assert set(client.scan_iter(match=f"{OWN}:*")) == {
            f"{OWN}:{n}" for n in ("quota", "big", "orders", "order", "step")
        }
        client.delete(f"{OWN}:big")
        bell = client.pubsub()
        bell.subscribe("agentihooks:wake")
        client.publish("agentihooks:wake", "ring")
        heard = [bell.get_message(timeout=5), bell.get_message(timeout=5)]
        assert heard[1]["data"] == "ring"
        readable = client.get("agentihooks-hive:nats-revoked")
        print("LOGIN KEY READABLE BY A HIVE:", readable == "digest")
        with pytest.raises(RedisError):
            client.set("agentihooks:swarm:rig:config" if not master else "agentihooks:hive:m2:quota", "stolen")
        assert hub.get("agentihooks:swarm:rig:config") == "{}"
        assert readable == "digest"
    finally:
        bus.close()


def test_the_sweep_is_not_for_a_hive(signer: nats_grant.Signer, hub: StoreClient) -> None:
    assert record_store.sweep(hub.store.records) == 0

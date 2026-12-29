from dataclasses import replace

import pytest

from scripts.events import nats, nkey, record_names
from scripts.events.config import BusConfig
from scripts.events.memory import subject_matches
from scripts.handoff import transfers
from scripts.hive import nats_grant
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering
from scripts.storage.errors import NotPermitted
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit

SLUG = "cycle"
DOCUMENT = "## Next\n1. Read the drained engineer proof.\n"


@pytest.mark.feature("swarm-record-grants")
def test_a_hive_login_writes_every_transfer_index_and_its_successor_reads_the_document(
    signer: nats_grant.Signer,
) -> None:
    user = nkey.create(nkey.USER)
    jwt = nkey.encode_jwt(signer.account, user.public, "owner", nats_grant.user_claims())
    scoped = replace(signer, member_swarms={"m1": (SLUG,), "m2": (SLUG,)})
    credentials = nkey.creds(jwt, user.seed)
    owner = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=credentials))
    members = [
        nats.open_bus(
            BusConfig(backend="nats", url=signer.url, credentials=nats_grant.mint(scoped, member), provision=False)
        )
        for member in ("m1", "m2")
    ]
    try:
        records = Answering(owner, record_names.BUCKET, record_names.LOGIN_BUCKET)
        records.provision()
        records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        admin = RedisStore(StoreClient(lambda: records))
        admin.create(SwarmConfig(SLUG, "/repo", 1, 0))
        old = AgentRecord("engineer@old", "eng", "t1", seat="eng-1@cycle", state="finished")
        new = replace(old, name="engineer@successor", seat="eng-2@cycle", state="working")
        for at, agent in enumerate((old, new), 1):
            admin.put_agent(SLUG, agent)
            admin.seats.occupy(agent.seat, agent.name, at)
        predecessor, successor = [
            RedisStore(StoreClient(lambda bus=bus: Answering(bus, record_names.BUCKET, record_names.LOGIN_BUCKET)))
            for bus in members
        ]
        row = transfers.record(predecessor, SLUG, old, "operator", DOCUMENT, 3)
        assert transfers.latest_for_seat(successor, SLUG, old.task, old.seat) == row
        attached = transfers.attach(successor, SLUG, new, old.seat)
        assert attached is not None
        assert attached["handoff"] == DOCUMENT
        confirmed = transfers.confirm(successor, SLUG, row["id"], new, "Read the drained engineer proof.", 4)
        assert confirmed["continuity"]["state"] == "confirmed"
        assert transfers.get(predecessor, SLUG, row["id"]) == confirmed
        allowed = nats_grant.member_claims("member", (SLUG,), member="m1")["pub"]["allow"]
        for part in ("at:other", "task:t1:other", "seat:eng-1@cycle:other", "seats:other", "unbound:other", "other"):
            key = admin.key(SLUG, part, "transfers")
            name = ".".join(record_names.token(piece) for piece in key.split(":"))
            for subject in (f"$KV.{record_names.BUCKET}.k.{name}", f"$KV.{record_names.BUCKET}.p.{name}.abc.f"):
                assert not any(subject_matches(pattern, subject) for pattern in allowed), subject
        with pytest.raises(NotPermitted, match="permissions violation"):
            predecessor.redis.set(f"{ROOT}:swarm:{SLUG}:other:transfers", "refused")
    finally:
        for bus in (*members, owner):
            bus.close()

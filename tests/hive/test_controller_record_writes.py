from collections.abc import Iterator

import pytest

from scripts import seat_priority
from scripts.events import nats, record_names
from scripts.events.config import BusConfig
from scripts.hive import nats_grant
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering
from scripts.storage.errors import NotPermitted
from scripts.swarm.keyspace import ROOT
from tests.hive.test_nats_grant import _signed, _user_creds
from tests.hive.test_nats_grant import signer as signer


@pytest.fixture
def clients(signer: nats_grant.Signer) -> Iterator[tuple[StoreClient, StoreClient]]:
    owner = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=_user_creds(signer.account, "hub")))
    controller = nats.open_bus(
        BusConfig(
            backend="nats",
            url=signer.url,
            credentials=_signed(signer, "controller", nats_grant.controller_claims()),
            provision=False,
        )
    )
    try:
        everything = Answering(owner, record_names.BUCKET, record_names.LOGIN_BUCKET)
        everything.provision()
        everything.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        admin = StoreClient(lambda: everything)
        restricted = StoreClient(lambda: Answering(controller, record_names.BUCKET, record_names.LOGIN_BUCKET))
        restricted.set(f"{ROOT}:swarm:proof:grant-control", "allowed")
        yield admin, restricted
    finally:
        controller.close()
        owner.close()


@pytest.mark.feature("swarm-record-grants")
@pytest.mark.parametrize("resource", ["hive:root", "slots:root", "swarm:proof"])
def test_actual_controller_priority_wait_writes_are_allowed_by_its_user_policy(
    clients: tuple[StoreClient, StoreClient], resource: str
) -> None:
    admin, controller = clients
    request = seat_priority.Request("proof/expert", "expert", hive="root")

    decision = seat_priority.check(controller, request, seat_priority.Room(resource, 0, 0))

    assert not decision.allowed
    assert admin.hgetall(seat_priority.key(resource))
    assert admin.hgetall(seat_priority.owner_key(request.identity)) == {resource: request.member}


@pytest.mark.feature("swarm-record-grants")
def test_actual_controller_priority_cleanup_is_allowed_by_its_user_policy(
    clients: tuple[StoreClient, StoreClient],
) -> None:
    admin, controller = clients
    request = seat_priority.Request("proof/expert", "expert", hive="root")
    resources = ("hive:root", "slots:root", "swarm:proof")
    for resource in resources:
        seat_priority.remember(admin, resource, request, "expert awaiting room")

    seat_priority.forget_owner(controller, request.identity, member=request.member)

    assert admin.hgetall(seat_priority.owner_key(request.identity)) == {}
    assert all(admin.hgetall(seat_priority.key(resource)) == {} for resource in resources)


@pytest.mark.feature("swarm-record-grants")
def test_the_controller_user_policy_still_refuses_an_unrelated_raw_namespace(
    clients: tuple[StoreClient, StoreClient],
) -> None:
    admin, controller = clients

    with pytest.raises(NotPermitted):
        controller.set("swarm:unrelated:record", "refused")

    assert admin.get("swarm:unrelated:record") is None

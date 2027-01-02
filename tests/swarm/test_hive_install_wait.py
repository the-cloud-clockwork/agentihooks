"""A wait on the next workstation install, declared from a hive login, is registered by the hub."""

import json
import threading
from argparse import Namespace
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events.config import BusConfig
from scripts.hive import agent_hives, scope
from scripts.hub import slots
from scripts.inbox.store import InboxStore
from scripts.storage.errors import NotPermitted
from scripts.swarm import cli, idle, install_wait, waits
from scripts.swarm.store import PREFIX, AgentRecord, RedisStore, SwarmConfig, SwarmError
from tests.hive.member_login import Member
from tests.hive.test_nats_grant import signer as signer
from tests.store_double import StoreDouble
from tests.swarm.client_class import client_class
from tests.swarm.test_install_wait import COMMIT, TARGET, receipt

pytestmark = [pytest.mark.unit, pytest.mark.feature("hive-install-wait-through-hub")]
AT = 1798678799000
WAITING = f"{PREFIX}:sw:install-waiting"


class Sides:
    """Which machine the code runs on: the thread of the test plays the hive until it turns to the workstation, and
    the hub answers as no member."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hive = "m1"
        here = threading.get_ident()
        monkeypatch.setattr(scope, "member", lambda: self.hive if threading.get_ident() == here else "")
        monkeypatch.setattr(scope, "members", lambda redis: ["m1"])


class Hub:
    """The request side of a bus whose hub answers at once from ``store``."""

    def __init__(self, sides: Sides, store: RedisStore) -> None:
        self.sides, self.store = sides, store
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.answer: dict[str, Any] | None = None

    def request(self, subject: str, data: bytes, timeout_ms: int) -> bytes:
        self.sent.append((subject, json.loads(data)))
        if self.answer is not None:
            return json.dumps(self.answer).encode()
        hive, self.sides.hive = self.sides.hive, ""
        try:
            admitter: Any = SimpleNamespace(store=self.store)
            return slots.handle(Mock(), subject, data, lambda: AT, admitter)
        finally:
            self.sides.hive = hive

    def close(self) -> None:
        return None


class Rig:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sides = Sides(monkeypatch)
        self.sides.hive = ""
        self.store = RedisStore(StoreDouble())
        self.name = seat(self.store)
        self.login = RedisStore(Member(self.store.redis.server))
        self.hub = Hub(self.sides, self.store)
        monkeypatch.setattr("scripts.events.factory.open_bus", lambda config: self.hub)
        monkeypatch.setattr(cli, "now_ms", lambda: AT)
        monkeypatch.setattr(cli, "_me", lambda store, args: self.store.agents("sw")[0])
        self.sides.hive = "m1"

    def waiting(self) -> dict[str, Any]:
        return {token: json.loads(raw) for token, raw in self.store.redis.hgetall(WAITING).items()}

    def held(self) -> dict[str, Any] | None:
        return idle.wait(self.login.redis, "sw", self.name)


def seat(store: RedisStore) -> str:
    store.create(SwarmConfig(slug="sw", repo="https://github.com/example/project", max_eng=1, max_ci=1))
    name = store.next_name("sw", "eng", 2000)
    agent = AgentRecord(name, "eng", "t1", seat="eng-1@sw", state="running", started_at=2000, hive="m1")
    store.start_execution("sw", agent)
    agent_hives.place(store, "sw", name, "m1")
    return name


def declare(store: RedisStore, kind: str = "install", target: str = TARGET) -> None:
    cli.cmd_wait(store, Namespace(slug="sw", final=False, inbox=False, on=[[kind, target]], minutes=None, reason=""))


def install(store: RedisStore, name: str, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The workstation installs the commit, then a tick ends the waits it resolved."""
    ledger = Mock()
    ledger.task.return_value = {"id": "t1", "claimed_by": name, "claim_generation": 1}
    ledger.update_task.side_effect = lambda slug, task, fields, **guards: fields
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    monkeypatch.setattr(install_wait, "contains", lambda repo, commit, revision: commit == COMMIT)
    install_wait.publish(receipt(), [Path("/repo")])
    rows = {"t1": {"id": "t1", "state": "claimed"}}
    return waits.end_pass(store, "sw", rows, InboxStore(store.redis), lambda _: None, AT + 11_000, lambda _: None)


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(monkeypatch)


@pytest.mark.feature("hive-install-wait-through-hub")
def test_a_signed_hive_login_waits_for_the_next_install(signer: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import factory, nats
    from scripts.events.record_names import BUCKET, LOGIN_BUCKET
    from scripts.hive import buckets
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering
    from tests.hive.test_nats_grant import _unscoped, _user_creds

    def config(credentials: str, **more: Any) -> BusConfig:
        return BusConfig(backend="nats", url=signer.url, credentials=credentials, **more)

    hub: Any = nats.open_bus(config(_user_creds(signer.account, "hub")))
    login = config(_unscoped(signer, "m1"), provision=False)
    member: Any = nats.open_bus(login)
    sides = Sides(monkeypatch)
    try:
        buckets.provision(hub)
        records = Answering(hub, BUCKET, LOGIN_BUCKET)
        records.provision()
        records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        admin = RedisStore(StoreClient(lambda: records))
        sides.hive = ""
        name = seat(admin)
        admitter: Any = SimpleNamespace(store=admin)
        slots.serve(hub, admitter=admitter)
        sides.hive = "m1"
        monkeypatch.setattr(factory, "open_bus", lambda _: nats.open_bus(login))
        monkeypatch.setattr(cli, "now_ms", lambda: AT)
        monkeypatch.setattr(cli, "_me", lambda store, args: store.agents("sw")[0])
        hive = RedisStore(StoreClient(lambda: Answering(member, BUCKET, LOGIN_BUCKET)))
        declare(hive)
        with pytest.raises(NotPermitted, match="permissions violation"):
            hive.redis.hset(WAITING, "own", "forbidden")
        sides.hive = ""
        assert len(install(admin, name, monkeypatch)) == 1
        assert idle.wait(admin.redis, "sw", name) is None
    finally:
        member.close()
        hub.close()


@pytest.mark.feature("hive-install-wait-through-hub")
def test_the_hub_registers_the_wait_the_hive_declared(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    declare(rig.login)
    held = rig.held()
    assert held is not None and held["on"] == {"kind": "install", "target": TARGET, "task": "t1"}
    assert list(rig.waiting().values()) == [{"name": rig.name, "task": "t1", "wait": held}]
    assert [subject for subject, _ in rig.hub.sent] == ["slots.sw.m1"]
    rig.sides.hive = ""
    assert len(install(rig.store, rig.name, monkeypatch)) == 1
    assert idle.wait(rig.store.redis, "sw", rig.name) is None


@pytest.mark.parametrize("why", ["unknown slot operation 'install_wait'", "the store did not answer"])
@pytest.mark.feature("hive-install-wait-through-hub")
def test_a_wait_the_hub_does_not_register_is_ended_and_names_the_wait_on_a_time(rig: Rig, why: str) -> None:
    rig.hub.answer = {"ok": False, "error": why}
    with pytest.raises(SwarmError, match="--on time") as refused:
        declare(rig.login)
    assert why in str(refused.value) and "\n" not in str(refused.value)
    assert rig.held() is None
    assert rig.waiting() == {}


@pytest.mark.parametrize("wrote", [False, True])
@pytest.mark.feature("hive-install-wait-through-hub")
def test_a_hub_whose_answer_is_lost_leaves_no_wait(rig: Rig, monkeypatch: pytest.MonkeyPatch, wrote: bool) -> None:
    answer = rig.hub.request

    def lost(subject: str, data: bytes, timeout_ms: int) -> bytes:
        if wrote:
            answer(subject, data, timeout_ms)
        raise TimeoutError("no answer")

    monkeypatch.setattr(rig.hub, "request", lost)
    with pytest.raises(SwarmError, match="did not confirm it .*--on time"):
        declare(rig.login)
    assert rig.held() is None
    assert len(rig.waiting()) == wrote
    rig.sides.hive = ""
    assert install(rig.store, rig.name, monkeypatch) == []
    assert rig.waiting() == {}


@pytest.mark.parametrize("change", ["hive", "placement", "task", "wait", "kind", "unknown", "finished"])
@pytest.mark.feature("hive-install-wait-through-hub")
def test_the_hub_registers_only_the_standing_install_wait_of_the_senders_own_agent(rig: Rig, change: str) -> None:
    declare(rig.login)
    subject, request = rig.hub.sent[0]
    rig.store.redis.delete(WAITING)
    if change == "hive":
        request["hive"] = "m2"
    elif change == "placement":
        rig.sides.hive = ""
        agent_hives.place(rig.store, "sw", rig.name, "m2")
        rig.sides.hive = "m1"
    elif change == "task":
        request["request"]["task"] = "t2"
    elif change == "wait":
        request["request"]["wait"]["at"] += 1
    elif change == "kind":
        other = {"kind": "task", "target": "t9", "task": "t1"}
        idle.declare_wait(rig.login.redis, "sw", rig.name, AT + 60_000, "", AT, on=other)
        request["request"]["wait"] = rig.held()
    elif change == "unknown":
        request["request"]["name"] = "engineer@123456-99999"
    else:
        rig.sides.hive = ""
        [agent] = rig.store.agents("sw")
        rig.store.execution_registry.update("sw", replace(agent, state="finished"))
        rig.sides.hive = "m1"
    answer = json.loads(rig.hub.request(subject, json.dumps(request).encode(), 1))
    assert not answer["ok"]
    assert rig.waiting() == {}


@pytest.mark.feature("hive-install-wait-through-hub")
def test_every_other_wait_of_a_hive_asks_no_hub(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(waits, "time_problem", lambda target: "")
    declare(rig.login, "time", "2099-01-01T00:00Z")
    assert rig.held() is not None
    assert rig.hub.sent == [] and rig.waiting() == {}


@pytest.mark.feature("hive-install-wait-through-hub")
def test_the_workstation_registers_its_own_wait_and_asks_no_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch)
    rig.sides.hive = ""
    declare(rig.store)
    assert [entry["name"] for entry in rig.waiting().values()] == [rig.name]
    assert rig.hub.sent == []
    assert len(install(rig.store, rig.name, monkeypatch)) == 1


@pytest.mark.feature("hive-install-wait-through-hub")
def test_the_registered_check_fails_once_the_hub_registers_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import hive_install_wait

    assert hive_install_wait.holds()
    monkeypatch.setattr(slots, "_answer", lambda *args: True)
    assert not hive_install_wait.holds()

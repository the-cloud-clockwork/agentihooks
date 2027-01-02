"""A hive's work through our client: with a login in an account of its own, and with one in the account of the streams."""

import json
import os
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events import nats, nkey
from scripts.events.bus import PayloadTooLarge, StateConflict
from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.envelope import Envelope
from scripts.events.record_names import BELL
from scripts.events.subjects import exit_report, grant_request, inbox, slot_request, subject
from scripts.hive import execution_stop, nats_grant
from scripts.inbox import record_bell
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.record_layout import head_of
from scripts.inbox.record_store import Answering
from scripts.inbox.records import Step, Write, key_of
from scripts.swarm.keyspace import ROOT
from scripts.swarm.readiness import queue_name
from tests.events import nats_server
from tests.held_port import held_port

pytestmark = pytest.mark.xdist_group("nats-inbox")

API, RECORDS = "JS.swarm.API", "swarm-records"
SERVICES = (
    *(f"$JS.API.STREAM.{verb}.*" for verb in ("INFO", "MSG.GET")),
    f"$JS.API.DIRECT.GET.KV_{RECORDS}",
    *(f"$JS.API.CONSUMER.{verb}.*.*" for verb in ("INFO", "MSG.NEXT")),
    "$JS.ACK.>",
    f"$KV.{RECORDS}.>",
    "$KV.hives.>",
    "swarm.rig.>",
    "slots.rig.*",
    "exits.rig.*",
    "grants.rig.*",
    f"{BELL}*",
)
UNLIMITED = {**nats_grant.UNLIMITED, "imports": -1, "exports": -1, "wildcards": True, "conn": -1, "leaf": -1}
MAKES = ("CREATE", "UPDATE", "DELETE", "PURGE")


def here(name: str) -> str:
    return name.replace("$JS.API", API)


class Accounts:
    """A server with the account of the streams and one for members, and logins for both."""

    def __init__(self, folder: Path) -> None:
        self.operator = nkey.create(nkey.OPERATOR)
        system, self.streams, self.members = (nkey.create(nkey.ACCOUNT) for _ in range(3))
        self.port = held_port()
        exports = [{"name": one, "subject": one, "type": "service", "response_type": "Stream"} for one in SERVICES]
        exports.append({"name": "bells", "subject": f"{BELL}*", "type": "stream"})
        imports = [
            {"name": one["name"], "subject": one["subject"], "type": one["type"], "account": self.streams.public}
            | {"local_subject": here(one["subject"])}
            for one in exports
        ]
        claims = {"type": "operator", "version": 2, "system_account": system.public}
        settings = {
            "host": "127.0.0.1",
            "port": self.port,
            "max_control_line": 65536,
            "operator": nkey.encode_jwt(self.operator, self.operator.public, "op", claims),
            "system_account": system.public,
            "jetstream": {"store_dir": str(folder / "js"), "max_file_store": nats_server.STORE_LIMIT},
            "resolver": {"type": "full", "dir": str(folder / "jwt")},
            "resolver_preload": {
                system.public: self.account(system, UNLIMITED),
                self.streams.public: self.account(self.streams, nats_grant.ACCOUNT_LIMITS, exports=exports),
                self.members.public: self.account(self.members, UNLIMITED, imports=imports),
            },
        }
        self.config = folder / "nats.json"
        self.config.write_text(json.dumps(settings))

    def account(self, account: nkey.KeyPair, limits: dict[str, Any], **crossing: Any) -> str:
        claims = {"type": "account", "version": 2, "limits": limits, "default_permissions": {"pub": {}, "sub": {}}}
        return nkey.encode_jwt(self.operator, account.public, "account", {**claims, **crossing})

    def login(self, name: str, own_account: bool) -> str:
        """A member's login of today, or the same rights in the members' account without a consumer to make."""
        user = nkey.create(nkey.USER)
        claims = nats_grant.member_claims(user.public, ("rig",), member=name)
        if not own_account:
            return nkey.creds(nkey.encode_jwt(self.streams, user.public, name, claims), user.seed)
        allowed = [here(one) for one in claims["pub"]["allow"] if "CREATE" not in one and not one.startswith("$JS.FC.")]
        claims |= {"pub": {**claims["pub"], "allow": allowed}}
        claims |= {"sub": {"allow": [f"{inbox(user.public)}.>", f"{BELL}*"]}, "tags": [f"{nkey.API_TAG}{API}"]}
        return nkey.creds(nkey.encode_jwt(self.members, user.public, name, claims), user.seed)

    def open(self, credentials: str, provision: bool = False, scoped: bool = True) -> Any:
        url = f"nats://127.0.0.1:{self.port}"
        config = BusConfig(backend="nats", url=url, credentials=credentials, provision=provision, scoped=scoped)
        return nats.open_bus(config)


@pytest.fixture
def accounts(tmp_path: Path) -> Iterator[Accounts]:
    with nats_server.storage(tmp_path / "data") as data:
        data.mkdir(parents=True, exist_ok=True)
        found = Accounts(data)
        command = [nats_server.binary(), "-c", str(found.config)]
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            nats_server.wait_listening(found.port, process)
            yield found
        finally:
            process.terminate()
            process.wait(10)


@pytest.fixture
def hub(accounts: Accounts) -> Iterator[Any]:
    user = nkey.create(nkey.USER)
    login = nkey.creds(
        nkey.encode_jwt(accounts.streams, user.public, "hub", nats_grant.user_claims()),
        user.seed,
    )
    bus = accounts.open(login, provision=True)
    bus.for_swarm("rig")
    records = Answering(bus, RECORDS)
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    yield bus
    bus.close()


class Hive:
    """One member's client on the hub's streams, with every subject it published."""

    def __init__(self, name: str, hub: Any, bus: Any, fleet: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.name, self.hub, self.bus, self.fleet = name, hub, bus, fleet
        self.everything, self.records = Answering(hub, RECORDS), Answering(bus, RECORDS)
        self.admin = StoreClient(lambda: self.everything)
        self.client = StoreClient(lambda: self.records)
        self.asked: list[str] = []
        self.listened: list[str] = []
        for used in (bus, fleet):
            for name, seen in (("publish", self.asked), ("subscribe", self.listened)):
                monkeypatch.setattr(used._nc, name, self.noting(getattr(used._nc, name), seen))

    def noting(self, call: Callable[..., Any], seen: list[str]) -> Callable[..., Any]:
        async def noted(subject: str, *args: Any, **kwargs: Any) -> Any:
            seen.append(subject)
            return await call(subject, *args, **kwargs)

        return noted

    def verbs(self) -> set[str]:
        """What was asked of the API, without its name and the streams."""
        found = [one.split("API.", 1)[1].split(".") for one in self.asked if ".API." in one]
        return {".".join(part for part in parts if part.isupper() and part.isalpha()) for parts in found}

    def own(self, key: str) -> str:
        return f"{ROOT}:hive:{self.name}:{key}"

    def keeps_records(self) -> None:
        client, large = self.client, {f"f{number}": "x" * 900 for number in range(9000)}
        with client.pipeline() as pipe:
            pipe.set(self.own("quota"), "a")
            pipe.set(self.own("owner"), "b")
            pipe.execute()
        assert client.mget(self.own("quota"), self.own("owner"), f"{ROOT}:none") == ["a", "b", None]
        assert sorted(client.keys(self.own("*"))) == [self.own("owner"), self.own("quota")]
        assert client.delete(self.own("owner")) == 1 and client.keys(self.own("*")) == [self.own("quota")]
        self.admin.hset(f"{ROOT}:swarm:rig:seats", mapping=large)
        assert client.hgetall(f"{ROOT}:swarm:rig:seats") == large
        self.everything.load({key_of("row", str(number)): Write(b"x") for number in range(1500)})
        assert len(self.records.under("row")) == 1500

    def writes_no_stale_record(self) -> None:
        head = head_of(self.own("fence"))

        def put(value: bytes) -> Callable[[Step], None]:
            return lambda step: step.put(head, value)

        self.records.run(put(b"1"))
        step = Step(self.records)
        step.put(head, b"mine")
        self.everything.run(put(b"2"))
        with pytest.raises(StateConflict):
            self.records.commit(step)
        assert self.records.get(head).value == b"2"

    def hears_and_rings(self) -> None:
        for listener, sender in ((self.bus, self.hub), (self.hub, self.bus)):
            bell = record_bell.Bell(listener)
            bell.subscribe("agentihooks:wake")
            assert bell.get_message(timeout=5) is not None
            record_bell.publish(sender, "agentihooks:wake", "look")
            heard = bell.get_message(timeout=5)
            assert heard is not None and heard["data"] == "look"
            bell.close()

    def takes_an_offer(self) -> None:
        name, policy = queue_name("rig", "eng"), QueuePolicy()
        offer = Envelope(f"offer:{self.name}", "task.ready", "rig", "task", self.name, 1, 1, "hub", {"lane": "eng"})
        assert self.hub.queue(name, policy).offer(offer)
        queue = self.bus.queue(name, policy)
        delivery = queue.take(5000)
        assert delivery is not None and delivery.event == offer
        delivery.ack()
        assert queue.take(200) is None

    def keeps_state(self) -> None:
        state, key = self.bus.for_swarm("rig").state("spoke-work"), f"claim-{self.name}"
        first = state.create(key, b"one")
        second = state.update(key, b"two", first)
        assert state.get(key).value == b"two" and state.get(key).revision == second
        with pytest.raises(StateConflict):
            state.update(key, b"stale", first)
        assert [entry.value for entry in state.watch(key)] == [b"one", b"two"]

    def keeps_its_hive_record(self) -> None:
        """The fleet's buckets are read through a bus of their own, as scripts.events.state opens it."""
        self.hub.state("hives", fleet=True).create("other", b"theirs")
        fleet = self.fleet.state("hives", fleet=True)
        first = fleet.create(self.name, b"one")
        assert fleet.update(self.name, b"two", first) > first
        with pytest.raises(StateConflict):
            fleet.update(self.name, b"stale", first)
        found = fleet.get_many([self.name, "other", "none"])
        assert [entry and entry.value for entry in found] == [b"two", b"theirs", None]

    def asks_the_hub(self) -> None:
        for wanted in (ask("rig", self.name) for ask in (slot_request, exit_report, grant_request)):
            assert json.loads(self.bus.request(wanted, b"{}", 5000)) == {"answered": wanted}

    def reports_and_stops(self) -> None:
        started = Envelope(f"s:{self.name}", "execution.started", "rig", "execution", self.name, 1, 1, self.name, {})
        assert self.bus.for_swarm("rig").events.publish(subject("rig", "execution", "started"), started)
        wanted = execution_stop.stop_subject("rig", self.name)
        named = (execution_stop.durable("rig", self.name), wanted, execution_stop.POLICY)
        self.hub.for_swarm("rig").stops.consumer(*named)
        order = Envelope(f"stop:{self.name}", "execution.stop", "rig", "execution", self.name, 1, 1, "hub", {})
        assert self.hub.for_swarm("rig").stops.publish(wanted, order)
        consumer = self.bus.for_swarm("rig").stops.consumer(*named)
        [delivery] = consumer.fetch(1, 5000)
        assert delivery.event == order
        delivery.ack()
        assert consumer.fetch(1, 200) == []


@pytest.fixture
def hive(accounts: Accounts, hub: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str, bool], Hive]]:
    opened: list[Any] = []

    def answer(wanted: str, data: bytes) -> bytes:
        return json.dumps({"answered": wanted}).encode()

    hub.serve("slots.rig.*", "slots", answer)
    hub.serve("exits.rig.*", "exits", answer)
    hub.serve("grants.rig.*", "grants", answer)

    def member(name: str, own_account: bool) -> Hive:
        login = accounts.login(name, own_account)
        bus, fleet = accounts.open(login), accounts.open(login, scoped=False)
        opened.extend([bus, fleet])
        return Hive(name, hub, bus, fleet, monkeypatch)

    yield member
    for bus in opened:
        bus.close()


@pytest.mark.feature("member-account")
@pytest.mark.parametrize("own_account", [True, False], ids=["own account", "as today"])
def test_a_hive_does_its_whole_work(hive: Callable[[str, bool], Hive], own_account: bool) -> None:
    member = hive("m1", own_account)
    member.keeps_records()
    member.writes_no_stale_record()
    member.hears_and_rings()
    member.takes_an_offer()
    member.keeps_state()
    member.keeps_its_hive_record()
    member.asks_the_hub()
    member.reports_and_stops()
    named = {one.split(".API.")[0] for one in member.asked if ".API." in one}
    assert named == ({"JS.swarm"} if own_account else {"$JS"})
    made = {verb for verb in member.verbs() if any(word in verb for word in MAKES)}
    assert made == set()
    assert "DIRECT.GET" in member.verbs()
    written = [one for one in member.asked if f"$KV.{RECORDS}." in one]
    assert written and all(one.startswith(f"$KV.{RECORDS}.") for one in written)
    assert member.listened and all(one.startswith(("_INBOX", BELL)) for one in member.listened)


@pytest.mark.feature("member-account")
def test_many_state_keys_and_a_value_that_needs_pages(hive: Callable[[str, bool], Hive]) -> None:
    member = hive("m1", True)
    state = member.bus.for_swarm("rig").state("spoke-work")
    state.create("a", b"one")
    assert [entry and entry.value for entry in state.get_many(["a", "none", "a"])] == [b"one", None, b"one"]
    with pytest.raises(PayloadTooLarge, match="writes no pages"):
        state.create("large", os.urandom(2 << 20))
    assert state.get("large") is None
    assert not any(word in verb for verb in member.verbs() for word in MAKES)


@pytest.mark.feature("member-account")
def test_a_key_that_an_answer_lacks_is_asked_of_the_leader(
    hive: Callable[[str, bool], Hive], monkeypatch: pytest.MonkeyPatch
) -> None:
    member = hive("m1", True)
    member.everything.load({key_of("row", str(number)): Write(b"x") for number in range(1100)})
    whole = member.records._together

    async def short(subjects: list[str]) -> Any:
        held, upto, left = await whole(subjects)
        return {name: last for name, last in held.items() if not name.endswith("7")}, upto, left

    monkeypatch.setattr(member.records, "_together", short)
    assert len(member.records.under("row")) == 1100


@pytest.mark.feature("member-account")
def test_no_call_of_the_bus_waits_longer_than_an_answer_from_another_account_lives(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert nats.LOOP_RUN_S <= 110
    hub._loop.run(hub._nc.subscribe("quiet"))
    monkeypatch.setattr(nats, "LOOP_RUN_S", 0.2)
    with pytest.raises(TimeoutError):
        hub.request("quiet", b"", 200_000)

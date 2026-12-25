import json
import re
from dataclasses import replace
from fnmatch import fnmatchcase
from typing import Any

import pytest

from scripts import ci_hive_nats_grants
from scripts.events import record_names
from scripts.events.memory import subject_matches
from scripts.events.nats_batch import last_per_subject
from scripts.hive import auth, nats_grant, root_bus
from scripts.swarm.keyspace import ROOT
from tests.hive.test_nats_grant import (
    _offline_signer,  # pyright: ignore[reportPrivateUsage]
    _publish_refusals,  # pyright: ignore[reportPrivateUsage]
    _signed,  # pyright: ignore[reportPrivateUsage]
    _user_creds,  # pyright: ignore[reportPrivateUsage]
    _violations,  # pyright: ignore[reportPrivateUsage]
)
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit

BUCKET = f"$KV.{record_names.BUCKET}."
OWN = (
    f"{ROOT}:hive:m1",
    f"{ROOT}:hive:m1:quota",
    f"{ROOT}:hive:m1:owner:a@rig",
    f"{ROOT}:swarm:state:hive-m1:current",
    f"{ROOT}:swarm:state:scheduler-m1:current",
    f"{ROOT}:swarm:state:fencing:current",
    f"{ROOT}:swarm:rig:agents",
    f"{ROOT}:swarm:rig:claim:task-1:generation",
    f"{ROOT}:seat:eng@rig:learned",
    f"{ROOT}:seat-of:eng@rig:exit",
)
MASTERS = (
    f"{ROOT}:swarm:rig:config",
    f"{ROOT}:swarm:rig:agents:more",
    f"{ROOT}:swarm:slugs",
    f"{ROOT}:swarm:state:hive-m2:current",
    f"{ROOT}:swarm:state:scheduler:current",
    f"{ROOT}:seat:eng@rig:occupant",
    f"{ROOT}:names:taken",
    f"{ROOT}:inbox:item:1",
)
FOREIGN = (
    f"{ROOT}:hive:m10",
    f"{ROOT}:hive:m2:quota",
    f"{ROOT}:hives",
    f"{auth.PREFIX}:state:credentials:current",
    f"{auth.PREFIX}:nats-revoked",
)


def _records(key: str) -> tuple[str, str]:
    name = ".".join(record_names.token(part) for part in key.split(":"))
    return f"{BUCKET}k.{name}", f"{BUCKET}p.{name}.0a1b2c.f"


def _writes(allow: list[str], subject: str) -> bool:
    return any(subject_matches(pattern, subject) for pattern in allow)


@pytest.mark.feature("swarm-record-grants")
@pytest.mark.parametrize("master", [False, True])
def test_a_hive_may_write_the_records_of_exactly_the_keys_its_redis_user_may_write(master: bool) -> None:
    allow = nats_grant.member_claims("user", ("rig",), member="m1", master=master)["pub"]["allow"]
    patterns = auth.writable_keys("m1", master)

    for key in (*OWN, *MASTERS, *FOREIGN):
        expected = key in OWN or (master and key in MASTERS)
        assert any(fnmatchcase(key, pattern) for pattern in patterns) is expected, key
        assert [_writes(allow, subject) for subject in _records(key)] == [expected, expected], key
    assert not _writes(allow, f"{BUCKET}_gate")
    assert not _writes(allow, f"{BUCKET}k")


@pytest.mark.feature("swarm-record-grants")
def test_a_state_admin_writes_every_record_and_the_gate() -> None:
    allow = nats_grant.member_claims("user", ("rig",), member="m1", state_admin=True)["pub"]["allow"]

    assert all(_writes(allow, subject) for key in (*OWN, *MASTERS, *FOREIGN) for subject in _records(key))
    assert _writes(allow, f"{BUCKET}_gate")


@pytest.mark.feature("swarm-record-grants")
def test_only_a_state_admin_and_the_hive_endpoint_reach_the_login_records() -> None:
    logins = "swarm-login-records"
    reads = {f"$JS.API.{verb}.KV_{logins}" for verb in ("STREAM.INFO", "STREAM.MSG.GET", "CONSUMER.CREATE")}
    direct = [f"$JS.API.DIRECT.GET.KV_{bucket}" for bucket in (record_names.BUCKET, logins)]
    for master in (False, True):
        hive = nats_grant.member_claims("user", ("rig",), member="m1", master=master)
        assert logins not in json.dumps(hive)
        assert [subject for subject in hive["pub"]["allow"] if ".DIRECT." in subject] == direct[:1]
    admin = nats_grant.member_claims("user", ("rig",), member="m1", state_admin=True)
    for claims in (admin, nats_grant.hive_join_claims("user")):
        allow = claims["pub"]["allow"]
        assert {*reads, f"$JS.FC.KV_{logins}.>"} <= set(allow)
        assert [subject for subject in allow if ".DIRECT." in subject] == direct
        assert not [subject for subject in allow if subject.startswith("$JS.API.CONSUMER.INFO.KV_swarm-")]
        assert _writes(allow, f"$KV.{logins}.k.{record_names.token(auth.PREFIX)}.nats-revoked")


SERVICES = {
    "controller": (nats_grant.controller_claims, ("controller", "controller:epoch", "state:credentials:current")),
    "ledger": (
        lambda: {
            "pub": {"allow": list(ci_hive_nats_grants.LEDGER_PUBLISH)},
            "sub": {"allow": list(ci_hive_nats_grants.LEDGER_SUBSCRIBE)},
        },
        ("member:m1", "state:credentials:current"),
    ),
}


@pytest.mark.feature("swarm-record-grants")
@pytest.mark.parametrize("service", SERVICES)
def test_a_service_writes_every_swarm_key_and_the_login_keys_its_redis_user_may_write(service: str) -> None:
    claims, own = SERVICES[service]
    allow = claims()["pub"]["allow"]
    logins = {"controller", "controller:epoch", "member:m1", "state:credentials:current", "nats-revoked", "masters"}

    assert all(_writes(allow, subject) for key in (*OWN, *MASTERS, *FOREIGN[:3]) for subject in _records(key))
    for login in logins:
        name = ".".join(record_names.token(part) for part in f"{auth.PREFIX}:{login}".split(":"))
        for subject in (f"k.{name}", f"p.{name}.0a1b2c.f"):
            assert _writes(allow, f"$KV.swarm-login-records.{subject}") is (login in own), subject
            assert not _writes(allow, f"{BUCKET}{subject}")
    assert not _writes(allow, f"{BUCKET}_gate")
    assert record_names.LOGIN_ROOT == auth.PREFIX


@pytest.mark.feature("swarm-record-grants")
@pytest.mark.parametrize("service", SERVICES)
def test_a_service_uses_both_buckets_through_the_record_client_on_a_real_server(
    signer: nats_grant.Signer, service: str
) -> None:
    from scripts.events import nats
    from scripts.events.config import BusConfig
    from scripts.inbox import record_bell
    from scripts.inbox.record_store import Answering, RecordStore

    claims, own = SERVICES[service]
    hub = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=_user_creds(signer.account, "hub")))
    used = nats.open_bus(
        BusConfig(
            backend="nats",
            url=signer.url,
            credentials=_signed(signer, service, {**nats_grant.user_claims(), **claims()}),
            provision=False,
        )
    )
    try:
        for bucket, key in (
            (record_names.BUCKET, OWN[0]),
            (record_names.LOGIN_BUCKET, f"{auth.PREFIX}:{own[-1]}"),
        ):
            Answering(hub, bucket).provision()
            store = RecordStore(Answering(used, bucket))
            large = {f"f{number}": "x" * 200 for number in range(500)}
            store.transact([("hset", (key,), {"mapping": large})])
            assert store.read([("hgetall", (key,), {})]) == [large]
            assert store.scan(f"{key.rpartition(':')[0]}:*") == [key]
        bell = record_bell.Bell(used)
        bell.subscribe("agentihooks:wake")
        record_bell.publish(used, "agentihooks:wake", "ring")
        heard = [bell.get_message(timeout=5), bell.get_message(timeout=5)]
        assert [message and message["data"] for message in heard] == [1, "ring"]
        bell.close()
    finally:
        used.close()
        hub.close()


@pytest.mark.feature("swarm-record-grants")
def test_a_hive_reads_every_record_and_writes_only_its_own_on_a_real_server(signer: nats_grant.Signer) -> None:
    import nats as nats_client

    from scripts.events.nats import auth_options

    scoped = replace(signer, member_swarms={"m1": ("rig",)})
    credentials = nats_grant.mint(scoped, "m1")
    stream, seat, own = f"KV_{record_names.BUCKET}", _records(f"{ROOT}:seat:a:occupant")[0], _records(OWN[1])
    seen: list[Any] = []

    async def act(nc: Any) -> None:
        hub = await nats_client.connect(
            signer.url, allow_reconnect=False, **auth_options(_user_creds(signer.account, "hub"))
        )
        try:
            js = hub.jetstream()
            await js.add_stream(name=stream, subjects=[f"{BUCKET}>"], allow_direct=True)
            await js.publish(seat, b"taken")
            await js.publish(f"{BUCKET}_gate", b"redis")
            member = nc.jetstream()
            for subject in (*own, f"{BUCKET}_check.0a1b2c3d4e5f6071"):
                await member.publish(subject, b"mine", stream=stream)
            listing = {"deliver_policy": "last_per_subject", "ack_policy": "none", "filter_subjects": [f"{BUCKET}k.>"]}
            config = {**listing, "deliver_subject": nc.new_inbox(), "inactive_threshold": 5_000_000_000}
            wanted = json.dumps({"stream_name": stream, "config": config}).encode()
            created = json.loads((await nc.request(f"$JS.API.CONSUMER.CREATE.{stream}", wanted, timeout=5)).data)
            seen.append(created["num_pending"])
            seen.append((await member.get_last_msg(stream, f"{BUCKET}_gate")).data)
            seen.append((await member.stream_info(stream)).state.messages)
            seen.append(sorted([(await member.get_last_msg(stream, subject)).data for subject in (seat, own[0])]))
            seen.append(sorted(await last_per_subject(member, stream, [f"{BUCKET}k.>"])))
            bell = await nc.subscribe(f"{record_names.BELL}agentihooks=3Awake")
            await nc.publish(f"{record_names.BELL}agentihooks=3Awake", b"ring")
            seen.append((await bell.next_msg(timeout=5)).data)
        finally:
            await hub.close()

    assert _violations(scoped, credentials, act) == []
    assert seen == [2, b"redis", 5, sorted([b"mine", b"taken"]), sorted([seat, own[0]]), b"ring"]
    for refused in (seat, f"{BUCKET}_gate", *_records(FOREIGN[1]), _records(FOREIGN[-1])[0]):
        assert _publish_refusals(scoped, credentials, refused) == [
            f'nats: permissions violation for publish to "{refused.lower()}"'
        ]


@pytest.mark.feature("swarm-record-grants")
@pytest.mark.parametrize("master", [False, True])
def test_the_direct_answers_of_a_hive_show_no_record_it_could_not_read_without_them(
    signer: nats_grant.Signer, master: bool
) -> None:
    import nats as nats_client

    from scripts.events.nats import auth_options

    stream, logins = f"KV_{record_names.BUCKET}", f"KV_{record_names.LOGIN_BUCKET}"
    claims = nats_grant.member_claims("reader", ("rig",), member="m1", master=master)
    allow = claims["pub"]["allow"]
    direct = f"$JS.API.DIRECT.GET.{stream}"
    assert [subject for subject in allow if ".DIRECT." in subject] == [direct]
    held = {f"{BUCKET}_gate", *(subject for key in (*OWN, *MASTERS, *FOREIGN) for subject in _records(key))}
    seen: dict[str, set[str]] = {}

    async def fill(js: Any) -> None:
        await js.add_stream(name=stream, subjects=[f"{BUCKET}>"], allow_direct=True)
        await js.add_stream(name=logins, subjects=[f"$KV.{record_names.LOGIN_BUCKET}.>"], allow_direct=True)
        for subject in held:
            await js.publish(subject, b"held")
        await js.publish(f"$KV.{record_names.LOGIN_BUCKET}.k.secret", b"login")

    async def before(nc: Any) -> None:
        hub = await nats_client.connect(signer.url, **auth_options(_user_creds(signer.account, "hub")))
        try:
            await fill(hub.jetstream())
        finally:
            await hub.close()
        seen["listed"] = {*await last_per_subject(nc.jetstream(), stream, [f"{BUCKET}>"])}
        seen["single"] = {
            subject for subject in held if (await nc.jetstream().get_last_msg(stream, subject)).data == b"held"
        }

    async def after(nc: Any) -> None:
        replies = await nc.subscribe(nc.new_inbox())
        await nc.publish(direct, json.dumps({"multi_last": [">"]}).encode(), reply=replies.subject)
        answered: set[str] = set()
        while (headers := (await replies.next_msg(timeout=5)).headers or {}).get("Status") is None:
            answered.add(headers["Nats-Subject"])
        seen["direct"] = answered

    without = {**claims, "pub": {**claims["pub"], "allow": [subject for subject in allow if subject != direct]}}
    old = _signed(signer, "before", {**nats_grant.user_claims(), **without, "sub": {}})
    new = _signed(signer, "after", {**nats_grant.user_claims(), **claims, "sub": {}})
    assert _violations(signer, old, before) == []
    assert _violations(signer, new, after) == []
    assert seen == {"listed": held, "single": held, "direct": held}
    for refused in (f"$JS.API.DIRECT.GET.{logins}", f"$JS.API.DIRECT.GET.{logins}.$KV.swarm-login-records.k.secret"):
        assert _publish_refusals(signer, new, refused) == [
            f'nats: permissions violation for publish to "{refused.lower()}"'
        ]


def _signed_earlier() -> dict[str, Any]:
    """The rights of a hive login signed before hives had the direct get, which it keeps until it is signed again."""
    claims = nats_grant.member_claims("reader", ("rig",), member="m1")
    allow = [subject for subject in claims["pub"]["allow"] if ".DIRECT." not in subject]
    return {**claims, "pub": {**claims["pub"], "allow": allow}}


LOGINS = {
    "hive": lambda: nats_grant.member_claims("reader", ("rig",), member="m1"),
    "hive signed earlier": _signed_earlier,
    "state admin": lambda: nats_grant.member_claims("reader", ("rig",), member="m1", state_admin=True),
    "hive endpoint": lambda: nats_grant.hive_join_claims("reader"),
    **{service: claims for service, (claims, _) in SERVICES.items()},
}


@pytest.mark.feature("swarm-record-grants")
@pytest.mark.parametrize("login", LOGINS)
def test_a_login_reads_more_than_the_server_sends_ahead_on_a_real_server(signer: nats_grant.Signer, login: str) -> None:
    """The server sends about 2 MiB ahead of a consumer with flow control, then only heartbeats until its reader
    confirms."""
    import asyncio

    import nats as nats_client

    from scripts.events.nats import auth_options

    plain = login in ("hive", "hive signed earlier")
    held = (record_names.BUCKET, *([] if plain else [record_names.LOGIN_BUCKET]))
    credentials = _signed(signer, login, {**nats_grant.user_claims(), **LOGINS[login]()})
    inbox = "_INBOX.reader" if login not in SERVICES else "_INBOX"
    read: list[tuple[int, bool]] = []

    async def act(nc: Any) -> None:
        hub = await nats_client.connect(signer.url, **auth_options(_user_creds(signer.account, "hub")))
        try:
            for bucket in held:
                stream = f"KV_{bucket}"
                await hub.jetstream().add_stream(name=stream, subjects=[f"$KV.{bucket}.>"])
                for number in range(50):
                    await hub.jetstream().publish(f"$KV.{bucket}.k.{number}", b"." * 100_000)
                replies = await nc.subscribe(f"{inbox}.{bucket}")
                config = {
                    "deliver_policy": "last_per_subject",
                    "ack_policy": "none",
                    "filter_subjects": [f"$KV.{bucket}.k.>"],
                    "deliver_subject": replies.subject,
                    "flow_control": True,
                    "idle_heartbeat": 1_000_000_000,
                }
                wanted = json.dumps({"stream_name": stream, "config": config}).encode()
                await nc.publish(f"$JS.API.CONSUMER.CREATE.{stream}", wanted, reply=f"{inbox}.created")
                got, confirmed = 0, False
                async with asyncio.timeout(10):
                    while got < 50:
                        message = await replies.next_msg(timeout=5)
                        if (message.headers or {}).get("Status") != "100":
                            got += 1
                        elif asked := message.reply or message.headers.get("Nats-Consumer-Stalled"):
                            confirmed = True
                            await nc.publish(asked, b"")
                read.append((got, confirmed))
        finally:
            await hub.close()

    assert _violations(signer, credentials, act) == []
    assert read == [(50, True)] * len(held)


@pytest.mark.feature("swarm-record-grants")
@pytest.mark.parametrize("bucket", [record_names.BUCKET, record_names.LOGIN_BUCKET, "ci-lab-records"])
def test_a_large_read_needs_the_right_to_confirm_it_and_names_that_right_when_it_is_missing(
    signer: nats_grant.Signer, bucket: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events import nats
    from scripts.events.config import BusConfig
    from scripts.inbox.record_store import Answering
    from scripts.inbox.records import Write, key_of
    from scripts.storage.errors import NotPermitted

    def login(name: str, *allowed: str) -> Any:
        claims = nats_grant.user_claims()
        if allowed:
            claims |= {"pub": {"allow": ["$JS.API.>", *allowed]}}
        credentials = _signed(signer, name, claims)
        return nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=credentials, provision=not allowed))

    def listed(bus: Any) -> set[str]:
        """The names a login without direct answers lists, since only that one reads through a consumer."""
        found = Answering(bus, bucket)
        monkeypatch.setattr(found, "_direct", False)
        return {*found.under("row")}

    names = [key_of("row", str(number)) for number in range(12_000)]
    owner = login("owner")
    reader, refused = login("reader", f"$JS.FC.KV_{bucket}.>"), login("refused", "$JS.FC.KV_other.>")
    try:
        records = Answering(owner, bucket)
        records.provision()
        records.load(dict.fromkeys(names, Write(b"." * 1000)))
        publish, confirmed = reader._nc.publish, list[str]()

        async def noted(subject: str, *args: Any, **kwargs: Any) -> None:
            confirmed.append(subject)
            await publish(subject, *args, **kwargs)

        monkeypatch.setattr(reader._nc, "publish", noted)
        assert listed(reader) == {*names}
        confirms = [subject for subject in confirmed if subject.startswith("$JS.FC.")]
        assert confirms and all(
            re.fullmatch(rf"\$JS\.FC\.KV_{bucket}\.[A-Za-z0-9]+\.[A-Za-z0-9]+", subject) for subject in confirms
        ), confirms
        with pytest.raises(NotPermitted, match=re.escape(f'publish to "$js.fc.kv_{bucket}.')):
            listed(refused)
    finally:
        for bus in (refused, reader, owner):
            bus.close()


@pytest.mark.feature("swarm-record-grants")
@pytest.mark.parametrize(("login", "direct"), [("hive signed earlier", False), ("hive", True), ("state admin", True)])
def test_a_hive_uses_the_record_client_with_and_without_the_direct_get(
    signer: nats_grant.Signer, login: str, direct: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events import nats
    from scripts.events.config import BusConfig
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    hub = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=_user_creds(signer.account, "hub")))
    credentials = _signed(signer, login, {**nats_grant.user_claims(), **LOGINS[login](), "sub": {}})
    used = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=credentials, provision=False))
    asked: list[str] = []
    publish = used._nc.publish

    async def noted(subject: str, *args: Any, **kwargs: Any) -> None:
        asked.append(subject)
        await publish(subject, *args, **kwargs)

    monkeypatch.setattr(used._nc, "publish", noted)
    try:
        everything = Answering(hub, record_names.BUCKET, record_names.LOGIN_BUCKET)
        everything.provision()
        everything.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        admin = StoreClient(None, lambda: everything)
        client = StoreClient(None, lambda: Answering(used, record_names.BUCKET, record_names.LOGIN_BUCKET))
        large = {f"f{number}": "x" * 900 for number in range(9000)}
        admin.hset(f"{ROOT}:swarm:rig:seats", mapping=large)
        admin.set(f"{ROOT}:names:taken", "one")
        with client.pipeline() as pipe:
            pipe.set(OWN[0], "a")
            pipe.set(OWN[2], "b")
            pipe.execute()
        client.get(OWN[0])
        asked.clear()
        assert client.mget(OWN[0], OWN[2], f"{ROOT}:names:taken") == ["a", "b", "one"]
        heads = [subject for subject in asked if ".DIRECT.GET." in subject or ".STREAM.MSG.GET." in subject]
        assert (len(heads) == 1) is direct
        assert client.hgetall(f"{ROOT}:swarm:rig:seats") == large
        assert sorted(client.keys(f"{ROOT}:hive:m1*")) == sorted([OWN[0], OWN[2]])
        assert any(subject.startswith("$JS.API.DIRECT.") for subject in asked) is direct
    finally:
        used.close()
        hub.close()


@pytest.mark.feature("swarm-record-grants")
def test_two_keys_a_hive_reads_one_by_one_are_never_of_two_steps(
    signer: nats_grant.Signer, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from scripts.events import nats
    from scripts.events.config import BusConfig
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_layout import head_of
    from scripts.inbox.record_store import Answering

    hub = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=_user_creds(signer.account, "hub")))
    credentials = _signed(signer, "hive", {**nats_grant.user_claims(), **_signed_earlier(), "sub": {}})
    used = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=credentials, provision=False))
    one, two = OWN[0], OWN[2]
    read, written = used._js.get_msg, list[str]()

    try:
        everything = Answering(hub, record_names.BUCKET, record_names.LOGIN_BUCKET)
        everything.provision()
        everything.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        admin = StoreClient(None, lambda: everything)
        client = StoreClient(None, lambda: Answering(used, record_names.BUCKET, record_names.LOGIN_BUCKET))

        def write(value: str) -> None:
            with admin.pipeline() as pipe:
                pipe.set(one, value)
                pipe.set(two, value)
                pipe.execute()

        async def between(stream: str, subject: str) -> Any:
            if subject == BUCKET + head_of(two) and not written:
                await first.wait()
                written.append("new")
                await asyncio.to_thread(write, "new")
            found = await read(stream, subject=subject)
            if subject == BUCKET + head_of(one):
                first.set()
            return found

        first = asyncio.Event()
        write("old")
        monkeypatch.setattr(used._js, "get_msg", between)
        assert client.mget(one, two) == ["new", "new"]
        assert written == ["new"]
    finally:
        used.close()
        hub.close()


@pytest.mark.feature("swarm-record-grants")
@pytest.mark.parametrize("refused", ["first", "middle", "last"])
def test_a_step_is_refused_by_the_name_of_the_record_it_may_not_write(signer: nats_grant.Signer, refused: str) -> None:
    from scripts.events import nats
    from scripts.events.bus import StateRefused
    from scripts.events.config import BusConfig
    from scripts.inbox.records import Records, Step

    names = ("first", "middle", "last")
    prefix = f"$KV.{record_names.BUCKET}."
    allowed = ["$JS.API.>", f"{prefix}_check.*", *(prefix + name for name in names if name != refused)]
    claims = nats_grant.user_claims()
    owner, writer = (
        nats.open_bus(
            BusConfig(backend="nats", url=signer.url, credentials=_signed(signer, name, given), provision=provision)
        )
        for name, given, provision in (
            ("owner", claims, True),
            ("writer", {**claims, "pub": {"allow": allowed}}, False),
        )
    )

    def body(step: Step) -> None:
        for name in names:
            step.put(name, b"x")

    try:
        Records(owner, record_names.BUCKET).provision()
        with pytest.raises(StateRefused, match=re.escape(f'publish to "{prefix.lower()}{refused}"')):
            Records(writer, record_names.BUCKET).run(body)
        assert Records(owner, record_names.BUCKET).names() == []
    finally:
        for bus in (writer, owner):
            bus.close()


@pytest.mark.feature("swarm-record-grants")
def test_a_master_hive_of_three_swarms_keeps_a_login_the_server_takes() -> None:
    swarms = ("a" * 9, "b" * 16, "c" * 32)
    signed = replace(_offline_signer(), member_swarms={"0123456789abcdef": swarms})

    login = nats_grant.mint(signed, "0123456789abcdef", master=True)

    assert len(login) <= 60_000 < root_bus.CONTROL_LINE - root_bus.CONNECT_ROOM


@pytest.mark.feature("swarm-record-grants")
@pytest.mark.parametrize(
    ("pattern", "names"),
    [
        ("a:b", ["k.a.b", "p.a.b.*.*"]),
        ("a:*:c", ["k.a.*.c", "p.a.*.c.*.*"]),
        ("a:b@c.d:*", ["k.a.b=40c=2Ed.>", "p.a.b=40c=2Ed.>"]),
        ("a::b", ["k.a.=.b", "p.a.=.b.*.*"]),
    ],
)
def test_a_key_pattern_covers_its_heads_and_its_parts(pattern: str, names: list[str]) -> None:
    assert record_names.covering(pattern) == [f"{BUCKET}{name}" for name in names]

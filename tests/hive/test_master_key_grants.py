from __future__ import annotations

import argparse
import secrets
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

import pytest

if TYPE_CHECKING:
    import fakeredis

from scripts.hive import auth, cli, hive_state, registry, server
from scripts.inbox.seats import SeatRegistry
from scripts.swarm import cli as swarm_cli
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_v2.masters_channel import MastersChannel

PUBLIC = "redis://example.test/0"
MASTER_SUFFIXES = (
    "swarm:proof:masters-channel",
    "swarm:proof:masters-channel:read",
    "swarm:proof:masters",
    "swarm:proof:master-move",
    "swarm:proof:master-launch-lock",
    "swarm:proof:master-start",
    "swarm:proof:master-affinity",
    "swarm:proof:launch-assignments",
    "swarm:proof:launch-checks",
    "swarm:proof:config",
    "swarm:proof:focus-push-off",
    "swarm:proof:focus-push-pending",
    "swarm:proof:focus-push-pending-off",
    "swarm:proof:history",
    "swarm:proof:retire-failures",
    "swarm:proof:retired-process",
    "swarm:proof:unbound-since",
    "swarm:index",
    "swarm:models",
    "swarm:state:names:revision",
    "swarm:state:names:current",
    "swarm:state:names:history:proof",
    "swarm:state:names:projected",
    "swarm:state:names:published",
    "seat:master@proof",
    "seat:master@proof:history",
    "seat-of:proof-master",
    "seat-index:proof",
    "seat-legacy:proof",
    "culture:proof",
    "names:proof",
    "inbox:item:proof",
)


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


def _settle(admin: fakeredis.FakeRedis, *member_ids: str) -> None:
    auth.settle_masters(admin, {auth.MASTERS_ENV: ",".join(member_ids)})


def _grant(server: fakeredis.FakeServer, admin: fakeredis.FakeRedis, member_id: str) -> fakeredis.FakeRedis:
    pw = secrets.token_urlsafe()
    auth._set_user(admin, member_id, pw)
    return _login(server, member_id, pw)


def _writes(admin: fakeredis.FakeRedis, member_id: str, suffix: str) -> bool:
    granted = admin.acl_getuser(f"hive-{member_id}")
    assert isinstance(granted, dict)
    return any(
        fnmatchcase(f"{ROOT}:{suffix}", pattern.removeprefix("~"))
        for pattern in cast(list[str], granted["keys"])
        if pattern.startswith("~")
    )


def _password(grant: dict[str, str]) -> str:
    return urlsplit(grant["redis_url"]).password or ""


def _swarm(admin: fakeredis.FakeRedis) -> None:
    RedisStore(admin).create(SwarmConfig("proof", "/repo", 1, 1, state="running"))
    SeatRegistry(admin).occupy("master@proof", "proof-master", 1)


def _serve(admin: fakeredis.FakeRedis, monkeypatch: pytest.MonkeyPatch, listed: str) -> None:
    class Endpoint:
        server_address = ("127.0.0.1", 8770)

        def serve_forever(self) -> None:
            return None

    monkeypatch.setenv(auth.MASTERS_ENV, listed)
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    monkeypatch.setattr(server, "make_server", lambda *args, **kwargs: Endpoint())
    assert cli.main(["serve", "--redis-url", PUBLIC]) == 0


def _start_pod(
    server_: fakeredis.FakeServer, admin: fakeredis.FakeRedis, monkeypatch: pytest.MonkeyPatch, ledger: str
) -> fakeredis.FakeRedis:
    joined = server._grant("refresh", admin, ledger, PUBLIC, None)
    member = _login(server_, joined["id"], _password(joined))
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", joined["id"])
    monkeypatch.setattr(cli, "redis_client", lambda: member)
    settings = ["ephemeral=yes", "draining=no", "excluded="]
    assert cli.main(["set", "--keep", "--reason", "the worker started", joined["id"], *settings]) == 0
    return member


def _set_effort(member: fakeredis.FakeRedis) -> None:
    swarm_cli.cmd_set(
        RedisStore(member), argparse.Namespace(slug="proof", pairs=["effort-min=low", "effort-max=xhigh"])
    )


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.feature("hive-master-key-grants")
def test_a_worker_only_member_keeps_master_keys_unwritable(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], registered: bool
) -> None:
    from redis.exceptions import NoPermissionError

    server_, admin = clients
    _settle(admin, "m2")
    if registered:
        registry.update(admin, "m1", ["excluded="])
    member = _grant(server_, admin, "m1")

    for suffix in MASTER_SUFFIXES:
        assert not _writes(admin, "m1", suffix), suffix
        with pytest.raises(NoPermissionError):
            member.set(f"{ROOT}:{suffix}", "write")
    with pytest.raises(NoPermissionError):
        member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post")
    with pytest.raises(NoPermissionError):
        member.hset(f"{ROOT}:swarm:proof:masters-channel:read", "master@proof", 1)
    assert member.hset(f"{ROOT}:hive:m1:readings", "worker", "kept") == 1


@pytest.mark.feature("hive-master-key-grants")
def test_a_master_capable_member_can_append_and_read_the_masters_channel(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    server_, admin = clients
    _settle(admin, "m1")
    SeatRegistry(admin).occupy("master@proof", "proof-master", 1)
    member = _grant(server_, admin, "m1")
    channel = MastersChannel(member)

    assert member.acl_whoami() == "hive-m1"
    posted = channel.post("proof", "proof-master", "master on hive", 1)
    assert posted.number == 1
    assert channel.unread("proof", "proof-master") == [posted]
    assert admin.llen(channel.key("proof")) == 1
    assert admin.hget(f"{channel.key('proof')}:read", "master@proof") == "1"
    assert channel.unread("proof", "proof-master") == []


@pytest.mark.feature("hive-master-key-grants")
def test_a_master_capable_member_writes_the_traced_master_keys_only(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    from redis.exceptions import NoPermissionError

    server_, admin = clients
    _settle(admin, "m1")
    member = _grant(server_, admin, "m1")

    for suffix in MASTER_SUFFIXES:
        assert _writes(admin, "m1", suffix), suffix
        assert member.set(f"{ROOT}:{suffix}", "write")
    for suffix in (
        "hive:m2:inbox:item:private",
        "hive:members",
        "hives",
        "unrelated:private",
    ):
        assert not _writes(admin, "m1", suffix), suffix
        with pytest.raises(NoPermissionError):
            member.set(f"{ROOT}:{suffix}", "write")
    with pytest.raises(NoPermissionError):
        member.set("outside:private", "write")
    with pytest.raises(NoPermissionError):
        member.set(f"{auth.PREFIX}:state:credentials:current", "[]")


@pytest.mark.parametrize("capable", [False, True])
@pytest.mark.feature("hive-master-key-grants")
def test_regrant_updates_master_capability_without_widening_worker_members(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], capable: bool
) -> None:
    from redis.exceptions import NoPermissionError

    server_, admin = clients
    master = auth.mint(admin, "candidate", PUBLIC)
    worker = auth.mint(admin, "worker", PUBLIC)
    member_id = master["id"]
    before = admin.acl_getuser(f"hive-{member_id}")
    worker_before = admin.acl_getuser(f"hive-{worker['id']}")

    _settle(admin, *([member_id] if capable else []))

    after = admin.acl_getuser(f"hive-{member_id}")
    assert isinstance(before, dict)
    assert isinstance(after, dict)
    for field in ("passwords", "flags", "channels", "categories"):
        assert after[field] == before[field], field
    assert admin.acl_getuser(f"hive-{worker['id']}") == worker_before
    member = _login(server_, member_id, _password(master))
    for suffix in MASTER_SUFFIXES:
        assert _writes(admin, member_id, suffix) is capable, suffix
    if capable:
        assert member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post") == 1
    else:
        with pytest.raises(NoPermissionError):
            member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post")
    worker_member = _login(server_, worker["id"], _password(worker))
    with pytest.raises(NoPermissionError):
        worker_member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post")


@pytest.mark.feature("hive-master-key-grants")
def test_settling_without_the_member_removes_its_master_grants(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    from redis.exceptions import NoPermissionError

    server_, admin = clients
    minted = auth.mint(admin, "candidate", PUBLIC)
    member_id = minted["id"]
    _settle(admin, member_id)
    member = _login(server_, member_id, _password(minted))
    assert member.rpush(f"{ROOT}:swarm:proof:masters-channel", "before") == 1

    _settle(admin)

    assert auth.masters(admin) == frozenset()
    for suffix in MASTER_SUFFIXES:
        assert not _writes(admin, member_id, suffix), suffix
    with pytest.raises(NoPermissionError):
        member.rpush(f"{ROOT}:swarm:proof:masters-channel", "after")
    assert member.hset(f"{ROOT}:hive:{member_id}:readings", "worker", "kept") == 1


@pytest.mark.feature("hive-master-key-grants")
def test_an_endpoint_without_the_setting_keeps_the_stored_master_members(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    _, admin = clients
    minted = auth.mint(admin, "candidate", PUBLIC)
    _settle(admin, minted["id"])

    auth.settle_masters(admin, {})

    assert auth.masters(admin) == {minted["id"]}
    assert _writes(admin, minted["id"], "swarm:proof:masters-channel")


@pytest.mark.parametrize("listed", ["not a member id", "m1,../m2"])
@pytest.mark.feature("hive-master-key-grants")
def test_a_malformed_master_member_list_is_refused_before_any_write(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], listed: str
) -> None:
    _, admin = clients

    with pytest.raises(auth.HiveError, match=auth.MASTERS_ENV):
        auth.settle_masters(admin, {auth.MASTERS_ENV: listed})

    assert auth.masters(admin) == frozenset()


@pytest.mark.feature("hive-master-key-grants")
def test_listed_masters_names_each_comma_separated_member_id() -> None:
    assert auth.listed_masters({auth.MASTERS_ENV: "m2,m1"}) == ("m1", "m2")


@pytest.mark.feature("hive-master-key-grants")
def test_a_refused_master_member_write_names_the_underlying_refusal(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import StoreError

    _, admin = clients

    def _amend(*_args: object, **_kwargs: object) -> None:
        raise StoreError("down")

    monkeypatch.setattr(hive_state, "amend", _amend)

    with pytest.raises(auth.StoreRefused, match=r"^Redis refused the master capable members \(down\)$"):
        auth.settle_masters(admin, {auth.MASTERS_ENV: "m1"})

    assert auth.masters(admin) == frozenset()


@pytest.mark.parametrize("capable", [False, True])
@pytest.mark.feature("hive-master-key-grants")
def test_refresh_preserves_the_members_role_grants(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], capable: bool
) -> None:
    from redis.exceptions import NoPermissionError

    server_, admin = clients
    minted = auth.mint(admin, "candidate", PUBLIC)
    member_id = minted["id"]
    _settle(admin, *([member_id] if capable else []))

    refreshed = auth.refresh(admin, minted["ledger_credential"], PUBLIC)

    member = _login(server_, member_id, _password(refreshed))
    assert member.acl_whoami() == f"hive-{member_id}"
    for suffix in MASTER_SUFFIXES:
        assert _writes(admin, member_id, suffix) is capable, suffix
    if capable:
        assert member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post") == 1
    else:
        with pytest.raises(NoPermissionError):
            member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post")


@pytest.mark.feature("hive-master-key-grants")
@pytest.mark.parametrize("operation", ["regrant", "refresh"])
def test_worker_owned_records_cannot_authorize_master_grants(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    from redis.exceptions import NoPermissionError

    server_, admin = clients
    minted = auth.mint(admin, "worker", PUBLIC)
    member_id = minted["id"]
    member = _login(server_, member_id, _password(minted))
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", member_id)
    registry.update(member, member_id, ["excluded=", "master-swarms=proof", "capabilities=master"])
    with pytest.raises(NoPermissionError):
        hive_state.amend(hive_state.credentials(member, auth.PREFIX), auth.MASTERS, lambda _: [member_id])

    if operation == "regrant":
        auth.regrant(admin)
    else:
        refreshed = auth.refresh(admin, minted["ledger_credential"], PUBLIC)
        member = _login(server_, member_id, _password(refreshed))

    assert auth.masters(admin) == frozenset()
    with pytest.raises(NoPermissionError):
        member.rpush(f"{ROOT}:swarm:proof:masters-channel", "worker post")
    with pytest.raises(NoPermissionError):
        member.hset(f"{ROOT}:swarm:proof:masters-channel:read", "master@proof", 1)


def _first_start(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch, capable: bool
) -> fakeredis.FakeRedis:
    from redis.exceptions import NoPermissionError

    server_, admin = clients
    _swarm(admin)
    minted = auth.mint(admin, "new hive", PUBLIC)
    member_id = minted["id"]
    _serve(admin, monkeypatch, member_id if capable else "")

    member = _start_pod(server_, admin, monkeypatch, minted["ledger_credential"])

    assert member.acl_whoami() == f"hive-{member_id}"
    with pytest.raises(NoPermissionError):
        member.set(f"{auth.PREFIX}:state:credentials:current", "[]")
    shown = registry.show(admin, member_id)
    assert shown is not None
    assert shown["excluded"] == []
    return member


@pytest.mark.feature("hive-master-grant-startup")
def test_first_startup_as_the_member_login_lets_a_listed_master_post_and_set_the_effort_range(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, admin = clients
    member = _first_start(clients, monkeypatch, True)

    posted = MastersChannel(member).post("proof", "proof-master", "master after first startup", 1)
    _set_effort(member)

    assert posted.number == 1
    assert admin.llen(f"{ROOT}:swarm:proof:masters-channel") == 1
    config = RedisStore(admin).config("proof")
    assert (config.effort_min, config.effort_max) == ("low", "xhigh")


@pytest.mark.feature("hive-master-grant-startup")
def test_first_startup_as_the_member_login_keeps_an_unlisted_member_off_master_keys(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch
) -> None:
    from redis.exceptions import NoPermissionError

    _, admin = clients
    member = _first_start(clients, monkeypatch, False)

    with pytest.raises(NoPermissionError):
        MastersChannel(member).post("proof", "proof-master", "worker after first startup", 1)
    with pytest.raises(NoPermissionError):
        _set_effort(member)
    assert admin.llen(f"{ROOT}:swarm:proof:masters-channel") == 0
    config = RedisStore(admin).config("proof")
    assert (config.effort_min, config.effort_max) == ("medium", "high")

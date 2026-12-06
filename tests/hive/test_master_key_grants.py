from __future__ import annotations

import secrets
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

import pytest

if TYPE_CHECKING:
    import fakeredis

from scripts.hive import auth, registry
from scripts.inbox.seats import SeatRegistry
from scripts.swarm.keyspace import ROOT
from scripts.swarm_v2.masters_channel import MastersChannel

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
    "swarm:proof:history",
    "swarm:proof:retire-failures",
    "swarm:proof:retired-process",
    "swarm:proof:unbound-since",
    "swarm:index",
    "swarm:state:names:revision",
    "swarm:state:names:current",
    "swarm:state:names:history:proof",
    "swarm:state:names:projected",
    "swarm:state:names:published",
    "seat:master@proof",
    "seat:master@proof:history",
    "seat-of:proof-master",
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


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.feature("hive-master-key-grants")
def test_a_worker_only_member_keeps_master_keys_unwritable(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], registered: bool
) -> None:
    from redis.exceptions import NoPermissionError

    server, admin = clients
    if registered:
        registry.update(admin, "m1", ["excluded=master"])
    member = _grant(server, admin, "m1")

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
    server, admin = clients
    registry.update(admin, "m1", ["excluded="])
    SeatRegistry(admin).occupy("master@proof", "proof-master", 1)
    member = _grant(server, admin, "m1")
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

    server, admin = clients
    registry.update(admin, "m1", ["excluded=eng"])
    member = _grant(server, admin, "m1")

    for suffix in MASTER_SUFFIXES:
        assert _writes(admin, "m1", suffix), suffix
        assert member.set(f"{ROOT}:{suffix}", "write")
    for suffix in ("hive:m2:inbox:item:private", "hive:members", "unrelated:private"):
        with pytest.raises(NoPermissionError):
            member.set(f"{ROOT}:{suffix}", "write")
    with pytest.raises(NoPermissionError):
        member.set("outside:private", "write")
    with pytest.raises(NoPermissionError):
        member.acl_setuser("unrelated", enabled=True, nopass=True)


@pytest.mark.parametrize("capable", [False, True])
@pytest.mark.feature("hive-master-key-grants")
def test_regrant_updates_master_capability_without_widening_worker_members(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], capable: bool
) -> None:
    from redis.exceptions import NoPermissionError

    server, admin = clients
    master = auth.mint(admin, "candidate", "redis://example.test/0")
    worker = auth.mint(admin, "worker", "redis://example.test/0")
    member_id = master["id"]
    registry.update(admin, member_id, [f"excluded={'' if capable else 'master'}"])
    registry.update(admin, worker["id"], ["excluded=master"])
    before = admin.acl_getuser(f"hive-{member_id}")
    worker_before = admin.acl_getuser(f"hive-{worker['id']}")

    auth.regrant(admin)

    after = admin.acl_getuser(f"hive-{member_id}")
    assert isinstance(before, dict)
    assert isinstance(after, dict)
    for field in ("passwords", "flags", "channels", "categories"):
        assert after[field] == before[field], field
    assert admin.acl_getuser(f"hive-{worker['id']}") == worker_before
    member = _login(server, member_id, urlsplit(master["redis_url"]).password or "")
    for suffix in MASTER_SUFFIXES:
        assert _writes(admin, member_id, suffix) is capable, suffix
    if capable:
        assert member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post") == 1
    else:
        with pytest.raises(NoPermissionError):
            member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post")
    worker_member = _login(server, worker["id"], urlsplit(worker["redis_url"]).password or "")
    with pytest.raises(NoPermissionError):
        worker_member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post")


@pytest.mark.feature("hive-master-key-grants")
def test_regrant_removes_master_grants_after_role_demotion(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    from redis.exceptions import NoPermissionError

    server, admin = clients
    minted = auth.mint(admin, "candidate", "redis://example.test/0")
    member_id = minted["id"]
    registry.update(admin, member_id, ["excluded="])
    auth.regrant(admin)
    member = _login(server, member_id, urlsplit(minted["redis_url"]).password or "")
    assert member.rpush(f"{ROOT}:swarm:proof:masters-channel", "before") == 1

    registry.update(admin, member_id, ["excluded=master"])
    auth.regrant(admin)

    for suffix in MASTER_SUFFIXES:
        assert not _writes(admin, member_id, suffix), suffix
    with pytest.raises(NoPermissionError):
        member.rpush(f"{ROOT}:swarm:proof:masters-channel", "after")
    assert member.hset(f"{ROOT}:hive:{member_id}:readings", "worker", "kept") == 1


@pytest.mark.parametrize("capable", [False, True])
@pytest.mark.feature("hive-master-key-grants")
def test_refresh_preserves_the_members_role_grants(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], capable: bool
) -> None:
    from redis.exceptions import NoPermissionError

    server, admin = clients
    minted = auth.mint(admin, "candidate", "redis://example.test/0")
    member_id = minted["id"]
    registry.update(admin, member_id, [f"excluded={'' if capable else 'master'}"])

    refreshed = auth.refresh(admin, minted["ledger_credential"], "redis://example.test/0")

    member = _login(server, member_id, urlsplit(refreshed["redis_url"]).password or "")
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
def test_worker_owned_registry_cannot_authorize_master_grants(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    from redis.exceptions import NoPermissionError

    server, admin = clients
    minted = auth.mint(admin, "worker", "redis://example.test/0")
    member_id = minted["id"]
    registry.update(admin, member_id, ["excluded=master"])
    member = _login(server, member_id, urlsplit(minted["redis_url"]).password or "")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", member_id)
    registry.update(member, member_id, ["excluded="])

    if operation == "regrant":
        auth.regrant(admin)
    else:
        refreshed = auth.refresh(admin, minted["ledger_credential"], "redis://example.test/0")
        member = _login(server, member_id, urlsplit(refreshed["redis_url"]).password or "")

    with pytest.raises(NoPermissionError):
        member.rpush(f"{ROOT}:swarm:proof:masters-channel", "worker post")
    with pytest.raises(NoPermissionError):
        member.hset(f"{ROOT}:swarm:proof:masters-channel:read", "master@proof", 1)


@pytest.mark.feature("hive-master-key-grants")
def test_first_startup_reconciles_grants_after_master_capability_settles(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    server, admin = clients
    minted = auth.mint(admin, "new hive", "redis://example.test/0")
    member_id = minted["id"]
    refreshed = auth.refresh(admin, minted["ledger_credential"], "redis://example.test/0")
    member = _login(server, member_id, urlsplit(refreshed["redis_url"]).password or "")
    registry.update(admin, member_id, ["excluded="])
    SeatRegistry(admin).occupy("master@proof", "proof-master", 1)

    posted = MastersChannel(member).post("proof", "proof-master", "master after first startup", 1)

    assert posted.number == 1
    assert admin.llen(f"{ROOT}:swarm:proof:masters-channel") == 1

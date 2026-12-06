from __future__ import annotations

from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

import pytest

if TYPE_CHECKING:
    import fakeredis

from scripts.hive import auth, invite, registry
from scripts.hive import server as hive_server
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
    minted = auth.mint(admin, "laptop", "redis://example.test/0")
    member_id = minted["id"]
    if registered:
        registry.update(admin, member_id, ["excluded=master"])
    member = _login(server, member_id, urlsplit(minted["redis_url"]).password or "")

    for suffix in MASTER_SUFFIXES:
        assert not _writes(admin, member_id, suffix), suffix
        with pytest.raises(NoPermissionError):
            member.set(f"{ROOT}:{suffix}", "write")
    with pytest.raises(NoPermissionError):
        member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post")
    with pytest.raises(NoPermissionError):
        member.hset(f"{ROOT}:swarm:proof:masters-channel:read", "master@proof", 1)
    assert member.hset(f"{ROOT}:hive:{member_id}:readings", "worker", "kept") == 1


@pytest.mark.feature("hive-master-key-grants")
def test_worker_grant_is_the_default_acl_keys_call() -> None:
    assert auth._acl_keys("m1") == auth._acl_keys("m1", False)
    granted = auth._acl_keys("m1")
    assert not any(f"~{ROOT}:{key}" in granted for key in auth.MASTER_KEYS)


@pytest.mark.feature("hive-master-key-grants")
def test_a_master_capable_member_can_append_and_read_the_masters_channel(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    server, admin = clients
    minted = auth.mint(admin, "proof-master", "redis://example.test/0", master=True)
    member_id = minted["id"]
    SeatRegistry(admin).occupy("master@proof", "proof-master", 1)
    member = _login(server, member_id, urlsplit(minted["redis_url"]).password or "")
    channel = MastersChannel(member)

    assert member.acl_whoami() == f"hive-{member_id}"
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
    minted = auth.mint(admin, "candidate", "redis://example.test/0", master=True)
    member_id = minted["id"]
    member = _login(server, member_id, urlsplit(minted["redis_url"]).password or "")

    for suffix in MASTER_SUFFIXES:
        assert _writes(admin, member_id, suffix), suffix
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
def test_regrant_preserves_the_trusted_flag_without_widening_worker_members(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], capable: bool
) -> None:
    from redis.exceptions import NoPermissionError

    server, admin = clients
    candidate = auth.mint(admin, "candidate", "redis://example.test/0", master=capable)
    worker = auth.mint(admin, "worker", "redis://example.test/0")
    member_id = candidate["id"]
    before = admin.acl_getuser(f"hive-{member_id}")
    worker_before = admin.acl_getuser(f"hive-{worker['id']}")

    auth.regrant(admin)

    after = admin.acl_getuser(f"hive-{member_id}")
    assert isinstance(before, dict)
    assert isinstance(after, dict)
    for field in ("passwords", "flags", "channels", "categories"):
        assert after[field] == before[field], field
    assert admin.acl_getuser(f"hive-{worker['id']}") == worker_before
    member = _login(server, member_id, urlsplit(candidate["redis_url"]).password or "")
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


@pytest.mark.parametrize("capable", [False, True])
@pytest.mark.feature("hive-master-key-grants")
def test_refresh_preserves_the_members_trusted_flag(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], capable: bool
) -> None:
    from redis.exceptions import NoPermissionError

    server, admin = clients
    minted = auth.mint(admin, "candidate", "redis://example.test/0", master=capable)
    member_id = minted["id"]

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
    member = _login(server, member_id, urlsplit(minted["redis_url"]).password or "")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", member_id)
    registry.update(member, member_id, ["excluded="])

    if operation == "regrant":
        auth.regrant(admin)
    else:
        refreshed = auth.refresh(admin, minted["ledger_credential"], "redis://example.test/0")
        member = _login(server, member_id, urlsplit(refreshed["redis_url"]).password or "")

    for suffix in MASTER_SUFFIXES:
        assert not _writes(admin, member_id, suffix), suffix
    with pytest.raises(NoPermissionError):
        member.rpush(f"{ROOT}:swarm:proof:masters-channel", "worker post")
    with pytest.raises(NoPermissionError):
        member.hset(f"{ROOT}:swarm:proof:masters-channel:read", "master@proof", 1)
    assert member.hset(f"{ROOT}:hive:{member_id}:readings", "worker", "kept") == 1


@pytest.mark.parametrize("excluded", ["master", ""])
@pytest.mark.feature("hive-master-key-grants")
def test_first_startup_posts_with_no_regrant_through_the_join_path(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch, excluded: str
) -> None:
    server, admin = clients
    minted = auth.mint(admin, "new hive", "redis://example.test/0", master=True)
    member_id = minted["id"]
    refreshed = hive_server._grant("refresh", admin, minted["ledger_credential"], "redis://example.test/0", None)
    member = _login(server, member_id, urlsplit(refreshed["redis_url"]).password or "")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", member_id)
    registry.update(
        member,
        member_id,
        ["ui=no", "ephemeral=yes", "draining=no", f"excluded={excluded}", "master-swarms="],
        keep=True,
    )
    SeatRegistry(admin).occupy("master@proof", "proof-master", 1)

    posted = MastersChannel(member).post("proof", "proof-master", "master after first startup", 1)

    assert posted.number == 1
    assert admin.llen(f"{ROOT}:swarm:proof:masters-channel") == 1
    assert MastersChannel(member).unread("proof", "proof-master") == [posted]
    assert admin.hget(f"{ROOT}:swarm:proof:masters-channel:read", "master@proof") == "1"


@pytest.mark.feature("hive-master-key-grants")
def test_settle_master_grants_and_revokes_an_already_joined_member(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    from redis.exceptions import NoPermissionError

    server, admin = clients
    minted = auth.mint(admin, "worker", "redis://example.test/0")
    other = auth.mint(admin, "other", "redis://example.test/0")
    member_id = minted["id"]
    member = _login(server, member_id, urlsplit(minted["redis_url"]).password or "")
    before = admin.acl_getuser(f"hive-{member_id}")
    other_before = admin.acl_getuser(f"hive-{other['id']}")
    SeatRegistry(admin).occupy("master@proof", "proof-master", 1)

    message = auth.settle_master(admin, member_id, True)

    assert message
    after = admin.acl_getuser(f"hive-{member_id}")
    assert isinstance(before, dict)
    assert isinstance(after, dict)
    for field in ("passwords", "flags", "channels", "categories"):
        assert after[field] == before[field], field
    posted = MastersChannel(member).post("proof", "proof-master", "promoted without refresh", 1)
    assert posted.number == 1

    auth.settle_master(admin, member_id, False)

    with pytest.raises(NoPermissionError):
        member.rpush(f"{ROOT}:swarm:proof:masters-channel", "demoted")
    demoted = admin.acl_getuser(f"hive-{member_id}")
    assert isinstance(demoted, dict)
    for field in ("passwords", "flags", "channels", "categories"):
        assert demoted[field] == before[field], field
    assert admin.acl_getuser(f"hive-{other['id']}") == other_before

    with pytest.raises(auth.HiveError):
        auth.settle_master(admin, "unknown-member", True)


@pytest.mark.feature("hive-master-key-grants")
def test_member_cannot_change_its_own_capability(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    from redis.exceptions import NoPermissionError

    server, admin = clients
    minted = auth.mint(admin, "candidate", "redis://example.test/0")
    member_id = minted["id"]
    member = _login(server, member_id, urlsplit(minted["redis_url"]).password or "")
    [record_key] = [key for key in admin.keys("agentihooks-hive*") if key.endswith(":current")]

    with pytest.raises(NoPermissionError):
        member.hset(record_key, f"member.{member_id}", "{}")


@pytest.mark.feature("hive-master-key-grants")
def test_invite_master_flag_reaches_mint(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    from tests.hive.test_invite import LIKE, URL, Bao, _bao, _sample

    admin = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    fake = Bao({LIKE: _sample()})
    captured: dict[str, bool] = {}
    original_mint = auth.mint

    def spy(redis: object, name: str, redis_url: str, master: bool = False) -> dict:
        captured["master"] = master
        return original_mint(redis, name, redis_url, master=master)

    monkeypatch.setattr(auth, "mint", spy)

    invite.invite(admin, _bao(fake), invite.Request("lab", invite.default_path("lab"), like=LIKE, master=True), URL)

    assert captured["master"] is True

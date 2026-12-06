from __future__ import annotations

import argparse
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


def _grant(
    server: fakeredis.FakeServer, admin: fakeredis.FakeRedis, master: bool = False
) -> tuple[str, fakeredis.FakeRedis]:
    minted = auth.mint(admin, "member", PUBLIC, master)
    return minted["id"], _login(server, minted["id"], _password(minted))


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


def _serve(admin: fakeredis.FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    class Endpoint:
        server_address = ("127.0.0.1", 8770)

        def serve_forever(self) -> None:
            return None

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
    swarm_cli.cmd_set(RedisStore(member), argparse.Namespace(slug="proof", pairs=["effort-min=low", "effort-max=max"]))


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.feature("hive-master-key-grants")
def test_a_worker_only_member_keeps_master_keys_unwritable(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], registered: bool
) -> None:
    from redis.exceptions import NoPermissionError

    server_, admin = clients
    auth.mint(admin, "other", PUBLIC, True)
    m1, member = _grant(server_, admin)
    if registered:
        registry.update(admin, m1, ["excluded="])
        auth.regrant(admin)

    for suffix in MASTER_SUFFIXES:
        assert not _writes(admin, m1, suffix), suffix
        with pytest.raises(NoPermissionError):
            member.set(f"{ROOT}:{suffix}", "write")
    with pytest.raises(NoPermissionError):
        member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post")
    with pytest.raises(NoPermissionError):
        member.hset(f"{ROOT}:swarm:proof:masters-channel:read", "master@proof", 1)
    assert member.hset(f"{ROOT}:hive:{m1}:readings", "worker", "kept") == 1


@pytest.mark.feature("hive-master-key-grants")
def test_a_master_capable_member_can_append_and_read_the_masters_channel(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    server_, admin = clients
    SeatRegistry(admin).occupy("master@proof", "proof-master", 1)
    member_id, member = _grant(server_, admin, True)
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

    server_, admin = clients
    m1, member = _grant(server_, admin, True)

    for suffix in MASTER_SUFFIXES:
        assert _writes(admin, m1, suffix), suffix
        assert member.set(f"{ROOT}:{suffix}", "write")
    for suffix in (
        "hive:m2:inbox:item:private",
        "hive:members",
        "hives",
        "unrelated:private",
    ):
        assert not _writes(admin, m1, suffix), suffix
        with pytest.raises(NoPermissionError):
            member.set(f"{ROOT}:{suffix}", "write")
    with pytest.raises(NoPermissionError):
        member.set("outside:private", "write")
    with pytest.raises(NoPermissionError):
        member.set(f"{auth.PREFIX}:state:credentials:current", "[]")


@pytest.mark.feature("hive-master-key-grants")
def test_flagging_an_existing_member_grants_it_master_keys_without_widening_other_members(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    from redis.exceptions import NoPermissionError

    server_, admin = clients
    master = auth.mint(admin, "candidate", PUBLIC)
    worker = auth.mint(admin, "worker", PUBLIC)
    member_id = master["id"]
    before = admin.acl_getuser(f"hive-{member_id}")
    worker_before = admin.acl_getuser(f"hive-{worker['id']}")
    member = _login(server_, member_id, _password(master))
    with pytest.raises(NoPermissionError):
        member.rpush(f"{ROOT}:swarm:proof:masters-channel", "refused")

    auth.flag_masters(admin, [member_id])

    after = admin.acl_getuser(f"hive-{member_id}")
    assert isinstance(before, dict)
    assert isinstance(after, dict)
    for field in ("passwords", "flags", "channels", "categories"):
        assert after[field] == before[field], field
    assert admin.acl_getuser(f"hive-{worker['id']}") == worker_before
    for suffix in MASTER_SUFFIXES:
        assert _writes(admin, member_id, suffix), suffix
    assert member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post") == 1
    worker_member = _login(server_, worker["id"], _password(worker))
    with pytest.raises(NoPermissionError):
        worker_member.rpush(f"{ROOT}:swarm:proof:masters-channel", "post")


@pytest.mark.feature("hive-master-key-grants")
def test_flagging_a_member_that_does_not_exist_is_refused_before_any_write(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    _, admin = clients
    minted = auth.mint(admin, "candidate", PUBLIC)

    with pytest.raises(auth.HiveError, match="no hive member nobody"):
        auth.flag_masters(admin, [minted["id"], "nobody"])

    assert not auth.is_master(admin, minted["id"])


@pytest.mark.feature("hive-master-key-grants")
def test_a_regrant_keeps_each_members_mint_flag(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis],
) -> None:
    _, admin = clients
    master = auth.mint(admin, "master", PUBLIC, True)
    worker = auth.mint(admin, "worker", PUBLIC)

    auth.regrant(admin)

    assert _writes(admin, master["id"], "swarm:proof:masters-channel")
    assert not _writes(admin, worker["id"], "swarm:proof:masters-channel")


@pytest.mark.parametrize("capable", [False, True])
@pytest.mark.feature("hive-master-key-grants")
def test_refresh_preserves_the_members_role_grants(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], capable: bool
) -> None:
    from redis.exceptions import NoPermissionError

    server_, admin = clients
    minted = auth.mint(admin, "candidate", PUBLIC, capable)
    member_id = minted["id"]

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
        hive_state.amend(
            hive_state.credentials(member, auth.PREFIX),
            f"member.{member_id}",
            lambda found: {**found, auth.MASTER: True},
        )

    if operation == "regrant":
        auth.regrant(admin)
    else:
        refreshed = auth.refresh(admin, minted["ledger_credential"], PUBLIC)
        member = _login(server_, member_id, _password(refreshed))

    assert not auth.is_master(admin, member_id)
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
    minted = auth.mint(admin, "new hive", PUBLIC, capable)
    member_id = minted["id"]
    _serve(admin, monkeypatch)

    member = _start_pod(server_, admin, monkeypatch, minted["ledger_credential"])

    assert member.acl_whoami() == f"hive-{member_id}"
    with pytest.raises(NoPermissionError):
        member.set(f"{auth.PREFIX}:state:credentials:current", "[]")
    shown = registry.show(admin, member_id)
    assert shown is not None
    assert shown["excluded"] == []
    return member


@pytest.mark.feature("hive-master-grant-startup")
def test_first_startup_as_the_member_login_lets_a_flagged_master_post_and_set_the_effort_range(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, admin = clients
    member = _first_start(clients, monkeypatch, True)

    posted = MastersChannel(member).post("proof", "proof-master", "master after first startup", 1)
    _set_effort(member)

    assert posted.number == 1
    assert admin.llen(f"{ROOT}:swarm:proof:masters-channel") == 1
    config = RedisStore(admin).config("proof")
    assert (config.effort_min, config.effort_max) == ("low", "max")


@pytest.mark.feature("hive-master-grant-startup")
def test_first_startup_as_the_member_login_keeps_an_unflagged_member_off_master_keys(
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
    assert (config.effort_min, config.effort_max) == ("medium", "xhigh")


@pytest.mark.feature("hive-master-key-grants")
def test_the_masters_command_flags_the_named_members_and_regrants(
    clients: tuple[fakeredis.FakeServer, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, admin = clients
    minted = auth.mint(admin, "candidate", PUBLIC)
    monkeypatch.setattr(cli, "redis_client", lambda: admin)

    assert cli.main(["masters", minted["id"]]) == 0

    assert auth.is_master(admin, minted["id"])
    assert _writes(admin, minted["id"], "swarm:proof:masters-channel")


@pytest.mark.parametrize("command", [["add", "ssh://w@h", "--url", "https://hive"], ["invite", "label"]])
@pytest.mark.feature("hive-master-key-grants")
def test_add_and_invite_take_the_master_flag(command: list[str]) -> None:
    assert cli._parser().parse_args([*command, "--master"]).master is True
    assert cli._parser().parse_args(command).master is False

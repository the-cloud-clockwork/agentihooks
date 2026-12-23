"""Who may write the swarm's keys on a real Redis before, during and after a move to NATS and back."""

import hashlib
import secrets
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import redis as redis_py
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import NoPermissionError

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.hive import auth, cli, hive_state, redis_acl, write_stop
from scripts.inbox import records_move
from scripts.inbox.record_client import GATE, ON_RECORDS, ON_REDIS, StoreClient
from scripts.inbox.record_store import Answering
from scripts.swarm import store
from scripts.swarm.keyspace import ROOT
from tests.events.nats_server import free_port, running

pytestmark = pytest.mark.xdist_group("nats-inbox")
PW = secrets.token_urlsafe()
Command = Callable[..., int]
DIGEST = hashlib.sha256(PW.encode()).hexdigest()
HIVE = f"{ROOT}-hive"
MEMBER = "hive-m1"
EVERYONE = [MEMBER, "swarm", "swarm-controller", "swarm-nats-trust"]
TEMPLATE = f"""\
user default off ~* &* +@all
user swarm on #{DIGEST} ~* &* +@all
user swarm-controller on #{DIGEST} ~{ROOT}:* &* -@all +ping +get +set (~{HIVE}:controller ~{HIVE}:controller:* +get +set)
user swarm-nats-trust on #{DIGEST} ~{HIVE}:nats-revoked -@all +ping +hgetall +hsetnx
user swarm-exporter on #{DIGEST} resetchannels -@all +ping +info
user ci-lab on #{DIGEST} ~agentihooks-ci:* resetchannels -@all +ping +get +set
"""


class RealRedis:
    """A server that rebuilds its users from a template on every start and keeps only the hive members it had."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.port = folder, free_port()
        self.users = folder / "users.acl"
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        members = [line for line in self.users.read_text().splitlines() if line.startswith("user hive-")]
        self.users.write_text(TEMPLATE + "".join(f"{line}\n" for line in members))
        self.process = subprocess.Popen(
            ["redis-server", "--port", str(self.port), "--bind", "127.0.0.1", "--dir", str(self.folder)]
            + ["--appendonly", "yes", "--save", "", "--aclfile", str(self.users)],
            stdout=subprocess.DEVNULL,
        )
        stop = time.monotonic() + 20
        while True:
            try:
                self.user("swarm").ping()
                return
            except RedisConnectionError:
                if time.monotonic() > stop:
                    raise
                time.sleep(0.05)

    def stop(self) -> None:
        if self.process is not None:
            self.process.terminate()
            self.process.wait(20)

    def user(self, name: str) -> Any:
        return redis_py.Redis(port=self.port, username=name, password=PW, decode_responses=True)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[RealRedis]:
    assert shutil.which("redis-server"), "redis-server is required on PATH"
    found = RealRedis(tmp_path)
    found.users.touch()
    try:
        found.start()
        admin = found.user("swarm")
        hive_state.indexed(admin, "m1", True)
        auth._set_user(admin, "m1", PW)
        redis_acl.save(admin)
        admin.set(f"{ROOT}:text", "kept")
        admin.set(f"{HIVE}:controller", "kept")
        admin.hset(f"{HIVE}:nats-revoked", "U1", 1)
        admin.set("agentihooks-ci:queue", "kept")
        yield found
    finally:
        found.stop()


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("stop") / "nats") as found:
        yield found


@pytest.fixture
def records(url: str, tmp_path: Path) -> Iterator[Answering]:
    bus = open_bus(BusConfig(backend="nats", url=url))
    found = Answering(bus, f"swarm-{tmp_path.name}", f"logins-{tmp_path.name}")
    found.provision()
    yield found
    bus.close()


@pytest.fixture
def command(server: RealRedis, records: Answering, monkeypatch: pytest.MonkeyPatch) -> Iterator[Command]:
    """Runs a step of the module as the command line does."""
    monkeypatch.setattr(store, "redis_client", lambda: server.user("swarm"))
    monkeypatch.setattr(records_move, "open_records", lambda: records)
    before = signal.getsignal(signal.SIGTERM)
    yield lambda *args: records_move.main([*args])
    signal.signal(signal.SIGTERM, before)


def writes(server: RealRedis) -> dict[str, Callable[[], Any]]:
    """One write to a swarm's key by each user who has the right, the controller's through its selector as well."""
    swarm, controller = server.user("swarm"), server.user("swarm-controller")
    return {
        "swarm": lambda: swarm.set(f"{ROOT}:new", "x"),
        "swarm on a login": lambda: swarm.set(f"{HIVE}:controller", "x"),
        "swarm-controller": lambda: controller.set(f"{ROOT}:new", "x"),
        "swarm-controller on its login": lambda: controller.set(f"{HIVE}:controller", "x"),
        "swarm-nats-trust": lambda: server.user("swarm-nats-trust").hsetnx(f"{HIVE}:nats-revoked", "U2", 1),
        MEMBER: lambda: server.user(MEMBER).set(f"{ROOT}:hive:m1:new", "x"),
    }


def allowed(server: RealRedis) -> list[str]:
    found: list[str] = []
    for name, write in writes(server).items():
        try:
            write()
        except NoPermissionError:
            continue
        found.append(name)
    return found


def held(server: RealRedis) -> dict[str, Any]:
    """What every user has. Redis may name a user's commands in another order after each start."""
    admin = server.user("swarm")
    found = {user: admin.acl_getuser(user) for user in admin.acl_users()}
    for rights in found.values():
        rights["commands"].sort()
        for selector in rights["selectors"]:
            selector[1] = sorted(selector[1].split())
    return found


def may_write(server: RealRedis, records: Answering) -> Any:
    return records_move.counts(server.user("swarm"), records)["may write the swarm's keys on Redis"]


@pytest.mark.feature("swarm-record-store")
def test_nobody_writes_the_swarms_keys_on_redis_while_they_are_in_nats(
    server: RealRedis, records: Answering, command: Command
) -> None:
    admin, opened_before = server.user("swarm"), server.user("swarm-controller")
    assert opened_before.get(f"{ROOT}:text") == "kept"
    before = held(server)
    assert allowed(server) == list(writes(server)) and may_write(server, records) == EVERYONE

    records_move.move(admin, records, ON_RECORDS, settle_s=0)
    assert allowed(server) == [] and may_write(server, records) == []
    with pytest.raises(NoPermissionError):
        opened_before.set(f"{ROOT}:text", "x")
    assert [server.user(name).get(f"{ROOT}:text") for name in ("swarm", "swarm-controller", MEMBER)] == ["kept"] * 3
    assert server.user("swarm-nats-trust").hgetall(f"{HIVE}:nats-revoked") == {"U1": "1", "U2": "1"}
    assert server.user("ci-lab").set("agentihooks-ci:queue", "x") and admin.set("agentihooks-ci:queue", "y")
    saved = records.get(records_move.RIGHTS).value
    assert saved is not None and DIGEST.encode() not in saved and PW.encode() not in saved
    auth.regrant(admin)
    assert allowed(server) == []

    server.stop()
    server.start()
    assert may_write(server, records) == ["swarm", "swarm-controller", "swarm-nats-trust"]
    assert MEMBER not in allowed(server) and "swarm-controller on its login" in allowed(server)
    command("stop-writes", "--apply")
    assert allowed(server) == [] and may_write(server, records) == []

    records_move.move(server.user("swarm"), records, ON_REDIS, settle_s=0)
    assert held(server) == before and may_write(server, records) == EVERYONE
    assert allowed(server) == list(writes(server)) and records.get(records_move.RIGHTS).value is None
    with pytest.raises(records_move.MoveError, match="Redis has to take writes"):
        records_move.stop_again(server.user("swarm"), records)


@pytest.mark.feature("swarm-record-store")
def test_a_hive_that_joined_or_became_a_master_during_the_stop_writes_after_the_move_back(
    server: RealRedis, records: Answering
) -> None:
    admin = server.user("swarm")
    client = StoreClient(admin, lambda: records)
    records_move.move(admin, records, ON_RECORDS, settle_s=0)
    auth.settle_masters(client, {auth.MASTERS_ENV: "m1"})
    hive_state.indexed(client, "m2", True)
    auth._set_user(client, "m2", PW)
    joined, master = server.user("hive-m2"), server.user(MEMBER)
    new = f"{ROOT}:{auth.MASTER_FAMILIES[0]}:new"
    assert joined.get(f"{ROOT}:text") == "kept"
    for user, key in ((joined, f"{ROOT}:hive:m2:new"), (master, new)):
        with pytest.raises(NoPermissionError):
            user.set(key, "x")

    records_move.move(admin, records, ON_REDIS, settle_s=0)
    assert joined.set(f"{ROOT}:hive:m2:new", "x") and master.set(new, "x")


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("refusal", ["a wrong login", "too many connections"])
def test_a_redis_that_refuses_the_caller_is_not_taken_for_one_that_is_gone(
    server: RealRedis, records: Answering, refusal: str
) -> None:
    admin = server.user("swarm")
    client = StoreClient(admin, lambda: records)
    records_move.move(admin, records, ON_RECORDS, settle_s=0)
    hive = auth.mint(client, "laptop", store.DEFAULT_URL)["id"]
    if refusal == "too many connections":
        admin.config_set("maxclients", 1)
    refused = redis_py.Redis(port=server.port, username="swarm", password=PW if "many" in refusal else "wrong")
    with pytest.raises(auth.HiveError, match="incomplete"):
        auth.revoke(StoreClient(refused, lambda: records), hive)
    assert f"hive-{hive}" in admin.acl_users() and not redis_acl.left(client, f"hive-{hive}")

    auth.revoke(client, hive)
    assert f"hive-{hive}" not in admin.acl_users() and auth.user_left(client, hive) == ""


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("later", ["the hive endpoint", "a second revoke"])
def test_a_hive_revoked_while_redis_is_down_is_named_and_loses_its_user_once_redis_answers(
    server: RealRedis,
    records: Answering,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    later: str,
) -> None:
    client = StoreClient(server.user("swarm"), lambda: records)
    records_move.move(server.user("swarm"), records, ON_RECORDS, settle_s=0)
    hive = auth.mint(client, "laptop", store.DEFAULT_URL)["id"]
    client.delete(f"{HIVE}:nats-revoked")
    monkeypatch.setattr(cli, "redis_client", lambda: client)
    server.stop()
    assert cli.main(["revoke", hive]) == 0
    assert f"revoked {hive} except its Redis user hive-{hive}" in capsys.readouterr().out
    assert auth.member(client, hive) is None

    server.start()
    assert f"hive-{hive}" in server.user("swarm").acl_users()
    client = StoreClient(server.user("swarm"), lambda: records)
    if later == "a second revoke":
        assert cli.main(["revoke", hive]) == 0
        assert f"revoked {hive}\n" in capsys.readouterr().out
    else:
        auth.end_left(client)
    assert not redis_acl.left(client, f"hive-{hive}")
    server.stop()
    server.start()
    users = server.user("swarm").acl_users()
    assert f"hive-{hive}" not in users and MEMBER in users


@pytest.mark.feature("swarm-record-store")
def test_a_move_back_drops_the_user_of_a_hive_that_is_not_in_the_index(server: RealRedis, records: Answering) -> None:
    admin = server.user("swarm")
    hive = auth.mint(admin, "laptop", store.DEFAULT_URL)["id"]
    records_move.move(admin, records, ON_RECORDS, settle_s=0)
    client = StoreClient(admin, lambda: records)
    server.stop()
    auth.revoke(client, hive)
    client.delete(redis_acl.LEFT)
    server.start()
    admin = server.user("swarm")
    named = "hive users on Redis whose hive is not in the index"
    assert records_move.counts(admin, records)[named] == [f"hive-{hive}"]

    records_move.move(admin, records, ON_REDIS, settle_s=0)
    assert f"hive-{hive}" not in admin.acl_users() and records_move.counts(admin, records)[named] == []
    assert MEMBER in allowed(server)


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("killed", [False, True])
def test_a_move_that_fails_or_is_released_gives_the_rights_back(
    server: RealRedis, records: Answering, monkeypatch: pytest.MonkeyPatch, command: Command, killed: bool
) -> None:
    before = held(server)
    copy: Callable[..., Any] = records_move.copy
    follow: Callable[..., None] = records_move._follow
    stopped: list[list[str]] = []

    def cut_off(*args: Any) -> Any:
        if records.get(records_move.RIGHTS).value is None:
            return copy(*args)
        stopped.append(allowed(server))
        raise RedisConnectionError("cut off")

    def dead(*_: Any) -> None:
        raise RedisConnectionError("killed")

    with monkeypatch.context() as patch:
        patch.setattr(records_move, "copy", cut_off)
        patch.setattr(records_move, "_follow", dead if killed else follow)
        with pytest.raises(RedisConnectionError):
            records_move.move(server.user("swarm"), records, ON_RECORDS, settle_s=0)
    assert stopped == [[]]
    if killed:
        assert allowed(server) == []
        gate = records.get(GATE).value
        assert gate is not None
        command("release", "--owner", gate.decode().split()[2], "--apply")
    assert records.get(GATE).value == ON_REDIS.encode()
    assert held(server) == before and allowed(server) == list(writes(server))


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("stranger", ["a user", "a key"])
def test_a_move_refuses_to_start_on_a_user_or_a_key_it_does_not_know(
    server: RealRedis, records: Answering, stranger: str
) -> None:
    admin = server.user("swarm")
    if stranger == "a user":
        admin.acl_setuser("somebody", enabled=True, nopass=True, keys=["~*"], categories=["+@all"])
    else:
        admin.set("something:else", "x")
    with pytest.raises(
        records_move.MoveError, match="user somebody" if stranger == "a user" else "1 keys of something"
    ):
        records_move.move(admin, records, ON_RECORDS, settle_s=0)
    found = records_move.counts(admin, records)
    assert (found["the keys are in"], found["keys in NATS"]) == (ON_REDIS, 0)
    assert allowed(server) == list(writes(server))


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize(
    ("given", "left"),
    [
        (["~*"], ["%R~*", "~agentihooks-ci:*"]),
        ([f"~{ROOT}:*", f"%RW~{HIVE}:a", f"%W~{ROOT}:b"], [f"%R~{ROOT}:*", f"%R~{HIVE}:a"]),
        ([f"~{ROOT[:5]}*", f"~{HIVE}:?", "~else:*"], [f"%R~{ROOT[:5]}*", f"%R~{HIVE}:?", "~else:*"]),
        ([f"%R~{ROOT}:*", "%R~*", "~agentihooks-ci:*"], [f"%R~{ROOT}:*", "%R~*", "~agentihooks-ci:*"]),
    ],
)
def test_only_the_right_to_write_the_swarms_keys_is_taken(given: list[str], left: list[str]) -> None:
    assert write_stop.reading(given) == left == write_stop.reading(left)

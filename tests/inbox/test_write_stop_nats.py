"""Who may write the swarm's keys on a real Redis before, during and after a move to NATS and back."""

import hashlib
import os
import secrets
import shutil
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
from scripts.hive import auth, hive_state, redis_acl, write_stop
from scripts.inbox import records_move
from scripts.inbox.record_client import GATE, ON_RECORDS, ON_REDIS
from scripts.inbox.record_store import Answering
from scripts.swarm.keyspace import ROOT
from tests.events.nats_server import free_port, running

pytestmark = pytest.mark.xdist_group("nats-inbox")
REQUIRED_ENV = "REDIS_SERVER_REQUIRED"
PW = secrets.token_urlsafe()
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
    if shutil.which("redis-server") is None:
        if os.environ.get(REQUIRED_ENV) == "1":
            pytest.fail("redis-server is required on PATH")
        pytest.skip("redis-server is not on PATH")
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
    found = Answering(bus, f"swarm-{tmp_path.name}")
    found.provision()
    yield found
    bus.close()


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
    admin = server.user("swarm")
    return {
        user: {name: sorted(map(str, value)) for name, value in admin.acl_getuser(user).items()}
        for user in admin.acl_users()
    }


def may_write(server: RealRedis, records: Answering) -> Any:
    return records_move.counts(server.user("swarm"), records)["may write the swarm's keys on Redis"]


def test_nobody_writes_the_swarms_keys_on_redis_while_they_are_in_nats(server: RealRedis, records: Answering) -> None:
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
    records_move.stop_again(server.user("swarm"), records)
    assert allowed(server) == [] and may_write(server, records) == []

    records_move.move(server.user("swarm"), records, ON_REDIS, settle_s=0)
    assert held(server) == before and may_write(server, records) == EVERYONE
    assert allowed(server) == list(writes(server)) and records.get(records_move.RIGHTS).value is None
    with pytest.raises(records_move.MoveError, match="Redis has to take writes"):
        records_move.stop_again(server.user("swarm"), records)


@pytest.mark.parametrize("killed", [False, True])
def test_a_move_that_fails_or_is_released_gives_the_rights_back(
    server: RealRedis, records: Answering, monkeypatch: pytest.MonkeyPatch, killed: bool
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
        records_move.release(server.user("swarm"), records, gate.decode().split()[2])
    assert records.get(GATE).value == ON_REDIS.encode()
    assert held(server) == before and allowed(server) == list(writes(server))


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
        ([f"%R~{ROOT}:*", "%R~*", "~agentihooks-ci:*"], [f"%R~{ROOT}:*", "%R~*", "~agentihooks-ci:*"]),
    ],
)
def test_only_the_right_to_write_the_swarms_keys_is_taken(given: list[str], left: list[str]) -> None:
    assert write_stop.reading(given) == left == write_stop.reading(left)

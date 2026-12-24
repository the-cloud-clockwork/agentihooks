"""An account update waits for every server, and a member's earlier bus logins end without retiring it."""

import asyncio
import json
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from scripts.events import nkey
from scripts.hive import account_push, auth, cli, nats_grant
from scripts.swarm.probe import ROOT as ROOT_HIVE
from tests.events import nats_server
from tests.hive.nats_answers import Answers, Told
from tests.hive.test_nats_grant import PUBLIC, SYSTEM_LIMITS, _opens, _user_creds

NAMES = ("one", "two", "three")


def ping(name: str, **stats: Any) -> dict[str, Any]:
    return {"name": name, "statsz": stats}


def cluster_of(size: int, leader: str = "", replicas: tuple[str, ...] = ()) -> dict[str, Any]:
    listed = {"replicas": [{"name": name} for name in replicas]} if leader else {}
    return {"jetstream": {"meta": {"cluster_size": size, **listed}}}


def confirm(client: Any, monkeypatch: pytest.MonkeyPatch, timeout_s: float = 0.2) -> None:
    monkeypatch.setattr(account_push, "ROUND_S", 0.02)
    asyncio.run(account_push._confirmed_by_all(client, "a.b.c", timeout_s))


THREE: list[Told] = [ping("one", active_servers=3), ping("two", active_servers=3), ping("three", active_servers=3)]
LED: list[Told] = [ping("one", **cluster_of(3, "one", ("two", "three"))), ping("two", **cluster_of(3))]


@pytest.mark.feature("account-update-waits-for-every-server")
@pytest.mark.parametrize(
    ("pings", "updates", "sent"),
    [
        ([["one"]], [["one"]], 1),
        ([[None, ping("one", active_servers=1)]], [[None, "one"]], 1),
        ([THREE], [["two", "three", "one"]], 1),
        ([THREE], [["one", "two"], ["three"]], 2),
        ([THREE[:1], THREE], [["one"], ["one", "two", "three"]], 2),
        ([THREE[:2], THREE[:2]], [["one", "two", "three"]], 1),
        ([LED, LED], [["one", "two"], ["one", "two", "three"]], 2),
        ([[], ["one"]], [["one"], ["one"]], 2),
    ],
    ids=["single", "empty message", "all", "sent again", "found later", "answers no ping", "down for a while", "late"],
)
def test_a_push_ends_once_every_server_confirmed(
    monkeypatch: pytest.MonkeyPatch, pings: list[list[Told]], updates: list[list[Told]], sent: int
) -> None:
    client = Answers([*pings], [*updates])
    confirm(client, monkeypatch, timeout_s=5)
    assert client.updates == [b"a.b.c"] * sent
    assert client.open == 0


@pytest.mark.feature("account-update-waits-for-every-server")
@pytest.mark.parametrize(
    ("pings", "updates", "missing"),
    [
        (THREE, ["one"], "three, two"),
        (LED, ["one", "two"], "three"),
        (THREE[:2], ["one", "two"], "1 without a name"),
        ([ping("one", **cluster_of(3))], ["one"], "2 without a name"),
        ([], [], "all, no server said who it is"),
    ],
    ids=["silent", "down and listed", "down and only counted", "alone", "nobody answers"],
)
def test_a_push_names_the_servers_that_did_not_confirm(
    monkeypatch: pytest.MonkeyPatch, pings: list[Told], updates: list[Told], missing: str
) -> None:
    with pytest.raises(auth.HiveError) as refused:
        confirm(Answers([pings], [updates]), monkeypatch)
    assert str(refused.value) == (
        f"the account update is not confirmed by every NATS server within 0.2 s; missing: {missing}"
    )


@pytest.mark.feature("account-update-waits-for-every-server")
def test_a_push_ends_at_the_first_server_that_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Answers([THREE], [["one", {"name": "two", "error": {"description": "no such operator"}}, "three"]])
    with pytest.raises(auth.HiveError, match=r"^NATS refused the account update \(no such operator\)$"):
        confirm(client, monkeypatch)
    assert client.open == 0


@pytest.mark.feature("account-update-waits-for-every-server")
def test_several_accounts_go_in_order_and_stop_at_the_first_that_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    pushed: list[str] = []

    def push(signer: Any, jwt: str) -> None:
        pushed.append(jwt)
        if jwt == "bad":
            raise auth.HiveError("missing: two")

    monkeypatch.setattr(nats_grant, "push", push)
    signer: Any = None
    nats_grant.push_all(signer, ["first", "second"])
    with pytest.raises(auth.HiveError, match="missing: two"):
        nats_grant.push_all(signer, ["third", "bad", "never"])
    assert pushed == ["first", "second", "third", "bad"]


@pytest.fixture
def admin() -> Any:
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> tuple[nats_grant.Signer, list[dict[str, int]]]:
    """A signer whose pushes are kept instead of sent: the revocations of each."""
    operator = nkey.create(nkey.OPERATOR)
    pushed: list[dict[str, int]] = []
    monkeypatch.setattr(
        nats_grant, "push", lambda signer, jwt: pushed.append(nkey.claims(jwt)["nats"].get("revocations", {}))
    )
    return nats_grant.Signer(operator, nkey.create(nkey.ACCOUNT), "", "nats://x", operator.public), pushed


@pytest.mark.feature("end-earlier-bus-logins")
def test_earlier_logins_end_up_to_a_time_and_a_retirement_still_ends_all(admin: Any, offline: Any) -> None:
    signer, pushed = offline
    member = auth.mint(admin, "h1", PUBLIC)["id"]
    key = nats_grant.member_user(signer, member).public
    now = int(time.time())
    for until in (now - 100, now - 50, now - 50):
        done = nats_grant.end_logins(admin, signer, member, until)
        assert done == f"ended the NATS logins of {member} signed up to {until}"
        assert pushed[-1] == {key: until}
    with pytest.raises(auth.HiveError, match=f"signed up to {now - 50} are ended already, later than {now - 51}$"):
        nats_grant.end_logins(admin, signer, member, now - 51)
    assert len(pushed) == 3
    assert auth.recorded_name(admin, member) == "h1"
    nats_grant.revoke(admin, signer, member)
    assert pushed[-1] == {key: nats_grant.FOR_GOOD}
    with pytest.raises(auth.HiveError, match="are ended already"):
        nats_grant.end_logins(admin, signer, member, now)


@pytest.mark.feature("end-earlier-bus-logins")
def test_earlier_logins_need_a_past_time_a_member_and_a_signer(admin: Any, offline: Any) -> None:
    signer, pushed = offline
    member = auth.mint(admin, "h1", PUBLIC)["id"]
    now = int(time.time())
    with pytest.raises(auth.HiveError, match="is in the future"):
        nats_grant.end_logins(admin, signer, member, now + 60)
    with pytest.raises(auth.NoMember, match="no hive member nobody"):
        nats_grant.end_logins(admin, signer, "nobody", now)
    with pytest.raises(auth.HiveError, match="names no signer here"):
        nats_grant.end_logins(admin, None, member, now)
    assert not pushed
    assert not admin.exists(nats_grant.REVOKED)
    nats_grant.end_logins(admin, signer, ROOT_HIVE, now)
    assert pushed == [{nats_grant.member_user(signer, ROOT_HIVE).public: now}]


@pytest.mark.feature("end-earlier-bus-logins")
def test_the_command_takes_a_name_and_requires_the_time(
    admin: Any, offline: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signer, pushed = offline
    member = auth.mint(admin, "h1", PUBLIC)["id"]
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(nats_grant, "from_environ", lambda environ: signer)
    now = int(time.time())
    assert cli.main(["end-logins", "h1", "--until", str(now)]) == 0
    assert capsys.readouterr().out == f"ended the NATS logins of {member} signed up to {now}\n"
    assert cli.main(["end-logins", "h1", "--until", str(now - 9)]) == 1
    assert "hive end-logins refused: the logins of" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["end-logins", "h1"])
    assert "--until" in capsys.readouterr().err
    assert len(pushed) == 1


@dataclass
class Cluster:
    """Three servers that take signed accounts, each with a folder of its own for them."""

    signer: nats_grant.Signer
    folder: Path
    processes: dict[str, subprocess.Popen[bytes]]
    urls: dict[str, str]

    def start(self, name: str) -> None:
        executable, config = nats_server.binary(), self.folder / f"{name}.conf"
        with (self.folder / f"{name}.log").open("ab") as log:
            process = subprocess.Popen([executable, "-c", str(config)], stdout=log, stderr=log)
        self.processes[name] = process
        ports = self.folder / f"{Path(executable).name}_{process.pid}.ports"
        self.urls[name] = nats_server._wait_url(ports, process)

    def stop(self, name: str) -> None:
        self.processes[name].terminate()
        self.processes[name].wait(10)

    def opens(self, credentials: str) -> dict[str, bool]:
        """On which servers a login works."""
        return {name: _opens(replace(self.signer, url=self.urls[name]), credentials) for name in NAMES}

    def pinged(self) -> dict[str, dict[str, Any]]:
        """What each server says of itself."""
        library: Any = import_module("nats")
        login: Any = import_module("scripts.events.nats").auth_options(self.signer.system_credentials)
        found: dict[str, dict[str, Any]] = {}

        def hear(answer: dict[str, Any]) -> bool:
            found[answer["server"]["name"]] = answer["statsz"]
            return len(found) == 3

        async def ask() -> None:
            client: Any = await library.connect(self.signer.url, **login)
            try:
                await account_push._ask(client, account_push.PING, b"", hear, time.monotonic() + 1)
            finally:
                await client.close()

        asyncio.run(ask())
        return found

    def leader(self) -> str:
        """The leader all three servers name, once it lists both others, so a push can miss one that stops."""
        until = time.monotonic() + 15
        metas: dict[str, dict[str, Any]] = {}
        while time.monotonic() < until:
            metas = {name: stats.get("jetstream", {}).get("meta", {}) for name, stats in self.pinged().items()}
            leaders = {meta.get("leader") for meta in metas.values()}
            if len(metas) == 3 and len(leaders) == 1 and (leader := leaders.pop()):
                replicas: list[dict[str, Any]] = metas[leader].get("replicas") or []
                if {replica["name"] for replica in replicas} == {*NAMES} - {leader}:
                    return leader
            time.sleep(0.1)
        raise AssertionError(f"the servers agreed on no leader that lists both others: {metas}")


@pytest.fixture
def three(memory_path: Path) -> Iterator[Cluster]:
    operator, system, account = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT), nkey.create(nkey.ACCOUNT)
    trusted = nkey.encode_jwt(
        operator, operator.public, "op", {"type": "operator", "version": 2, "system_account": system.public}
    )
    limits = {"type": "account", "version": 2, "limits": SYSTEM_LIMITS}
    accounts = {
        system.public: nkey.encode_jwt(operator, system.public, "SYS", limits),
        account.public: nats_grant.account_jwt(operator, account, {}),
    }
    holds = [nats_server._held_port() for _ in NAMES]
    listens = [f"127.0.0.1:{hold.getsockname()[1]}" for hold in holds]
    for name, listen in zip(NAMES, listens):
        config = {
            "server_name": name,
            "listen": "127.0.0.1:-1",
            "max_control_line": 65536,
            "ports_file_dir": str(memory_path),
            "jetstream": {"store_dir": str(memory_path / f"{name}-js"), "max_file_store": nats_server.STORE_LIMIT},
            "cluster": {"name": "signed", "listen": listen, "routes": [f"nats://{each}" for each in listens]},
            "operator": trusted,
            "system_account": system.public,
            "resolver": {"type": "full", "dir": str(memory_path / f"{name}-jwt")},
            "resolver_preload": accounts,
        }
        (memory_path / f"{name}.conf").write_text(json.dumps(config))
    signer = nats_grant.Signer(operator, account, _user_creds(system, "sys"), "", operator.public)
    cluster = Cluster(signer, memory_path, {}, {})
    try:
        for name in NAMES:
            cluster.start(name)
        cluster.signer = replace(signer, url=cluster.urls["one"])
        yield cluster
    finally:
        for hold in holds:
            hold.close()
        for name in cluster.processes:
            cluster.stop(name)


@pytest.mark.feature("account-update-waits-for-every-server")
def test_the_leader_counts_only_once_it_lists_both_others(offline: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def told(*replicas: str) -> dict[str, dict[str, Any]]:
        listed = {"leader": "one", "replicas": [{"name": name} for name in replicas]}
        return {name: {"jetstream": {"meta": listed if name == "one" else {"leader": "one"}}} for name in NAMES}

    rounds = iter([told(), told("two"), told("two", "three")])
    monkeypatch.setattr(Cluster, "pinged", lambda cluster: next(rounds))
    assert Cluster(offline[0], Path(), {}, {}).leader() == "one"
    assert next(rounds, None) is None


def login(cluster: Cluster, admin: Any) -> tuple[str, str]:
    """A member and its bus login, signed in a second that is over now."""
    member = auth.mint(admin, "h1", PUBLIC)["id"]
    cluster.signer = replace(cluster.signer, member_swarms={member: ("rig",)})
    signed = nats_grant.mint(cluster.signer, member)
    time.sleep(1.01 - time.time() % 1)
    return member, signed


@pytest.mark.feature("end-earlier-bus-logins")
def test_an_earlier_login_ends_on_three_servers_and_a_later_one_works(three: Cluster, admin: Any) -> None:
    nats_grant.push(three.signer, nats_grant.account_jwt(three.signer.operator, three.signer.account, {}))
    three.leader()
    member, earlier = login(three, admin)
    assert three.opens(earlier) == dict.fromkeys(NAMES, True)
    nats_grant.end_logins(admin, three.signer, member, int(time.time()) - 1)
    later = nats_grant.mint(three.signer, member)
    assert three.opens(earlier) == dict.fromkeys(NAMES, False)
    assert three.opens(later) == dict.fromkeys(NAMES, True)


@pytest.mark.feature("account-update-waits-for-every-server")
def test_a_push_names_a_server_that_is_down_and_a_repeat_reaches_it(
    three: Cluster, admin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    member, earlier = login(three, admin)
    leader = three.leader()
    down = next(name for name in NAMES if name not in (leader, "one"))
    three.stop(down)
    monkeypatch.setattr(nats_grant, "PUSH_TIMEOUT_S", 3)
    until = int(time.time()) - 1
    with pytest.raises(auth.HiveError, match=f"within 3 s; missing: {down}$"):
        nats_grant.end_logins(admin, three.signer, member, until)
    three.start(down)
    monkeypatch.setattr(nats_grant, "PUSH_TIMEOUT_S", 10)
    nats_grant.end_logins(admin, three.signer, member, until)
    assert three.opens(earlier) == dict.fromkeys(NAMES, False)

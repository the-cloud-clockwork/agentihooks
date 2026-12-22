import itertools
import threading
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from nats.errors import TimeoutError as BusTimeout

from scripts import openbao_kv
from scripts.events import nkey
from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth, both_stores, cli, hive_state, invite, nats_grant, remove
from tests.hive import test_nats_grant as bus

pytestmark = pytest.mark.unit

signer: Any = bus.signer
admin: Any = bus.admin
_opens: Any = bus._opens  # pyright: ignore[reportPrivateUsage]
_refresh: Any = bus._refresh  # pyright: ignore[reportPrivateUsage]
BUS = "AGENTIHOOKS_BUS"
RUNS = [(signed, up) for signed in (True, False) for up in (True, False)]


class Down:
    def get(self, key: str) -> Any:
        raise BusTimeout


@pytest.fixture
def fleet(admin: Any, signer: nats_grant.Signer, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    import fakeredis

    copies: dict[str, Any] = {
        bucket: RedisStateStore(fakeredis.FakeRedis(decode_responses=True), bucket) for bucket in both_stores.BUCKETS
    }
    world = SimpleNamespace(redis=admin, signer=signer, signed=True, push=nats_grant.push)
    monkeypatch.delenv(BUS, raising=False)
    monkeypatch.setattr(both_stores, "_PAUSED", {})
    monkeypatch.setattr(hive_state, "_OPENED", dict(copies))
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(cli, "_signer", lambda: world.signer if world.signed else None)
    monkeypatch.setenv(openbao_kv.URL_ENV, "https://bao.example")
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, "t")
    monkeypatch.delenv(nats_grant.SIGNER_ENV, raising=False)
    monkeypatch.setattr(remove, "STEPS", [step for step in remove.STEPS if step[0] == "member"])

    def missed(*_: object) -> None:
        raise TimeoutError

    def turn(up: bool) -> None:
        monkeypatch.setattr(nats_grant, "push", world.push if up else missed)
        for bucket, copy in copies.items():
            monkeypatch.setitem(hive_state._OPENED, bucket, copy if up else Down())  # pyright: ignore[reportPrivateUsage]

    world.turn = turn
    return world


def _joined(fleet: SimpleNamespace, name: str) -> SimpleNamespace:
    grant = auth.mint(fleet.redis, name, bus.PUBLIC)
    listed = replace(fleet.signer, member_swarms={grant["id"]: ("rig",)})
    creds = _refresh(fleet.redis, listed, grant["ledger_credential"])["nats_credentials"]
    assert _opens(fleet.signer, creds)
    return SimpleNamespace(id=grant["id"], name=name, ledger=grant["ledger_credential"], creds=creds, listed=listed)


def _code(command: str, given: str) -> int:
    try:
        return cli.main([command, given])
    except Exception:
        return 1


def _redis_ended(fleet: SimpleNamespace, member: SimpleNamespace) -> bool:
    known = auth.ledger_member(fleet.redis, member.ledger) is not None
    return not known and f"hive-{member.id}" not in fleet.redis.acl_users()


@pytest.mark.feature("hive-bus-revocation-confirmed")
@pytest.mark.parametrize("both", [True, False], ids=["dual-write", "redis-only"])
@pytest.mark.parametrize("by", ["id", "name"])
@pytest.mark.parametrize("command", ["revoke", "remove"])
def test_a_revocation_exits_zero_only_once_the_redis_login_and_the_nats_credential_are_both_ended(
    fleet: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, command: str, by: str, both: bool
) -> None:
    monkeypatch.setenv(both_stores.BOTH_ENV, ",".join(both_stores.BUCKETS) if both else "")
    wrong: list[str] = []
    for number, runs in enumerate(itertools.product(RUNS, RUNS)):
        fleet.turn(True)
        member = _joined(fleet, f"h{number}")
        for turn, (signed, up) in enumerate(runs):
            fleet.signed = signed
            fleet.turn(up)
            code = _code(command, getattr(member, by))
            ended = (_redis_ended(fleet, member), not _opens(fleet.signer, member.creds))
            cell = f"{runs} run {turn + 1}: exit {code}, redis ended {ended[0]}, nats ended {ended[1]}"
            if code == 0 and ended != (True, True):
                wrong.append(f"passed as done: {cell}")
            if not ended[0]:
                wrong.append(f"kept the redis login: {cell}")
            if signed and up and ended != (True, True):
                wrong.append(f"did not end it: {cell}")
            if signed and up and code != 0 and (turn == 0 or runs[0] != (True, True)):
                wrong.append(f"refused a revocation that is done: {cell}")
    assert wrong == []


@pytest.mark.feature("hive-bus-revocation-confirmed")
def test_a_refresh_between_the_push_and_the_end_of_the_member_gets_no_credential_that_survives(
    fleet: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = _joined(fleet, "h1")
    end, late = auth.revoke, list[str]()

    def refreshed_first(*given: Any) -> None:
        time.sleep(1.1)
        late.append(_refresh(fleet.redis, member.listed, member.ledger)["nats_credentials"])
        end(*given)

    monkeypatch.setattr(auth, "revoke", refreshed_first)

    assert _code("revoke", member.id) == 0
    assert nkey.claims(nkey.parse_creds(late[0])[0])["iat"] > nkey.claims(nkey.parse_creds(member.creds)[0])["iat"]
    assert not _opens(fleet.signer, late[0])


@pytest.mark.feature("hive-bus-revocation-confirmed")
def test_two_revocations_at_once_never_drop_one_another(
    fleet: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _joined(fleet, "h1"), _joined(fleet, "h2")
    reading, moved = threading.Event(), threading.Event()
    codes: dict[str, int] = {}
    lock = fleet.redis.lock

    def slow(signed: nats_grant.Signer, jwt: str) -> None:
        if not reading.is_set():
            reading.set()
            assert moved.wait(30)
        fleet.push(signed, jwt)

    def asked(*given: Any, **options: Any) -> Any:
        if reading.is_set():
            moved.set()
        return lock(*given, **options)

    monkeypatch.setattr(nats_grant, "push", slow)
    monkeypatch.setattr(fleet.redis, "lock", asked)

    def run(member: SimpleNamespace, done: threading.Event | None) -> None:
        codes[member.name] = _code("revoke", member.id)
        if done is not None:
            done.set()

    one = threading.Thread(target=run, args=(first, None))
    one.start()
    assert reading.wait(10)
    two = threading.Thread(target=run, args=(second, moved))
    two.start()
    one.join(30)
    two.join(30)

    assert codes == {"h1": 0, "h2": 0}
    assert not _opens(fleet.signer, first.creds)
    assert not _opens(fleet.signer, second.creds)


@pytest.mark.feature("hive-bus-revocation-confirmed")
def test_a_redis_error_while_the_bus_revocation_is_sent_still_ends_the_redis_login(
    fleet: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from redis.exceptions import ConnectionError as Unreachable

    member = _joined(fleet, "h1")

    def dropped(*_: object) -> dict[str, int]:
        raise Unreachable("closed")

    with monkeypatch.context() as patched:
        patched.setattr(nats_grant, "revoked", dropped)
        assert _code("revoke", member.id) == 1
    assert _redis_ended(fleet, member)
    assert _opens(fleet.signer, member.creds)

    assert _code("revoke", member.id) == 0
    assert not _opens(fleet.signer, member.creds)


@pytest.mark.feature("hive-bus-revocation-confirmed")
def test_removing_a_hive_by_name_also_ends_an_older_member_of_that_name_nats_never_confirmed(
    fleet: SimpleNamespace,
) -> None:
    older = _joined(fleet, "h1")
    fleet.signed = False
    assert _code("remove", "h1") == 1
    newer = _joined(fleet, "h1")
    assert _code("remove", "h1") == 1
    fleet.signed = True

    assert _code("remove", "h1") == 0
    assert not _opens(fleet.signer, older.creds)
    assert not _opens(fleet.signer, newer.creds)
    assert _code("remove", older.id) == 1


@pytest.mark.feature("hive-bus-revocation-confirmed")
def test_ending_a_long_gone_member_by_id_leaves_the_live_member_of_its_name_alone(fleet: SimpleNamespace) -> None:
    gone = _joined(fleet, "h1")
    auth.revoke(fleet.redis, gone.id)
    fleet.redis.delete(invite.bus_revocations.UNSENT)
    live = _joined(fleet, "h1")
    login = fleet.redis.acl_getuser(f"hive-{live.id}")
    records = {key: fleet.redis.hgetall(key) for key in fleet.redis.scan_iter(match="*:state:*:current")}

    assert _code("revoke", gone.id) == 0

    assert not _opens(fleet.signer, gone.creds)
    assert _opens(fleet.signer, live.creds)
    assert fleet.redis.acl_getuser(f"hive-{live.id}") == login
    assert auth.ledger_member(fleet.redis, live.ledger) == live.id
    assert {key: fleet.redis.hgetall(key) for key in records} == records
    assert list(fleet.redis.hgetall(nats_grant.REVOKED)) == [nats_grant.member_user(fleet.signer, gone.id).public]
    assert invite.bus_revocations.unsent(fleet.redis, "h1") == []

    renewed = _refresh(fleet.redis, live.listed, live.ledger)
    assert renewed["id"] == live.id
    assert _opens(fleet.signer, renewed["nats_credentials"])
    assert fleet.redis.acl_getuser(f"hive-{live.id}")["enabled"]


@pytest.mark.feature("hive-bus-revocation-confirmed")
def test_a_revocation_through_invite_is_listed_as_unsent_until_hive_revoke_ends_it(fleet: SimpleNamespace) -> None:
    member = _joined(fleet, "h1")
    auth.revoke(fleet.redis, member.id)
    assert invite.bus_revocations.unsent(fleet.redis, "h1") == [member.id]
    assert _opens(fleet.signer, member.creds)

    assert _code("revoke", "h1") == 0
    assert invite.bus_revocations.unsent(fleet.redis, "h1") == []
    assert not _opens(fleet.signer, member.creds)


@pytest.mark.feature("hive-bus-revocation-confirmed")
def test_the_bus_setting_alone_makes_a_shell_without_a_signer_refuse(
    fleet: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    quiet, known = (auth.mint(fleet.redis, name, bus.PUBLIC)["id"] for name in ("h1", "h2"))
    fleet.signed = False
    assert _code("revoke", quiet) == 0
    assert capsys.readouterr().out == f"revoked {quiet}\n"

    monkeypatch.setenv(BUS, "nats")
    assert _code("revoke", known) == 1
    assert capsys.readouterr().err == (
        f"hive revoke refused: the NATS credential of {known} may still work (AGENTIHOOKS_NATS_SIGNER names no "
        f"signer here); agentihooks hive revoke {known} ends it; the member {known} and its Redis user are revoked\n"
    )


@pytest.mark.feature("hive-bus-revocation-confirmed")
def test_a_hive_endpoint_with_a_signer_marks_the_swarm_so_members_of_an_older_release_count_too(
    fleet: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    older = auth.mint(fleet.redis, "h1", bus.PUBLIC)["id"]

    class Endpoint:
        server_address = ("127.0.0.1", 8770)

        def serve_forever(self) -> None:
            fleet.signed = False

    def endpoint(*_: object, **__: object) -> Endpoint:
        return Endpoint()

    def no_ca() -> None:
        return None

    monkeypatch.setattr(cli.server, "make_server", endpoint)
    monkeypatch.setattr(cli.ledger_ca, "served", no_ca)
    monkeypatch.setenv("AGENTIHOOKS_STATE_BUS_BUCKETS", "")

    assert _code("serve", "--redis-url=redis://hive.example/0") == 0
    assert _code("revoke", older) == 1


@pytest.mark.feature("hive-bus-revocation-confirmed")
def test_a_name_two_members_hold_is_refused_and_an_unknown_one_ends_nothing(
    fleet: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    held = sorted(auth.mint(fleet.redis, "h1", bus.PUBLIC)["id"] for _ in range(2))

    assert _code("revoke", "h1") == 1
    assert capsys.readouterr().err == (
        f"hive revoke refused: h1 names the members {', '.join(held)}; pass the id of one\n"
    )
    assert _code("revoke", "h2") == 1
    assert capsys.readouterr().err == "hive revoke refused: no hive member h2\n"
    assert sorted(auth.members(fleet.redis)) == held
    assert fleet.redis.hgetall(nats_grant.REVOKED) == {}


@pytest.mark.feature("hive-bus-revocation-confirmed")
def test_the_root_hive_gets_a_working_credential_again_after_its_own_was_revoked(fleet: SimpleNamespace) -> None:
    listed = replace(fleet.signer, member_swarms={"root": ("rig",)})
    before = nats_grant.mint(listed, "root")
    nats_grant.revoke(fleet.redis, fleet.signer, "root")
    assert not _opens(fleet.signer, before)
    time.sleep(1.1)
    assert _opens(fleet.signer, nats_grant.mint(listed, "root"))

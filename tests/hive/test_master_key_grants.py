from fnmatch import fnmatchcase
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events import record_names
from scripts.events.memory import subject_matches
from scripts.hive import agent_hives, auth, bus_revocations, cli, hive_state, nats_grant, registry, server
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import RedisStore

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
def admin() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


def _settle(admin: Any, *member_ids: str) -> None:
    auth.settle_masters(admin, {auth.MASTERS_ENV: ",".join(member_ids)})


def _writes(admin: Any, member_id: str, suffix: str) -> bool:
    patterns = auth.writable_keys(member_id, member_id in auth.masters(admin))
    return any(fnmatchcase(f"{ROOT}:{suffix}", pattern) for pattern in patterns)


def _first_start(admin: Any, monkeypatch: pytest.MonkeyPatch, capable: bool) -> tuple[str, list[str]]:
    """The subjects the NATS login of a pod may write, after its endpoint started, it joined and set its own settings."""

    class Endpoint:
        server_address = ("127.0.0.1", 8770)

        def serve_forever(self) -> None:
            return None

    minted, signed = auth.mint(admin, "new hive"), list[tuple[str, bool]]()
    member_id = minted["id"]
    monkeypatch.setenv(auth.MASTERS_ENV, member_id if capable else "")
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    monkeypatch.setattr(server, "make_server", lambda *args, **kwargs: Endpoint())
    assert cli.main(["serve"]) == 0

    def mint(signer: object, member: str, master: bool, state_admin: bool) -> str:
        signed.append((member, master))
        return "signed"

    monkeypatch.setattr(nats_grant, "require_listed", lambda signer, member: ("proof",))
    monkeypatch.setattr(nats_grant, "mint", mint)
    monkeypatch.setattr(bus_revocations, "issued", lambda redis: None)
    signer: Any = SimpleNamespace(url="nats://bus:4222")
    joined = server._grant(admin, minted["ledger_credential"], signer)
    assert joined["id"] == member_id and joined["nats_credentials"] == "signed"
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", member_id)
    settings = ["ephemeral=yes", "draining=no", "excluded="]
    assert cli.main(["set", "--keep", "--reason", "the worker started", member_id, *settings]) == 0
    shown = registry.show(admin, member_id)
    assert shown is not None and shown["excluded"] == []
    [(member, master)] = signed
    return member_id, nats_grant.member_claims("user", ("proof",), member=member, master=master)["pub"]["allow"]


def _allows(allow: list[str], key: str) -> bool:
    name = ".".join(record_names.token(part) for part in key.split(":"))
    return any(subject_matches(pattern, f"$KV.{record_names.BUCKET}.k.{name}") for pattern in allow)


@pytest.mark.feature("hive-master-grant-startup")
@pytest.mark.parametrize("capable", [True, False])
def test_a_first_start_signs_a_login_with_master_keys_only_for_a_listed_member(
    admin: Any, monkeypatch: pytest.MonkeyPatch, capable: bool
) -> None:
    member_id, allow = _first_start(admin, monkeypatch, capable)

    assert _allows(allow, f"{ROOT}:hive:{member_id}:readings")
    for suffix in ("swarm:proof:masters-channel", "swarm:proof:config"):
        assert _allows(allow, f"{ROOT}:{suffix}") is capable, suffix
    assert not _allows(allow, f"{auth.PREFIX}:state:credentials:current")


@pytest.mark.feature("hive-master-key-grants")
def test_a_master_capable_member_writes_no_key_of_another_hive_and_no_member_list(admin: Any) -> None:
    _settle(admin, "m1")
    for suffix in ("hive:m2:inbox:item:private", "hive:members", "hives", "unrelated:private"):
        assert not _writes(admin, "m1", suffix), suffix
    patterns = auth.writable_keys("m1", True)
    for key in ("outside:private", f"{auth.PREFIX}:state:credentials:current"):
        assert not any(fnmatchcase(key, pattern) for pattern in patterns), key


@pytest.mark.feature("hive-master-key-grants")
def test_an_endpoint_without_the_setting_keeps_the_stored_master_members(admin: Any) -> None:
    minted = auth.mint(admin, "candidate")
    _settle(admin, minted["id"])

    auth.settle_masters(admin, {})

    assert auth.masters(admin) == {minted["id"]}


@pytest.mark.parametrize("listed", ["not a member id", "m1,../m2"])
@pytest.mark.feature("hive-master-key-grants")
def test_a_malformed_master_member_list_is_refused_before_any_write(admin: Any, listed: str) -> None:
    with pytest.raises(auth.HiveError, match=auth.MASTERS_ENV):
        auth.settle_masters(admin, {auth.MASTERS_ENV: listed})

    assert auth.masters(admin) == frozenset()


@pytest.mark.feature("hive-master-key-grants")
def test_listed_masters_names_each_comma_separated_member_id() -> None:
    assert auth.listed_masters({auth.MASTERS_ENV: "m2,m1"}) == ("m1", "m2")


@pytest.mark.feature("hive-master-key-grants")
def test_a_refused_master_member_write_names_the_underlying_refusal(
    admin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import StoreError

    def _amend(*_args: object, **_kwargs: object) -> None:
        raise StoreError("down")

    monkeypatch.setattr(hive_state, "amend", _amend)

    with pytest.raises(auth.StoreRefused, match=r"^the hive state store refused the master capable members \(down\)$"):
        auth.settle_masters(admin, {auth.MASTERS_ENV: "m1"})

    assert auth.masters(admin) == frozenset()


@pytest.mark.parametrize("capable", [True, False])
@pytest.mark.feature("hive-master-key-grants")
def test_the_master_list_widens_the_member_it_names_and_no_worker(admin: Any, capable: bool) -> None:
    member_id, worker_id = (auth.mint(admin, name)["id"] for name in ("candidate", "worker"))

    _settle(admin, *([member_id] if capable else []))

    assert (member_id in auth.masters(admin)) is capable
    for suffix in MASTER_SUFFIXES:
        assert _writes(admin, member_id, suffix) is capable, suffix
        assert not _writes(admin, worker_id, suffix), suffix


@pytest.mark.feature("hive-master-key-grants")
def test_settling_without_the_member_removes_its_master_grants(admin: Any) -> None:
    minted = auth.mint(admin, "candidate")
    member_id = minted["id"]
    _settle(admin, member_id)
    assert member_id in auth.masters(admin)
    for suffix in MASTER_SUFFIXES:
        assert _writes(admin, member_id, suffix), suffix

    _settle(admin)

    assert auth.masters(admin) == frozenset()
    for suffix in MASTER_SUFFIXES:
        assert not _writes(admin, member_id, suffix), suffix


@pytest.mark.parametrize("capable", [False, True])
@pytest.mark.feature("hive-master-key-grants")
def test_refresh_preserves_the_members_role_grants(admin: Any, capable: bool) -> None:
    minted = auth.mint(admin, "candidate")
    member_id = minted["id"]
    _settle(admin, *([member_id] if capable else []))

    assert auth.refresh(admin, minted["ledger_credential"])["id"] == member_id

    assert (member_id in auth.masters(admin)) is capable
    for suffix in MASTER_SUFFIXES:
        assert _writes(admin, member_id, suffix) is capable, suffix


@pytest.mark.feature("hive-master-key-grants")
def test_settings_a_worker_writes_about_itself_grant_no_master_key(admin: Any) -> None:
    minted = auth.mint(admin, "worker")
    registry.update(admin, minted["id"], ["excluded=", "master-swarms=proof", "capabilities=master"])

    auth.refresh(admin, minted["ledger_credential"])

    assert auth.masters(admin) == frozenset()
    assert not _writes(admin, minted["id"], "swarm:proof:masters-channel")


@pytest.mark.feature("hive-master-hosts")
def test_settings_a_worker_writes_about_itself_never_let_it_host_a_master(
    admin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_MASTER_HOSTS", "enforce")
    worker, listed = (auth.mint(admin, name)["id"] for name in ("worker", "candidate"))
    _settle(admin, listed)
    registry.update(admin, worker, ["excluded=", "master-swarms=proof", "capabilities=master"])

    store, names = RedisStore(admin), {worker: "master@a1b2c3-0001", listed: "master@a1b2c3-0002"}
    placements = {name: member for member, name in names.items()}
    hive_state.amend(hive_state.credentials(admin, auth.PREFIX), "placements.proof", lambda _: placements)

    held = {member: agent_hives.holds(store, member, "proof", name) for member, name in names.items()}

    assert held == {worker: False, listed: True}

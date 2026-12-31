import json
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import master_claude_login as login
from scripts.events import config, factory, memory
from scripts.events.config import BusConfig
from scripts.events.record_names import LOGIN_BUCKET, bucket_of
from scripts.hive import auth, hive_state, machine, registry
from scripts.hub import slots
from scripts.routing import login_clock
from scripts.routing import login_clock_holders as holders
from scripts.routing import login_clock_state as state
from scripts.storage.errors import NotPermitted
from scripts.swarm import naming
from tests.hive.member_login import Member
from tests.hive.test_nats_grant import _unscoped, _user_creds
from tests.hive.test_nats_grant import signer as signer
from tests.store_double import StoreDouble, StoreServer

pytestmark = [pytest.mark.unit, pytest.mark.feature("member-learns-login-holders")]

HELD, FREE = "held@example.com", "free@example.com"


class MemberLogin(Member):
    """The records as a member login has them: it writes its own keys and is refused every read of the login records."""

    refused = 0

    def see(self, *command: Any, alone: bool = True) -> None:
        if any(isinstance(part, str) and ":" in part and bucket_of(part) == LOGIN_BUCKET for part in command[1:]):
            self.refused += 1
            raise NotPermitted("no permission to read the login records")
        super().see(*command, alone=alone)


class Fleet:
    """The hub's records, the member's view of them, and one master on another machine that holds slot 2."""

    def __init__(self) -> None:
        server = StoreServer()
        self.hub = StoreDouble(server)
        self.id = auth.mint(self.hub, "automation")["id"]
        self.member = MemberLogin(server, self.id)
        registry.register(self.hub, self.id, "automation", [])
        self.beat(self.id)
        self.beat("workstation", {f"interactive:claude:{HELD}": 1})
        master = naming.build("master", "323133", 7)
        self.agents = [
            SimpleNamespace(
                name=master,
                lane="master",
                account=HELD,
                harness="claude",
                state="working",
                hive="workstation",
                route_kind="master-login",
            )
        ]

    def beat(self, hive: str, report: dict[str, int] | None = None) -> None:
        hive_state.indexed(self.hub, hive, True)
        registry.beat(self.hub, hive, {"heartbeat_at": registry.wall_ms(), "slots": []})
        self.hub.set(f"{registry.key(hive)}:sessions", json.dumps(report or {}))

    def store(self, redis: Any) -> Any:
        return SimpleNamespace(redis=redis, slugs=lambda: ["rig"], agents=lambda slug: self.agents)


@pytest.fixture
def fleet(monkeypatch: pytest.MonkeyPatch) -> Fleet:
    found = Fleet()
    monkeypatch.setattr(login, "logins", lambda: {1: FREE, 2: HELD})
    monkeypatch.setattr(login, "holders", lambda folder: {})
    monkeypatch.setattr(login, "readers", lambda: {})
    monkeypatch.setattr(holders.terminate_agent, "sessions", lambda: [])
    monkeypatch.setattr(holders.swarm_store, "connect", lambda environ: found.store(found.member))
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", found.id)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", "https://hub.example/hive/refresh")
    monkeypatch.setenv(config.SWARMS_ENV, "rig")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    return found


@pytest.fixture
def bus(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The bus the member and the hub share; the member's own close leaves it open."""
    shared = memory.open_bus(BusConfig(scoped=True))
    member: Any = SimpleNamespace(request=shared.request, close=lambda: None)
    monkeypatch.setattr(BusConfig, "from_environ", classmethod(lambda cls, *_: BusConfig(backend="nats")))
    monkeypatch.setattr(factory, "open_bus", lambda config: member)
    yield shared
    shared.close()


def served(bus: Any, fleet: Fleet) -> None:
    admitter: Any = fleet.store(fleet.hub)
    slots.serve(bus, admitter=SimpleNamespace(store=admitter))  # pyright: ignore[reportArgumentType]


@pytest.mark.feature("member-learns-login-holders")
def test_a_member_refused_the_login_records_learns_the_true_holders(fleet: Fleet, bus: Any) -> None:
    served(bus, fleet)
    observed = holders.snapshot()
    assert observed.protected == {2: f"{fleet.agents[0].name} on workstation"}
    assert set(observed.readers) == {2}
    assert fleet.member.refused == 0


@pytest.mark.feature("member-learns-login-holders")
@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize(
    ("old", "member", "hive"),
    [(True, False, False), (False, True, False), (True, True, False), (False, False, True), (True, False, True)],
)
def test_a_silent_member_or_hive_protects_every_slot_and_an_old_host_name_none(
    fleet: Fleet, bus: Any, monkeypatch: pytest.MonkeyPatch, own: bool, old: bool, member: bool, hive: bool
) -> None:
    served(bus, fleet)
    if own:
        monkeypatch.delenv("AGENTIHOOKS_HIVE_URL")
        monkeypatch.setattr(holders.swarm_store, "connect", lambda environ: fleet.store(fleet.hub))
    if old:
        fleet.hub.hset(machine.MACHINES, "ssh://old:22", "old")
    if member:
        auth.mint(fleet.hub, "silent")
    if hive:
        hive_state.indexed(fleet.hub, "stopped", True)
        registry.beat(fleet.hub, "stopped", {"heartbeat_at": 1, "slots": []})
    assert set(holders.snapshot().protected) == ({1, 2} if member or hive else {2})


def silent(bus: Any, fleet: Fleet) -> None:
    pass


def answering(answer: bytes) -> Callable[[Any, Fleet], None]:
    return lambda bus, fleet: bus.serve(f"{slots.SLOTS}.*.*", "hub", lambda subject, data: answer)


@pytest.mark.parametrize(
    "hub",
    [
        silent,
        answering(b'{"ok": true, "result": []}'),
        answering(b'{"ok": true, "result": null}'),
        answering(b'{"ok": true, "result": [7]}'),
        answering(b'{"ok": true}'),
        answering(b"no json"),
    ],
)
@pytest.mark.feature("member-learns-login-holders")
def test_a_hub_that_names_no_machine_protects_every_slot(
    fleet: Fleet, bus: Any, hub: Callable[[Any, Fleet], None]
) -> None:
    hub(bus, fleet)
    assert set(holders.snapshot().protected) == {1, 2}


@pytest.mark.feature("member-learns-login-holders")
def test_a_machine_that_is_no_member_reads_the_records_itself(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_HIVE_URL")
    monkeypatch.setattr(holders.swarm_store, "connect", lambda environ: fleet.store(fleet.hub))
    monkeypatch.setattr(factory, "open_bus", lambda config: pytest.fail("the hub was asked"))
    assert set(holders.snapshot().protected) == {2}


@pytest.mark.feature("member-learns-login-holders")
def test_a_signed_member_login_gets_the_holders_and_still_no_login_record(
    fleet: Fleet, signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nats.errors import TimeoutError as NatsTimeout

    from scripts.events import nats
    from scripts.events.bus import StateRefused

    def login_of(credentials: str, provision: bool) -> BusConfig:
        return BusConfig(backend="nats", url=signer.url, credentials=credentials, provision=provision)

    own = login_of(_unscoped(signer, fleet.id), False)
    hub: Any = nats.open_bus(login_of(_user_creds(signer.account, "hub"), True))
    member: Any = nats.open_bus(own)
    monkeypatch.setattr(BusConfig, "from_environ", classmethod(lambda cls, *_: own))
    try:
        hub.state(LOGIN_BUCKET)
        served(hub, fleet)
        assert set(holders.snapshot().protected) == {2}
        with pytest.raises((StateRefused, NatsTimeout, TimeoutError)):
            member.state(LOGIN_BUCKET).get("k")
        monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "another")
        assert set(holders.snapshot().protected) == {1, 2}
    finally:
        member.close()
        hub.close()


@pytest.mark.feature("member-learns-login-holders")
def test_an_older_hub_is_named_as_the_reason_every_slot_is_protected(fleet: Fleet, bus: Any) -> None:
    refusal = {"ok": False, "error": "unknown slot operation 'owned_machines'"}
    answering(json.dumps(refusal).encode())(bus, fleet)
    reasons = holders.snapshot().protected
    assert set(reasons) == {1, 2}
    assert all("hub runs an older release" in reason for reason in reasons.values())


@pytest.mark.feature("member-learns-login-holders")
def test_a_master_capable_member_takes_and_frees_the_shared_lock_of_the_clock(fleet: Fleet) -> None:
    fleet.member.granted = auth.writable_keys(fleet.id, True)
    for _ in range(2):
        with state.alone(), pytest.raises(login.LoginRefused, match="another machine"), state.alone():
            pytest.fail("two renewals ran at once")


@pytest.mark.feature("member-learns-login-holders")
def test_a_member_without_master_rights_signs_nothing_in(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(login_clock, "_sign_in", lambda: pytest.fail("a sign in started"))
    assert login_clock.main() == 0
    assert "signs nothing in" in capsys.readouterr().err


@pytest.mark.feature("member-learns-login-holders")
def test_the_fresh_check_fails_once_a_member_reads_the_records_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.registered import member_learns_login_holders
    from scripts.hive import owned_machines

    assert member_learns_login_holders.check()
    monkeypatch.setattr(owned_machines, "names", machine.owned)
    assert not member_learns_login_holders.check()

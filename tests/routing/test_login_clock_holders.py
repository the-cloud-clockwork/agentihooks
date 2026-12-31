from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts.swarm import naming

pytestmark = [pytest.mark.unit, pytest.mark.feature("login-clock-leaves-used-slots")]


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import login_clock_holders as holders

    monkeypatch.setattr(holders.machine, "owned", lambda redis: set())
    monkeypatch.setattr(holders.machine, "removed", lambda redis: {})
    monkeypatch.setattr(holders.terminate_agent, "sessions", lambda: [])


def _one_session(monkeypatch: pytest.MonkeyPatch, environ: bytes | None) -> None:
    from scripts.routing import login_clock_holders as holders

    original = Path.read_bytes

    def read(path: Path) -> bytes:
        if path != Path("/proc/123/environ"):
            return original(path)
        if environ is None:
            raise PermissionError("unreadable")
        return environ

    session = SimpleNamespace(target="claude", name="", session_id="", process=SimpleNamespace(pid=123))
    monkeypatch.setattr(login, "logins", lambda: {2: "used", 3: "free"})
    monkeypatch.setattr(login, "holders", lambda folder: {})
    monkeypatch.setattr(login, "readers", lambda: {})
    monkeypatch.setattr(holders.terminate_agent, "sessions", lambda: [session])
    monkeypatch.setattr(Path, "read_bytes", read)


@pytest.mark.parametrize("kind", ["master", "slave"])
@pytest.mark.feature("login-clock-leaves-used-slots")
def test_remote_protected_accounts_are_matched_independently_of_slot_number(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from scripts.routing import login_clock_holders as holders

    monkeypatch.setattr(login, "logins", lambda: {2: "used", 3: "free"})
    monkeypatch.setattr(login, "holders", lambda folder: {})
    monkeypatch.setattr(login, "readers", lambda: {})
    agent = SimpleNamespace(
        name=naming.build(kind, "323133", 31764),
        lane=kind,
        account="used",
        harness="claude",
        state="working",
        hive="remote",
        route_kind="master-login",
    )
    store = Mock()
    store.slugs.return_value = ["swarm"]
    store.agents.return_value = [agent]
    monkeypatch.setattr(holders.swarm_store, "connect", lambda environ: store)
    monkeypatch.setattr(holders.registry, "hives", lambda redis: [{"id": "remote"}])
    monkeypatch.setattr(holders.registry, "live", lambda hive, now: True)
    monkeypatch.setattr(holders.agent_lists, "processes", lambda redis, hive: ({}, True))
    observed = holders.snapshot()
    assert 2 in observed.protected
    assert 3 not in observed.protected


@pytest.mark.parametrize("report,readable,live", [(None, True, True), ({}, False, True), ({}, True, False)])
@pytest.mark.feature("login-clock-leaves-used-slots")
def test_an_unreadable_or_stale_machine_protects_every_slot(
    monkeypatch: pytest.MonkeyPatch, report: dict[str, int] | None, readable: bool, live: bool
) -> None:
    from scripts.routing import login_clock_holders as holders

    monkeypatch.setattr(login, "logins", lambda: {2: "used", 3: "free"})
    monkeypatch.setattr(login, "holders", lambda folder: {})
    monkeypatch.setattr(login, "readers", lambda: {})
    store = Mock()
    store.slugs.return_value = []
    monkeypatch.setattr(holders.swarm_store, "connect", lambda environ: store)
    monkeypatch.setattr(holders.registry, "hives", lambda redis: [{"id": "remote"}])
    monkeypatch.setattr(holders.registry, "live", lambda hive, now: live)
    monkeypatch.setattr(holders.agent_lists, "processes", lambda redis, hive: (report, readable))
    assert set(holders.snapshot().protected) == {2, 3}


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_a_failed_fleet_read_keeps_slots_protected(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import login_clock_holders as holders

    monkeypatch.setattr(login, "logins", lambda: {2: "used"})
    monkeypatch.setattr(login, "holders", lambda folder: {})
    monkeypatch.setattr(login, "readers", lambda: {})

    def broken(environ: object) -> None:
        raise OSError("unreadable")

    monkeypatch.setattr(holders.swarm_store, "connect", broken)
    assert 2 in holders.snapshot().protected


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_heartbeat_reader_counts_keep_remote_ordinary_sessions_in_use(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import login_clock_holders as holders

    monkeypatch.setattr(login, "logins", lambda: {2: "used", 3: "free"})
    monkeypatch.setattr(holders, "_local", lambda named: ({}, {}))
    store = Mock()
    store.slugs.return_value = []
    monkeypatch.setattr(holders.swarm_store, "connect", lambda environ: store)
    monkeypatch.setattr(holders.registry, "hives", lambda redis: [{"id": "remote"}])
    monkeypatch.setattr(holders.registry, "live", lambda hive, now: True)
    monkeypatch.setattr(holders.agent_lists, "processes", lambda redis, hive: ({"claude:used": 2}, True))
    observed = holders.snapshot()
    assert observed.protected == {}
    assert observed.readers == {2: ("",)}


@pytest.mark.parametrize("environ", [None, b""])
@pytest.mark.feature("login-clock-leaves-used-slots")
def test_an_unreadable_local_session_protects_every_login(
    monkeypatch: pytest.MonkeyPatch, environ: bytes | None
) -> None:
    from scripts.routing import login_clock_holders as holders

    _one_session(monkeypatch, environ)
    protected, _ = holders._local(login.logins())
    assert set(protected) == {2, 3}


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_a_readable_session_on_the_plain_home_protects_no_login(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import login_clock_holders as holders

    _one_session(monkeypatch, b"HOME=/home/someone\0")
    assert holders._local(login.logins()) == ({}, {})


@pytest.mark.parametrize("selector", login.SELECTORS)
@pytest.mark.parametrize("profile,held", [("engineer", set[int]()), ("master", {2}), ("slave", {2})])
@pytest.mark.feature("login-clock-leaves-used-slots")
def test_a_session_on_the_home_of_a_slot_is_its_reader(
    monkeypatch: pytest.MonkeyPatch, selector: str, profile: str, held: set[int]
) -> None:
    from scripts.routing import login_clock_holders as holders

    _one_session(monkeypatch, f"{selector}={login.home(2)}\0AGENTIHOOKS_PROFILE={profile}\0".encode())
    protected, readers = holders._local(login.logins())
    assert set(protected) == held
    assert readers == {2: ("",)}


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_a_codex_session_does_not_read_a_claude_login(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import login_clock_holders as holders

    monkeypatch.setattr(login, "logins", lambda: {2: "used", 3: "free"})
    monkeypatch.setattr(login, "holders", lambda folder: {})
    monkeypatch.setattr(login, "readers", lambda: {})
    session = SimpleNamespace(target="codex")
    monkeypatch.setattr(holders.terminate_agent, "sessions", lambda: [session])
    protected, readers = holders._local(login.logins())
    assert protected == {}
    assert readers == {}


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_a_recorded_machine_missing_its_heartbeat_protects_every_login(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import login_clock_holders as holders

    monkeypatch.setattr(login, "logins", lambda: {2: "used", 3: "free"})
    monkeypatch.setattr(holders, "_local", lambda named: ({}, {}))
    store = Mock()
    store.slugs.return_value = []
    monkeypatch.setattr(holders.swarm_store, "connect", lambda environ: store)
    monkeypatch.setattr(holders.registry, "hives", lambda redis: [])
    monkeypatch.setattr(holders.machine, "owned", lambda redis: {"missing"})
    assert set(holders.snapshot().protected) == {2, 3}

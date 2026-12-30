from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts.swarm import naming

pytestmark = [pytest.mark.unit, pytest.mark.feature("login-clock-leaves-used-slots")]


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import login_clock_holders as holders

    monkeypatch.setattr(holders.machine, "recorded", lambda redis: set())
    monkeypatch.setattr(holders.machine, "removed", lambda redis: {})
    monkeypatch.setattr(holders.terminate_agent, "sessions", lambda: [])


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
    monkeypatch.setattr(holders.swarm_store, "connect", lambda: store)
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
    monkeypatch.setattr(holders.swarm_store, "connect", lambda: store)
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

    def broken() -> None:
        raise OSError("unreadable")

    monkeypatch.setattr(holders.swarm_store, "connect", broken)
    assert 2 in holders.snapshot().protected

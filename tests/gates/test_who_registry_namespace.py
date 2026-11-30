"""The identity pin never reads a session registry name from a record stamped in another process namespace."""

from pathlib import Path

import pytest

from hooks.context import account_sessions, broadcast
from scripts.gates.base import Who

POD = "boot/pid:[4026534117]"
SANDBOX = "boot/pid:[4026541473]"
ENDED = "engineer@323133-17631"
PLANNER = "planner@323133-9438"


@pytest.fixture
def pid_one_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    path = tmp_path / "active-sessions.json"
    monkeypatch.setattr(broadcast, "_sessions_path", lambda: path)
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", PLANNER)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    broadcast._save_sessions(
        {"ended": {"pid": 1, "status": "alive", "name": ENDED, "swarm": "demo", "process_namespace": POD}}
    )
    return monkeypatch


@pytest.mark.feature("identity-pin-ignores-other-namespace-records")
def test_a_command_in_the_registering_namespace_keeps_the_registry_name(pid_one_record: pytest.MonkeyPatch) -> None:
    pid_one_record.setattr(broadcast, "_local_namespace", lambda: POD)
    pid_one_record.setattr(account_sessions, "agent_pid", lambda: 4242)
    broadcast._save_sessions({"live": {"pid": 4242, "status": "alive", "name": ENDED, "process_namespace": POD}})

    assert Who.from_env().name == ENDED


@pytest.mark.feature("identity-pin-ignores-other-namespace-records")
def test_a_sandboxed_command_takes_its_own_name_over_a_pid_one_record_of_the_pod(
    pid_one_record: pytest.MonkeyPatch,
) -> None:
    pid_one_record.setattr(broadcast, "_local_namespace", lambda: SANDBOX)

    assert Who.from_env().name == PLANNER


@pytest.mark.feature("identity-pin-ignores-other-namespace-records")
def test_a_record_from_another_namespace_gives_no_name_and_no_swarm(pid_one_record: pytest.MonkeyPatch) -> None:
    pid_one_record.setattr(broadcast, "_local_namespace", lambda: SANDBOX)

    assert (broadcast.session_name(1), broadcast.session_swarm(1)) == ("", "")


@pytest.mark.feature("identity-pin-ignores-other-namespace-records")
def test_an_unreadable_local_namespace_refuses_stamped_records_and_keeps_unstamped_ones(
    pid_one_record: pytest.MonkeyPatch,
) -> None:
    pid_one_record.setattr(broadcast, "_local_namespace", lambda: "")
    stamped = broadcast.session_name(1)
    broadcast._save_sessions({"legacy": {"pid": 1, "status": "alive", "name": ENDED}})

    assert (stamped, broadcast.session_name(1)) == ("", ENDED)

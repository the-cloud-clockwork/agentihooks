import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts import terminate_agent
from scripts.routing import login_stop_drill

GRANT: dict[str, object] = {
    "accessToken": "made-up-access",
    "refreshToken": "made-up-renewal",
    "refreshTokenExpiresAt": 1_799_900_000_000,
    "expiresAt": 1_798_400_000_000,
}


def _store(number: int, grant: dict[str, object]) -> None:
    login.home(number).mkdir(parents=True, exist_ok=True)
    (login.home(number) / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))


@pytest.fixture(autouse=True)
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str, int], None]:
    """Two slots with a login, the second one in use by the masters; the answer adds a live session to a slot."""
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    for number in (1, 2):
        _store(number, GRANT)
        account = {login.ACCOUNT: {"emailAddress": f"login-{number}@example.com"}}
        (login.home(number) / login.CONFIG).write_text(json.dumps(account))
    login.keep_current({"slot": 2, "account": login.login_account(2)})
    sessions: list[SimpleNamespace] = []
    reads: dict[int, tuple[str, ...]] = {}

    def add(name: str, number: int) -> None:
        pid = len(sessions) + 1
        sessions.append(SimpleNamespace(name=name, process=SimpleNamespace(pid=pid)))
        reads[pid] = (str(login.home(number)),)

    monkeypatch.setattr(terminate_agent, "sessions", lambda: sessions)
    monkeypatch.setattr(terminate_agent, "agent_environ", lambda pid, names: reads[pid])
    return add


@pytest.mark.feature("login-stop-drill-refuses-held-slot")
@pytest.mark.parametrize("name", ["master@a1b2c3-0001", "slave@a1b2c3-0001"])
def test_a_slot_a_master_or_a_slave_runs_on_is_refused_and_nothing_is_restarted(
    run: Callable[[str, int], None], name: str
) -> None:
    run(name, 1)
    (login.keeper_folder(1) / login.REFRESH_LOCK).mkdir(parents=True)
    restart = Mock()
    assert login_stop_drill.drill(1, 5.0, restart) == f"slot 1 is refused: {name} runs on it"
    restart.assert_not_called()


@pytest.mark.feature("login-stop-drill-refuses-held-slot")
def test_a_slot_a_master_holds_by_its_claim_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(login, "holders", lambda folder: {"master@a1b2c3-0001": 1})
    assert login_stop_drill.refusal(1) == "slot 1 is refused: master@a1b2c3-0001 runs on it"


@pytest.mark.feature("login-stop-drill-refuses-held-slot")
def test_the_slot_the_masters_use_now_is_refused_though_nobody_runs_on_it() -> None:
    assert login_stop_drill.refusal(2) == "slot 2 is refused: the masters use it now"


@pytest.mark.feature("login-stop-drill-refuses-held-slot")
def test_a_master_that_takes_the_slot_during_the_wait_stops_the_test(
    run: Callable[[str, int], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    def renews(seconds: float) -> None:
        (login.keeper_folder(1) / login.REFRESH_LOCK).mkdir(parents=True)
        run("master@a1b2c3-0002", 1)

    monkeypatch.setattr(login_stop_drill.time, "sleep", renews)
    restart = Mock()
    assert login_stop_drill.drill(1, 5.0, restart) == "slot 1 is refused: master@a1b2c3-0002 runs on it"
    restart.assert_not_called()


@pytest.mark.feature("login-stop-drill-refuses-held-slot")
def test_a_slot_only_other_sessions_read_is_restarted_in_its_renewal(run: Callable[[str, int], None]) -> None:
    run("a session of the operator", 1)
    run("master@a1b2c3-0001", 2)
    (login.keeper_folder(1) / login.REFRESH_LOCK).mkdir(parents=True)
    renewed = {**GRANT, "accessToken": "made-up-later", "expiresAt": 1_798_430_000_000}
    assert login_stop_drill.drill(1, 5.0, lambda: _store(1, renewed)) == ""


@pytest.mark.feature("login-stop-drill-refuses-held-slot")
def test_a_slot_that_does_not_renew_in_time_restarts_nothing() -> None:
    restart = Mock()
    why = login_stop_drill.drill(1, 0.0, restart)
    assert why == "slot 1 did not renew within 0 seconds; nothing was restarted"
    restart.assert_not_called()


@pytest.mark.feature("login-stop-drill-refuses-held-slot")
def test_a_login_lost_in_the_restart_is_said(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(login_stop_drill, "SETTLE_S", 0.0)
    (login.keeper_folder(1) / login.REFRESH_LOCK).mkdir(parents=True)
    emptied = {**GRANT, "accessToken": "", "refreshToken": ""}
    why = login_stop_drill.drill(1, 5.0, lambda: _store(1, emptied))
    assert why == "slot 1 was not renewed after the restart: no login"

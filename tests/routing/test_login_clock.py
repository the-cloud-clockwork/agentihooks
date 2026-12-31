"""The clock of the stored logins, asked with a fake time over made up login files. No test starts a process, opens a
page or reaches a service: the process start, the browser table and the sign in are stand ins."""

import json
import sys
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts import master_login_browser, openbao_kv, operator_env
from scripts import master_login_renewal as renewal
from scripts.routing import login_clock, login_expiry, login_schedule, native_login
from scripts.swarm import typed_time

pytestmark = pytest.mark.unit

NOW = 1_798_200_000.0
HOUR_S = 3600
DAY_S = 24 * HOUR_S
CAPTCHA = "the browser authorization ended in captcha"


@pytest.fixture(autouse=True)
def held(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    def fill(environ: MutableMapping[str, str]) -> list[str]:
        environ["FILLED"] = "yes"
        return ["FILLED"]

    from scripts.events import memory
    from scripts.events.config import BusConfig
    from scripts.routing import login_clock_holders as holders

    shared = memory.open_bus(BusConfig(backend="memory")).state("clock")
    monkeypatch.setattr(login_clock.state.hive_state, "records", lambda redis, identity: shared)
    monkeypatch.setattr(holders.swarm_store, "connect", lambda environ: SimpleNamespace(redis=None, slugs=list))
    monkeypatch.setattr(holders.registry, "hives", lambda redis: [])
    monkeypatch.setattr(holders.machine, "recorded", lambda redis: set())
    monkeypatch.setattr(holders.machine, "removed", lambda redis: {})
    monkeypatch.setattr(holders.terminate_agent, "sessions", lambda: [])
    Path(login.hooks_config.AGENTIHOOKS_HOME).mkdir(parents=True, exist_ok=True)
    accounts = {f"n{number}atexample_com" for number in login.numbers()}
    monkeypatch.setattr(login_clock.time, "time", lambda: NOW)
    monkeypatch.setattr(master_login_browser, "held", lambda account, environ: account in accounts)
    monkeypatch.setattr(master_login_browser, "fill", lambda accounts, environ: None)
    monkeypatch.setattr(master_login_browser, "missing", lambda account, environ: [])
    monkeypatch.setattr(operator_env, "fill", fill)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    return accounts


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> Mock:
    process = Mock()
    monkeypatch.setattr(login_clock.subprocess, "Popen", process)
    return process


@pytest.fixture
def renewed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    slots: list[int] = []

    def renew(number: int, environ: Mapping[str, str], sign_in: renewal.SignIn) -> str:
        assert sign_in is renewal.by_browser
        slots.append(number)
        return "signed in again"

    monkeypatch.setattr(renewal, "renew", renew)
    return slots


def _stored(number: int, days: float | None, access: str = "made-up-access") -> None:
    target = login.home(number)
    target.mkdir(parents=True, exist_ok=True)
    ends = {} if days is None else {"refreshTokenExpiresAt": int((NOW + days * DAY_S) * 1000)}
    grant = {**({"accessToken": access} if access else {}), "expiresAt": 1, **ends}
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": f"n{number}@example.com"}}))


def _tried(number: int, hours_ago: float, result: str = "the browser authorization ended in timeout") -> None:
    path = Path(login.hooks_config.AGENTIHOOKS_HOME) / renewal.TRIES
    kept = json.loads(path.read_text()) if path.exists() else {}
    entry = {"at": NOW - hours_ago * HOUR_S, "account": f"n{number}atexample_com", "result": result}
    path.write_text(json.dumps({**kept, str(number): entry}))


@pytest.mark.feature("master-login-renewal-clock")
@pytest.mark.parametrize(("days", "due"), [(7.01, []), (7, [2]), (3, [2]), (-1, [2]), (None, [])])
def test_a_login_is_due_from_seven_days_before_its_end(days: float | None, due: list[int]) -> None:
    _stored(2, days)
    assert login_clock.due(NOW) == due


@pytest.mark.feature("master-login-renewal-clock")
@pytest.mark.parametrize(("hours", "due"), [(0, []), (5.99, []), (6, [2])])
def test_a_slot_is_tried_at_most_once_in_six_hours(hours: float, due: list[int]) -> None:
    _stored(2, 1)
    _tried(2, hours)
    assert login_clock.due(NOW) == due


@pytest.mark.feature("master-login-renewal-clock")
def test_a_try_that_was_killed_counts_as_a_try() -> None:
    _stored(2, 1)
    _tried(2, 1, renewal.STARTED)
    assert login_clock.due(NOW) == []


@pytest.mark.feature("master-login-renewal-clock")
def test_the_login_that_ends_first_comes_first_and_its_try_leaves_the_next_slot_due() -> None:
    _stored(1, 5)
    _stored(2, 2)
    assert login_clock.due(NOW) == [2, 1]
    _tried(2, 1)
    assert login_clock.due(NOW) == [1]


def _failed_its_check() -> None:
    login.mark_failed(3)


def _renewal_refused() -> None:
    marker = {"login": login.digest(login.slot_grant(3))}
    (login.root(3) / login.MARK).write_text(json.dumps(marker))


def _emptied() -> None:
    _stored(3, None, access="")


@pytest.mark.feature("master-login-renewal-clock")
@pytest.mark.parametrize("refuse", [_failed_its_check, _renewal_refused, _emptied])
def test_a_login_refused_long_before_its_date_is_due_at_once_and_first(refuse: Callable[[], None]) -> None:
    _stored(1, 1)
    _stored(3, 20)
    assert login_clock.due(NOW) == [1]
    refuse()
    assert login_clock.due(NOW) == [3, 1]
    _tried(3, 1)
    assert login_clock.due(NOW) == [1]


def _read_by_sessions(monkeypatch: pytest.MonkeyPatch, *numbers: int) -> None:
    monkeypatch.setattr(login, "in_use", lambda number: number in numbers)


def _at(clock: str) -> float:
    hours, minutes = map(int, clock.split(":"))
    return NOW + ((hours - 12) * 60 + minutes) * 60


@pytest.mark.feature("master-login-clock-waits-in-use")
@pytest.mark.parametrize(
    ("days", "clock", "succeeded", "due"),
    [
        (7, "02:21", False, []),
        (4.51, "02:21", False, []),
        (4.5, "02:21", False, [2]),
        (4.5, "01:59", False, []),
        (4.5, "05:00", False, []),
        (7, "02:00", True, [2]),
        (7, "04:59", True, [2]),
        (7, "12:21", True, []),
        (3.51, "12:21", False, []),
        (3.5, "12:21", False, [2]),
    ],
)
def test_a_slot_sessions_read_starts_only_in_the_quiet_hours_once_a_sign_in_succeeded_or_near_its_end(
    monkeypatch: pytest.MonkeyPatch, days: float, clock: str, succeeded: bool, due: list[int]
) -> None:
    at = _at(clock)
    _stored(2, days + (at - NOW) / DAY_S)
    monkeypatch.setattr(login_clock.state, "proven", lambda: succeeded)
    _tried(1, 24, renewal.SIGNED_IN if succeeded else CAPTCHA)
    _read_by_sessions(monkeypatch, 2)
    assert login_clock.due(at) == due


@pytest.mark.feature("master-login-clock-waits-in-use")
def test_a_free_slot_starts_seven_days_before_its_end_at_any_hour_also_while_the_operator_types() -> None:
    _stored(2, 7)
    typed_time.keep_any(int(NOW * 1000))
    assert login_clock.due(NOW) == [2]


@pytest.mark.feature("master-login-clock-waits-in-use")
@pytest.mark.parametrize(("seconds", "due"), [(0, []), (299, []), (300, [2]), (None, [2])])
@pytest.mark.parametrize(("days", "clock"), [(4, "03:21"), (1, "12:21")])
def test_a_slot_in_use_is_left_to_the_next_hour_while_the_operator_typed_within_five_minutes(
    monkeypatch: pytest.MonkeyPatch, days: float, clock: str, seconds: int | None, due: list[int]
) -> None:
    at = _at(clock)
    _stored(2, days + (at - NOW) / DAY_S)
    _read_by_sessions(monkeypatch, 2)
    if seconds is not None:
        typed_time.keep_any(int((at - seconds) * 1000))
    assert login_clock.due(at) == due
    assert login_clock.held_back(at) == ({} if due else {2: at + HOUR_S})


@pytest.mark.feature("master-login-clock-waits-in-use")
@pytest.mark.parametrize("refuse", [_renewal_refused, _emptied])
def test_a_refused_login_is_due_at_once_also_while_sessions_read_it(
    monkeypatch: pytest.MonkeyPatch, refuse: Callable[[], None]
) -> None:
    _stored(3, 20)
    _read_by_sessions(monkeypatch, 3)
    refuse()
    assert login_clock.due(NOW) == [3]


@pytest.mark.feature("master-login-clock-waits-in-use")
def test_a_login_in_use_that_only_failed_a_check_waits_like_any_other_and_starts_once_it_is_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored(3, 6)
    _read_by_sessions(monkeypatch, 3)
    login.mark_failed(3)
    assert login_clock.due(NOW) == []
    _read_by_sessions(monkeypatch)
    assert login_clock.due(NOW) == [3]


@pytest.mark.feature("master-login-clock-waits-in-use")
def test_a_slot_that_waits_says_so_once_with_its_latest_start_and_lets_a_free_slot_go(
    started: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _stored(1, 7)
    _read_by_sessions(monkeypatch, 1)
    assert not login_clock.start()
    said = capsys.readouterr().err.splitlines()
    assert len(said) == 1
    assert "slot 1 " in said[0]
    assert "2026-12-26 02:21 UTC" in said[0]
    _stored(2, 6)
    assert login_clock.start()
    assert capsys.readouterr().err == ""
    _stored(1, 6)
    login_clock.start()
    assert "2026-12-26 02:21 UTC" in capsys.readouterr().err


@pytest.mark.feature("master-login-renewal-clock")
def test_the_check_starts_one_process_with_the_operator_settings_and_waits_for_nothing(started: Mock) -> None:
    _stored(1, 1)
    _stored(2, 2)
    assert login_clock.start()
    started.assert_called_once()
    assert started.call_args.args == ([sys.executable, "-m", "scripts.routing.login_clock"],)
    assert started.call_args.kwargs["start_new_session"] is True
    assert started.call_args.kwargs["env"]["FILLED"] == "yes"
    assert started.return_value.mock_calls == []


@pytest.mark.feature("master-login-renewal-clock")
def test_nothing_starts_where_no_login_is_due_or_the_browser_is_elsewhere(started: Mock, held: set[str]) -> None:
    _stored(1, 10)
    assert not login_clock.start()
    _stored(1, 1)
    held.clear()
    assert not login_clock.start()
    started.assert_not_called()


@pytest.mark.feature("master-login-renewal-clock")
def test_a_due_slot_whose_browser_lacks_something_here_leaves_one_line_with_the_names(
    started: Mock, held: set[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lacks = {"n1atexample_com": ["BROWSER_TOKEN", "cmd.exe"], "n3atexample_com": ["cmd.exe"]}
    monkeypatch.setattr(master_login_browser, "missing", lambda account, environ: lacks.get(account, []))
    for number, days in ((1, 1), (2, 2), (3, 20)):
        _stored(number, days)
    held.clear()
    assert not login_clock.start()
    said = capsys.readouterr().err.splitlines()
    assert len(said) == 1
    assert "slot 1 " in said[0]
    assert said[0].endswith("BROWSER_TOKEN, cmd.exe")
    started.assert_not_called()


@pytest.mark.feature("master-login-renewal-clock")
def test_the_names_of_the_browsers_are_asked_for_the_due_slots_and_reach_the_process(
    started: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[list[str]] = []

    def fill(accounts: list[str], environ: MutableMapping[str, str]) -> None:
        asked.append(accounts)
        environ["BROWSER_TOKEN"] = "made-up-token"

    monkeypatch.setattr(master_login_browser, "fill", fill)
    _stored(1, 20)
    _stored(2, 1)
    assert login_clock.start()
    assert asked == [["n2atexample_com"]]
    assert started.call_args.kwargs["env"]["BROWSER_TOKEN"] == "made-up-token"
    assert "made-up-token" not in str(started.call_args.args)


@pytest.mark.feature("master-login-renewal-clock")
def test_the_hourly_check_warns_first_then_starts_the_clock_and_calls_no_login_service(
    started: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    asked = Mock()
    monkeypatch.setattr(native_login, "check", asked)
    monkeypatch.setattr(native_login, "answered", asked)
    monkeypatch.setattr(renewal, "renew", asked)
    monkeypatch.setattr(login, "_locked", asked)
    monkeypatch.setattr(login_schedule.store, "connect", lambda environ=None: SimpleNamespace(slugs=list, redis=None))
    monkeypatch.setattr(login_expiry, "warn_ahead", lambda slugs: order.append("warned"))
    started.side_effect = lambda *args, **kwargs: order.append("started")
    _stored(2, 1)
    assert login_schedule.main() == 0
    assert order == ["warned", "started"]
    asked.assert_not_called()


@pytest.mark.feature("master-login-renewal-clock")
def test_the_started_process_renews_one_slot_and_only_where_its_browser_is(renewed: list[int], held: set[str]) -> None:
    for number in (1, 2, 3):
        _stored(number, number)
    held.discard("n1atexample_com")
    assert login_clock.main() == 0
    assert renewed == [2]


@pytest.mark.feature("master-login-renewal-clock")
def test_a_second_process_ends_while_one_renews(monkeypatch: pytest.MonkeyPatch) -> None:
    slots: list[int] = []
    inner: list[int] = []

    def renew(number: int, environ: Mapping[str, str], sign_in: renewal.SignIn) -> str:
        slots.append(number)
        if len(slots) == 1:
            inner.append(login_clock.main())
        return "signed in again"

    _stored(1, 1)
    _stored(2, 2)
    monkeypatch.setattr(renewal, "renew", renew)
    assert login_clock.main() == 0
    assert (slots, inner) == ([1], [0])


@pytest.mark.feature("login-machine-chosen")
def test_the_clock_starts_nothing_while_another_machine_renews(
    renewed: list[int], capsys: pytest.CaptureFixture[str]
) -> None:
    _stored(1, 1)
    with login_clock.state.alone():
        assert login_clock.main() == 0
    assert renewed == []
    assert "another machine" in capsys.readouterr().err
    assert not login_clock.state.blocked(1)
    assert login_clock.main() == 0
    assert renewed == [1]


@pytest.mark.feature("master-login-renewal-clock")
def test_a_login_another_machine_renewed_is_taken_and_not_signed_in_again(
    renewed: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    def sync(environ: Mapping[str, str], number: int) -> str:
        _stored(number, 28)
        return login.TAKE

    _stored(2, 1)
    monkeypatch.setattr(login, "sync", sync)
    assert login_clock.main() == 0
    assert renewed == []


@pytest.mark.feature("master-login-renewal-clock")
def test_a_store_that_never_settles_ends_the_process_without_a_sign_in(
    renewed: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = Mock(return_value=login.TAKE)
    _stored(2, 1)
    monkeypatch.setattr(login, "sync", asked)
    assert login_clock.main() == 0
    assert asked.call_count == len(login.numbers())
    assert renewed == []


@pytest.mark.feature("master-login-renewal-clock")
def test_a_renewal_that_fails_ends_the_process_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def renew(number: int, environ: Mapping[str, str], sign_in: renewal.SignIn) -> str:
        raise login.LoginRefused(CAPTCHA)

    _stored(2, 1)
    monkeypatch.setattr(renewal, "renew", renew)
    assert login_clock.main() == 1
    assert f"slot 2 is unchanged: {CAPTCHA}" in capsys.readouterr().err


@pytest.mark.feature("master-login-renewal-clock")
def test_a_row_shows_the_end_and_the_last_try_of_a_slot_and_nothing_where_none_is_known() -> None:
    _stored(2, 1)
    _stored(3, None)
    _tried(2, 1, CAPTCHA)
    assert login_clock.shown(2, {}) == {
        "ends": int((NOW + DAY_S) * 1000),
        "tried": int((NOW - HOUR_S) * 1000),
        "result": CAPTCHA,
    }
    assert login_clock.shown(3, {}) == {}
    assert login_clock.shown(4, {}) == {}


@pytest.mark.feature("master-login-clock-waits-in-use")
def test_a_row_shows_the_sessions_that_read_a_slot_and_until_when_its_renewal_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored(1, 7)
    _stored(2, 20)
    _read_by_sessions(monkeypatch, 1, 2)
    waits = int((_at("02:21") + DAY_S) * 1000)
    assert login_clock.shown(1, {1: 3, 2: 0}) == {"ends": int((NOW + 7 * DAY_S) * 1000), "sessions": 3, "waits": waits}
    assert login_clock.shown(2, {1: 3, 2: 0}) == {"ends": int((NOW + 20 * DAY_S) * 1000), "sessions": 0}


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_a_free_slot_keeps_its_seven_day_renewal_boundary() -> None:
    _stored(2, 7)
    assert login_clock.due(NOW) == [2]
    _stored(2, 7.01)
    assert login_clock.due(NOW) == []


@pytest.mark.feature("login-clock-leaves-used-slots")
@pytest.mark.parametrize("kind", ["master", "slave"])
@pytest.mark.parametrize("days", [7, 1, -1])
def test_a_protected_holder_blocks_the_clock_even_after_expiry(
    monkeypatch: pytest.MonkeyPatch, kind: str, days: float
) -> None:
    from scripts.swarm import naming

    _stored(2, days)
    name = naming.build(kind, "323133", 31764)
    monkeypatch.setattr(login, "holders", lambda folder: {name: 123})
    assert login_clock.due(_at("02:21")) == []


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_a_hand_sign_in_cannot_unlock_another_occupied_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    _stored(2, 7)
    _tried(1, 24, renewal.SIGNED_IN)
    _read_by_sessions(monkeypatch, 2)
    assert login_clock.due(_at("02:21")) == []


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_slot_one_can_establish_clock_proof_during_a_quiet_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    at = _at("02:21")
    _stored(1, 7 + (at - NOW) / DAY_S)
    _read_by_sessions(monkeypatch, 1)
    assert login_clock.due(at) == [1]


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_a_stopped_clock_try_stays_blocked_until_master_clearance(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import login_clock_state

    def stopped(number: int, environ: Mapping[str, str], sign_in: renewal.SignIn) -> str:
        raise login.LoginRefused(CAPTCHA)

    _stored(2, 1)
    monkeypatch.setattr(renewal, "renew", stopped)
    assert login_clock.main() == 1
    assert login_clock.due(NOW + 7 * HOUR_S) == []
    login_clock_state.clear(2, "master")
    assert login_clock.due(NOW + 7 * HOUR_S) == [2]


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_a_protected_slot_shows_why_and_when_it_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import login_clock_holders as holders

    _stored(2, 1)
    observed = holders.Snapshot({2: "master on remote"}, {}, ("swarm",))
    monkeypatch.setattr(holders, "snapshot", lambda: observed)
    shown = login_clock.shown(2, {})
    assert shown["ends"] == int((NOW + DAY_S) * 1000)
    assert shown["protected"] == "master on remote"
    assert "waits" not in shown


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_the_front_door_gets_one_move_notice_for_a_protected_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.routing import login_clock_holders as holders
    from scripts.routing import login_expiry

    _stored(2, 6)
    observed = holders.Snapshot({2: "master on remote"}, {}, ("swarm",))
    monkeypatch.setattr(holders, "snapshot", lambda: observed)
    sent: list[str] = []

    def deliver(slug: str, item: str, ref: str, text: str, what: str) -> bool:
        sent.append(text)
        return True

    monkeypatch.setattr(login_expiry, "_deliver", deliver)
    assert not login_clock.start()
    assert not login_clock.start()
    assert len(sent) == 1
    assert "move" in sent[0].lower()
    assert "202" in sent[0]


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_the_clock_rechecks_holders_after_sync_before_any_sign_in(
    monkeypatch: pytest.MonkeyPatch, renewed: list[int]
) -> None:
    from scripts.routing import login_clock_holders as holders

    _stored(2, 1)
    monkeypatch.setattr(login_clock, "_settled", lambda environ: 2)
    monkeypatch.setattr(holders, "snapshot", lambda: holders.Snapshot({2: "slave on remote"}, {}, ()))
    assert login_clock.main() == 0
    assert renewed == []

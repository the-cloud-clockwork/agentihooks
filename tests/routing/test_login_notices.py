"""Who is told, once, that only the operator signs a master login in again, and that the last login runs out. The logins
are made up files, the store is held in memory and the mail sender is a stand in: nothing here reaches a person."""

import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import claude_login, master_login_browser, master_login_chain, master_logins, openbao_kv, operator_env
from scripts import master_claude_login as login
from scripts import master_login_renewal as renewal
from scripts.inbox.store import InboxError, InboxStore
from scripts.routing import login_clock, login_expiry, login_notices, login_schedule
from scripts.swarm import expert_lineage, operator_email, progress_email, store
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

NOW = 1_798_200_000.0
HOUR_S = 3600
DAY_S = 24 * HOUR_S
SLUG = "sw"
FRONT, SECOND = "master@sw", "master-2@sw"
COMMAND = "agentihooks claude login --master --renew --slot"
SUBJECT = "Master did not start without a claude.ai login"
NONE_LEFT = "No master claude.ai login that answers is left"
SIGNED_OUT = "the browser authorization ended in signed_out"
CAPTCHA = "the browser authorization ended in captcha"
WRONG_ACCOUNT = "the browser authorization ended in wrong_account"
FORBIDDEN = re.compile(r"needs you|blocked|waiting|\?|https?://|made-up", re.IGNORECASE)
MISSION = """# Mission: {title}

## The operator's words
None

## The problem
A made up problem.

## Evidence
A made up fact.

## What to deliver
1. A made up result and its check.

## How to report
To the front door.
"""


class Fleet:
    """The machines of a test, each with a home of its own, over one store, one clock and one mail sender."""

    def __init__(self, redis: Any, folder: Path, patch: pytest.MonkeyPatch) -> None:
        self.redis, self.folder, self.patch = redis, folder, patch
        self.now, self.used, self.mail = NOW, dict[str, float](), Mock(return_value="")
        self.move("workstation")

    def move(self, machine: str) -> None:
        home = self.folder / machine
        home.mkdir(exist_ok=True)
        self.patch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", home)
        self.patch.setattr(login, "machine", lambda: machine)

    def stored(self, number: int, days: float = 20, access: str = "made-up-access") -> None:
        target = login.home(number)
        target.mkdir(parents=True, exist_ok=True)
        ends = int((NOW + days * DAY_S) * 1000)
        grant = {**({"accessToken": access} if access else {}), "expiresAt": 1, "refreshTokenExpiresAt": ends}
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
        (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": f"n{number}@example.com"}}))

    def tried(self, number: int, result: str, **more: object) -> None:
        path = Path(login.hooks_config.AGENTIHOOKS_HOME) / renewal.TRIES
        kept = json.loads(path.read_text()) if path.exists() else {}
        entry = {"at": self.now, "account": account(number), "result": result, **more}
        path.write_text(json.dumps({**kept, str(number): entry}))

    def current(self, number: int) -> None:
        login.keep_current({"slot": number, "account": account(number)})

    def later(self, hours: float = 1) -> None:
        self.now += hours * HOUR_S

    def items(self, seat: str = FRONT) -> list[str]:
        return [item.text for item in InboxStore(self.redis).inbox(seat)]

    def mails(self) -> list[str]:
        return [call.args[1] for call in self.mail.call_args_list]

    def line(self, since: float | None = NOW - 4 * HOUR_S) -> str:
        return login_notices.line(RedisStore(self.redis), since, self.now)


def account(number: int) -> str:
    return f"n{number}atexample_com"


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fleet:
    redis = StoreDouble()
    swarm = RedisStore(redis)
    swarm.create(SwarmConfig(SLUG, "/dev/repo", 2, 1))
    seat(swarm, FRONT, "sw-master-1")
    found = Fleet(redis, tmp_path, monkeypatch)
    monkeypatch.setattr(store, "connect", lambda environ=None: RedisStore(redis))
    monkeypatch.setattr(operator_email, "send", found.mail)
    monkeypatch.setattr(operator_env, "fill", lambda environ: [])
    monkeypatch.delenv(openbao_kv.URL_ENV, raising=False)
    monkeypatch.setattr(login_clock.time, "time", lambda: found.now)
    monkeypatch.setattr(master_logins, "usage", lambda name, now: (0.0, found.used.get(name, 0.0), found.now))
    return found


def seat(swarm: RedisStore, address: str, name: str, state: str = "working") -> None:
    swarm.put_agent(SLUG, AgentRecord(name, "master", "", pane_id="p", seat=address, state=state))
    swarm.seats.occupy(address, name, 1)


@pytest.mark.parametrize("result", [SIGNED_OUT, CAPTCHA, WRONG_ACCOUNT])
@pytest.mark.feature("master-login-stop-told")
def test_a_renewal_only_a_person_can_finish_is_told_once_with_the_one_command(fleet: Fleet, result: str) -> None:
    for number in (1, 2, 3):
        fleet.stored(number)
    fleet.used[account(2)] = 99.0
    fleet.tried(3, result)
    for _ in range(3):
        login_notices.check()
        fleet.later()
    [item] = fleet.items()
    assert f"slot 3 ({account(3)})" in item and f"{COMMAND} 3" in item
    assert "Other logins with room: 1." in item
    assert not FORBIDDEN.search(item)
    assert "@" not in item
    assert fleet.mails() == []


@pytest.mark.feature("master-login-stop-told")
def test_no_mail_goes_out_while_another_master_login_works(fleet: Fleet) -> None:
    fleet.stored(2)
    fleet.stored(3, access="")
    fleet.current(2)
    fleet.used[account(2)] = 19.0
    fleet.tried(3, CAPTCHA)
    for _ in range(3):
        login_notices.check()
        fleet.later()
    assert len(fleet.items()) == 1
    assert fleet.mails() == []


@pytest.mark.feature("master-login-stop-told")
def test_one_mail_goes_out_once_no_master_login_works_any_more(fleet: Fleet) -> None:
    fleet.stored(2)
    fleet.stored(3, access="")
    login.note(login.root(3), login.home(3), "login")
    fleet.later(19)
    fleet.tried(3, CAPTCHA)
    login_notices.check()
    assert fleet.mails() == []
    fleet.stored(2, access="")
    for _ in range(3):
        login_notices.check()
        fleet.later()
    [mail] = fleet.mails()
    assert fleet.mail.call_args.args[0] == NONE_LEFT
    assert mail.startswith(
        f"Master login slot 3 ({account(3)}) was refused. It was last signed in on 2026-12-25 12:00 UTC, and that sign "
        "in had not run out: it ends 2027-01-14 12:00 UTC."
    )
    assert f"{COMMAND} 3" in mail and f"{COMMAND} 2" not in mail
    assert not FORBIDDEN.search(mail) and "@" not in mail
    fleet.stored(3, days=28)
    login_notices.check()
    fleet.stored(3, days=28, access="")
    fleet.tried(3, CAPTCHA)
    login_notices.check()
    assert len(fleet.mails()) == 2


@pytest.mark.feature("master-login-stop-told")
def test_a_working_login_on_a_machine_that_is_off_holds_the_mail_back_until_its_end(fleet: Fleet) -> None:
    fleet.stored(2, days=2)
    login_notices.check()
    fleet.move("other")
    fleet.stored(3, access="")
    fleet.later(5)
    fleet.tried(3, CAPTCHA)
    login_notices.check()
    assert (len(fleet.mails()), len(fleet.items())) == (0, 1)
    fleet.later(48)
    login_notices.check()
    assert len(fleet.mails()) == 1


@pytest.mark.feature("master-login-stop-told")
def test_the_mail_never_says_a_login_past_its_date_had_not_run_out(fleet: Fleet) -> None:
    fleet.stored(3, days=1)
    fleet.tried(3, SIGNED_OUT)
    login_notices.check()
    assert fleet.mails() == []
    fleet.later(25)
    login_notices.check()
    [mail] = fleet.mails()
    assert mail.startswith(
        f"Master login slot 3 ({account(3)}) ran out on 2026-12-26 12:00 UTC. It was last signed in at an unknown time."
    )
    assert "had not run out" not in mail


@pytest.mark.feature("master-login-stop-told")
def test_a_login_stored_without_an_end_gets_no_date_in_the_mail(fleet: Fleet) -> None:
    fleet.stored(3, access="")
    kept = login.home(3) / login.CREDENTIALS
    grant = json.loads(kept.read_text())[login.GRANT]
    del grant["refreshTokenExpiresAt"]
    kept.write_text(json.dumps({login.GRANT: grant}))
    fleet.tried(3, SIGNED_OUT)
    login_notices.check()
    [mail] = fleet.mails()
    assert "It was last signed in at an unknown time, and its end was never stored." in mail
    assert "had not run out" not in mail


@pytest.mark.feature("master-login-stop-told")
def test_the_mail_names_the_stopped_login_with_room_and_none_goes_out_with_no_stopped_one(fleet: Fleet) -> None:
    for number in (2, 3):
        fleet.stored(number, access="")
    login_notices.check()
    assert fleet.mails() == []
    fleet.used[account(2)] = 99.0
    for number in (2, 3):
        fleet.tried(number, SIGNED_OUT)
    login_notices.check()
    [mail] = fleet.mails()
    assert f"{COMMAND} 3" in mail and f"{COMMAND} 2" not in mail


@pytest.mark.parametrize(
    "result", ["signed in again", renewal.STARTED, "the browser authorization ended in timeout", "NONE"]
)
@pytest.mark.feature("master-login-stop-told")
def test_nobody_is_told_while_a_renewal_works_or_can_still_work(fleet: Fleet, result: str) -> None:
    fleet.stored(3)
    if result != "NONE":
        fleet.tried(3, result)
    login_notices.check()
    assert (fleet.mails(), fleet.items()) == ([], [])


@pytest.mark.parametrize("result", [SIGNED_OUT, CAPTCHA, WRONG_ACCOUNT])
@pytest.mark.feature("master-login-stop-told")
def test_a_later_try_hides_no_stop_and_a_new_sign_in_ends_it(fleet: Fleet, result: str) -> None:
    fleet.stored(3)
    fleet.tried(3, result)
    login_notices.check()
    fleet.later(6)
    fleet.tried(3, "the browser authorization ended in timeout")
    login_notices.check()
    assert "1 stopped" in fleet.line()
    assert (len(fleet.mails()), len(fleet.items())) == (0, 1)
    fleet.stored(3, days=28)
    login_notices.check()
    assert "1 good" in fleet.line() and "0 stopped" in fleet.line()
    fleet.later(6)
    fleet.tried(3, result)
    login_notices.check()
    assert (len(fleet.mails()), len(fleet.items())) == (0, 2)


@pytest.mark.feature("master-login-stop-told")
def test_a_login_another_machine_signed_in_is_stopped_nowhere(fleet: Fleet) -> None:
    fleet.stored(3)
    fleet.tried(3, SIGNED_OUT)
    login_notices.check()
    fleet.move("other")
    fleet.stored(3, days=28)
    login_notices.check()
    assert "0 stopped" in fleet.line()
    fleet.move("workstation")
    fleet.stored(3, days=28)
    login_notices.check()
    assert "0 stopped" in fleet.line() and (len(fleet.mails()), len(fleet.items())) == (0, 1)


@pytest.mark.feature("master-login-stop-told")
def test_a_mail_that_was_refused_goes_out_at_the_next_check(fleet: Fleet, capsys: pytest.CaptureFixture[str]) -> None:
    fleet.mail.side_effect = ["email failed: offline", "", ""]
    fleet.stored(3, access="")
    fleet.tried(3, SIGNED_OUT)
    for _ in range(3):
        login_notices.check()
    assert fleet.mail.call_count == 2
    assert len(fleet.items()) == 1
    assert "offline" in capsys.readouterr().err


@pytest.mark.feature("master-login-stop-told")
def test_a_mail_that_broke_off_goes_out_at_the_next_check(fleet: Fleet) -> None:
    fleet.mail.side_effect = [RuntimeError("the gateway went away"), "", ""]
    fleet.stored(3, access="")
    fleet.tried(3, SIGNED_OUT)
    with pytest.raises(RuntimeError, match="went away"):
        login_notices.check()
    login_notices.check()
    login_notices.check()
    assert fleet.mail.call_count == 2
    assert len(fleet.items()) == 1


@pytest.mark.feature("master-login-stop-told")
def test_an_item_that_was_not_taken_is_sent_at_the_next_check(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    real = InboxStore.send
    monkeypatch.setattr(InboxStore, "send", Mock(side_effect=InboxError("offline")))
    fleet.stored(3, access="")
    fleet.tried(3, SIGNED_OUT)
    login_notices.check()
    monkeypatch.setattr(InboxStore, "send", real)
    login_notices.check()
    assert len(fleet.items()) == len(fleet.mails()) == 1


@pytest.mark.feature("master-login-stop-told")
def test_the_front_door_is_told_and_master_two_only_while_that_seat_is_empty(fleet: Fleet) -> None:
    swarm = RedisStore(fleet.redis)
    seat(swarm, SECOND, "sw-master-2")
    fleet.stored(3)
    fleet.tried(3, SIGNED_OUT)
    login_notices.check()
    assert fleet.items(SECOND) == []
    seat(swarm, FRONT, "sw-master-1", "finished")
    fleet.stored(2)
    fleet.tried(2, CAPTCHA)
    login_notices.check()
    assert sum("slot 2" in text for text in fleet.items(SECOND)) == 1
    assert fleet.mails() == []


@pytest.mark.feature("master-login-stop-told")
def test_a_running_expert_is_told_only_when_its_mission_is_the_logins(fleet: Fleet) -> None:
    swarm = RedisStore(fleet.redis)
    titles = ("The hives come back by themselves", "The claude ai logins never expire unseen")
    hives, logins = (
        expert_lineage.start(swarm, SLUG, MISSION.format(title=title), "operator", "xhigh", "sw-master-1", 1)
        for title in titles
    )
    fleet.stored(3)
    fleet.tried(3, SIGNED_OUT)
    login_notices.check()
    assert (len(fleet.items(hives.seat)), len(fleet.items(logins.seat))) == (0, 1)


def _burn(fleet: Fleet, number: int, start: float, each_hour: float, hours: int = 6) -> None:
    for hour in range(hours + 1):
        fleet.used[account(number)] = start + hour * each_hour
        login_notices.check()
        fleet.later()


@pytest.mark.feature("master-login-stop-told")
def test_the_last_login_with_less_than_a_day_of_room_is_told_once_as_critical(fleet: Fleet) -> None:
    fleet.stored(1)
    fleet.stored(2)
    fleet.current(1)
    fleet.used[account(2)] = 99.0
    _burn(fleet, 1, start=60, each_hour=2, hours=9)
    [item] = fleet.items()
    assert item.startswith("Critical: master login slot 1") and "no other login has room" in item
    assert "about 16 hours of room" in item
    assert not FORBIDDEN.search(item)
    assert fleet.mails() == []


@pytest.mark.feature("master-login-stop-told")
def test_a_critical_notice_names_the_stopped_login_that_would_help(fleet: Fleet) -> None:
    fleet.stored(1)
    fleet.stored(3, access="")
    fleet.current(1)
    fleet.tried(3, SIGNED_OUT)
    fleet.used[account(1)] = 99.0
    login_notices.check()
    critical = next(item for item in fleet.items() if item.startswith("Critical"))
    assert "has no room left" in critical and f"{COMMAND} 3" in critical
    assert fleet.mails() == []


@pytest.mark.parametrize(("spare", "each_hour"), [(10.0, 3.0), (99.0, 1.0), (99.0, 0.0)])
@pytest.mark.feature("master-login-stop-told")
def test_no_critical_notice_with_a_spare_login_or_a_day_of_room(fleet: Fleet, spare: float, each_hour: float) -> None:
    fleet.stored(1)
    fleet.stored(2)
    fleet.current(1)
    fleet.used[account(2)] = spare
    _burn(fleet, 1, start=40, each_hour=each_hour)
    assert (fleet.mails(), fleet.items()) == ([], [])


@pytest.mark.feature("master-login-stop-told")
def test_a_spare_login_on_another_machine_counts(fleet: Fleet) -> None:
    fleet.stored(2)
    login_notices.check()
    fleet.move("other")
    fleet.stored(1)
    fleet.current(1)
    fleet.used[account(1)] = 99.0
    login_notices.check()
    assert fleet.items() == []
    fleet.later(4)
    login_notices.check()
    assert len(fleet.items()) == 1


@pytest.mark.feature("master-login-stop-told")
def test_a_critical_episode_ends_with_a_login_that_has_room_and_the_next_one_is_told(fleet: Fleet) -> None:
    fleet.stored(1)
    fleet.stored(2)
    fleet.current(1)
    for spare in (99.0, 99.0, 10.0, 99.0, 99.0):
        fleet.used = {account(1): 99.0, account(2): spare}
        login_notices.check()
        fleet.later()
    assert (len(fleet.mails()), len(fleet.items())) == (0, 2)


@pytest.mark.feature("master-login-stop-told")
def test_two_machines_that_see_the_same_send_one_mail(fleet: Fleet) -> None:
    for machine in ("workstation", "other"):
        fleet.move(machine)
        fleet.stored(3, access="")
        fleet.tried(3, SIGNED_OUT)
        login_notices.check()
    assert len(fleet.mails()) == len(fleet.items()) == 1


@pytest.mark.feature("master-login-stop-told")
def test_a_store_that_is_silent_fails_no_check_and_no_mail_is_lost(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fleet.stored(3, access="")
    fleet.tried(3, SIGNED_OUT)
    working = store.connect
    monkeypatch.setattr(store, "connect", Mock(side_effect=store.Unreachable("silent")))
    login_notices.check()
    assert "silent" in capsys.readouterr().err and fleet.mails() == []
    monkeypatch.setattr(store, "connect", working)
    login_notices.check()
    assert len(fleet.mails()) == 1


@pytest.mark.feature("master-login-stop-told")
def test_a_hive_member_leaves_the_telling_to_the_others(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.hive.scope.member", lambda environ=None: "hive-1")
    fleet.stored(3, access="")
    fleet.tried(3, SIGNED_OUT)
    login_notices.check()
    assert (fleet.mails(), fleet.items()) == ([], [])


@pytest.mark.feature("master-login-stop-told")
def test_the_count_line_stands_when_all_are_good_and_names_each_stopped_login(fleet: Fleet) -> None:
    assert "no machine" in fleet.line()
    for number in (1, 2, 3):
        fleet.stored(number)
    login_notices.check()
    assert fleet.line().startswith(
        "Master logins: 3 good, 0 signed in again by themselves since the last mail, 0 stopped"
    )
    for number in (1, 2, 3):
        assert f"slot {number} good" in fleet.line()
    fleet.tried(1, "signed in again")
    fleet.tried(2, "signed in again", hand=True)
    fleet.tried(3, SIGNED_OUT)
    login_notices.check()
    said = fleet.line()
    assert "2 good, 1 signed in again" in said and "1 stopped" in said
    assert "slot 1 good" in said and "slot 2 good" in said and "slot 3 off" in said
    assert "agentihooks" not in said and "sign in:" not in said.lower()
    assert "0 signed in again" in fleet.line(since=NOW + 1)
    assert not FORBIDDEN.search(said)


@pytest.mark.feature("master-login-stop-told")
def test_the_progress_mail_command_prints_the_line(fleet: Fleet, capsys: pytest.CaptureFixture[str]) -> None:
    fleet.stored(1)
    login_notices.check()
    assert progress_email.main(["logins", "repo"]) == 0
    assert capsys.readouterr().out.startswith("Master logins: 1 good")


@pytest.mark.parametrize(("result", "told"), [(SIGNED_OUT, 1), (CAPTCHA, 1), (WRONG_ACCOUNT, 1), ("NONE", 0)])
@pytest.mark.feature("master-login-stop-told")
def test_the_clock_tells_at_the_end_of_its_own_renewal(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, result: str, told: int
) -> None:
    def renew(number: int, environ: Mapping[str, str], sign_in: renewal.SignIn) -> str:
        fleet.tried(number, "signed in again" if result == "NONE" else result)
        if result == "NONE":
            return "signed in again"
        raise login.LoginRefused(result)

    monkeypatch.setattr(renewal, "renew", renew)
    monkeypatch.setattr(master_login_browser, "held", lambda account, environ: True)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    fleet.stored(3, days=2)
    assert login_clock.main() == told
    assert (len(fleet.mails()), len(fleet.items())) == (0, told)


@pytest.mark.parametrize("result", [CAPTCHA, WRONG_ACCOUNT])
@pytest.mark.feature("master-login-stop-told")
def test_a_renewal_an_agent_asked_for_is_told_as_well(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, result: str
) -> None:
    def renew(number: int, environ: Mapping[str, str], sign_in: renewal.SignIn) -> str:
        fleet.tried(number, result)
        raise login.LoginRefused(result)

    monkeypatch.setattr(renewal, "renew", renew)
    fleet.stored(3, access="")
    assert claude_login.renewing(3, {}, Mock(tty=lambda: False)) == 1
    assert len(fleet.mails()) == len(fleet.items()) == 1


@pytest.mark.feature("master-login-stop-told")
def test_the_hourly_check_starts_the_clock_first_and_then_tells(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []

    def called(name: str) -> Callable[..., None]:
        return lambda *args: order.append(name)

    monkeypatch.setattr(login_expiry, "warn_ahead", called("warned"))
    monkeypatch.setattr(login_clock, "start", called("started"))
    monkeypatch.setattr(login_notices, "check", called("told"))
    assert login_schedule.main() == 0
    assert order == ["warned", "started", "told"]


@pytest.mark.feature("master-login-stop-told")
def test_both_notices_use_the_login_mail_that_exists() -> None:
    assert getattr(master_login_chain, "SUBJECT", "") == SUBJECT
    assert getattr(login_notices, "SUBJECT", "") == NONE_LEFT

import json
import os
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks import hook_manager
from hooks.lifecycle import codex_refresh_kick, login_warning_kick, start_kicks
from scripts import master_claude_login as login
from scripts import master_login_renewal as renewal
from scripts.inbox import store
from scripts.routing import login_expiry, native_login
from scripts.swarm import operator_email

DAY_MS = 24 * 3600 * 1000
ACCOUNT = "operatoratexample_com"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, Mock]:
    Path(login.hooks_config.AGENTIHOOKS_HOME).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "master@a1b2c3-1")
    inbox, mail = Mock(), Mock(return_value="")
    monkeypatch.setattr(store, "connect", Mock(return_value=inbox))
    monkeypatch.setattr(operator_email, "send", mail)
    return inbox.send, mail


def _stored(number: int, days: float | None) -> int | None:
    target = login.home(number)
    target.mkdir(parents=True, exist_ok=True)
    expires = None if days is None else int(time.time() * 1000 + days * DAY_MS)
    grant = {"accessToken": "synthetic-access", "expiresAt": 1}
    dated = grant if expires is None else {**grant, "refreshTokenExpiresAt": expires}
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: dated}))
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": "operator@example.com"}}))
    return expires


@pytest.mark.feature("master-login-expiry-warning")
@pytest.mark.parametrize(("days", "word"), [(2.9, "ends at"), (-1, "ended at")])
def test_a_login_ending_within_three_days_warns_the_master_seat_once_and_mails_nobody(
    sent: tuple[Mock, Mock], days: float, word: str
) -> None:
    item, mail = sent
    _stored(2, days)
    _stored(3, 10)
    login_expiry.warn_ahead()
    login_expiry.warn_ahead()
    item.assert_called_once()
    mail.assert_not_called()
    sender, address, text = item.call_args.args
    assert (sender, address) == ("swarm", "master@proof")
    assert item.call_args.kwargs["ref"].startswith("inbox-escalation:")
    assert f"slot 2 ({ACCOUNT})" in text and word in text
    assert "--master --slot 2" in text and "Other stored logins: slot 3." in text
    assert "synthetic" not in text


@pytest.mark.feature("master-login-expiry-warning")
def test_a_new_sign_in_that_ends_soon_warns_again(sent: tuple[Mock, Mock]) -> None:
    item, _ = sent
    _stored(2, 1)
    login_expiry.warn_ahead()
    _stored(2, 2)
    login_expiry.warn_ahead()
    assert item.call_count == 2
    assert len({sending.kwargs["item_id"] for sending in item.call_args_list}) == 2


@pytest.mark.feature("master-login-renewal-clock")
@pytest.mark.parametrize(
    ("outcome", "person"),
    [("captcha", True), ("signed_out", True), ("timeout", False), ("browser_not_reachable", False)],
)
def test_the_warning_gives_the_reason_of_the_last_try_and_says_when_a_person_is_needed(
    sent: tuple[Mock, Mock], outcome: str, person: bool
) -> None:
    _stored(2, 2)
    entry = {"at": 1_798_200_000.0, "account": ACCOUNT, "result": f"the browser authorization ended in {outcome}"}
    (Path(login.hooks_config.AGENTIHOOKS_HOME) / renewal.TRIES).write_text(json.dumps({"2": entry}))
    login_expiry.warn_ahead()
    text = sent[0].call_args.args[2]
    assert f"last try 2026-12-25 12:00 UTC: the browser authorization ended in {outcome}." in text
    assert ("This needs a person" in text) is person
    assert "--master --slot 2 --renew" in text


@pytest.mark.feature("master-login-renewal-clock")
def test_the_warning_says_that_no_renewal_was_tried(sent: tuple[Mock, Mock]) -> None:
    _stored(2, 2)
    login_expiry.warn_ahead()
    text = sent[0].call_args.args[2]
    assert "no renewal tried" in text and "needs a person" not in text


@pytest.mark.feature("master-login-expiry-warning")
def test_a_login_nobody_renewed_is_raised_again_once_it_has_ended(
    sent: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    item, _ = sent
    expires = _stored(2, 1)
    assert expires is not None
    login_expiry.warn_ahead()
    monkeypatch.setattr(login_expiry.time, "time", lambda: expires / 1000 + 1)
    login_expiry.warn_ahead()
    login_expiry.warn_ahead()
    first, second = item.call_args_list
    assert "ends at" in first.args[2] and "ended at" in second.args[2]
    assert first.kwargs["item_id"] != second.kwargs["item_id"]
    assert first.kwargs["ref"] != second.kwargs["ref"]


@pytest.mark.feature("master-login-expiry-warning")
def test_each_named_swarm_is_warned_and_only_the_one_not_reached_is_tried_again(
    sent: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM")
    item, _ = sent
    item.side_effect = [store.InboxError("offline"), None, None]
    _stored(2, 1)
    for _ in range(3):
        login_expiry.warn_ahead(["one", "two"])
    assert [sending.args[1] for sending in item.call_args_list] == ["master@one", "master@two", "master@one"]
    assert len({sending.kwargs["item_id"] for sending in item.call_args_list}) == 2


@pytest.mark.feature("master-login-expiry-warning")
@pytest.mark.parametrize("older", ['{"key": "KEY", "item": true, "mail": true}', "[]", "{"])
def test_an_older_or_broken_record_does_not_silence_the_master(sent: tuple[Mock, Mock], older: str) -> None:
    expires = _stored(2, 1)
    (login.root(2) / login_expiry.WARNING).write_text(older.replace("KEY", f"{ACCOUNT}:{expires}"))
    login_expiry.warn_ahead()
    sent[0].assert_called_once()


@pytest.mark.feature("master-login-expiry-warning")
def test_two_slots_of_one_account_that_end_together_are_each_announced(
    sent: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(login_expiry.time, "time", lambda: 1_798_200_000.0)
    _stored(2, 1)
    _stored(3, 1)
    login_expiry.warn_ahead()
    assert len({sending.kwargs["item_id"] for sending in sent[0].call_args_list}) == 2


@pytest.mark.feature("master-login-expiry-warning")
def test_each_check_records_the_slots_accounts_and_end_dates_and_no_credential(
    sent: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(login_expiry.time, "time", lambda: 1_798_200_000.0)
    _stored(2, 10)
    _stored(3, None)
    login_expiry.warn_ahead()
    written = (Path(login.hooks_config.AGENTIHOOKS_HOME) / login_expiry.CHECK).read_text()
    assert json.loads(written) == {
        "at": "2026-12-25 12:00 UTC",
        "logins": [
            {"slot": 2, "account": ACCOUNT, "ends": "2027-01-04 12:00 UTC"},
            {"slot": 3, "account": ACCOUNT, "ends": "unknown"},
        ],
    }
    assert "synthetic" not in written


@pytest.mark.feature("master-login-expiry-warning")
def test_an_undelivered_warning_is_tried_again(sent: tuple[Mock, Mock], capsys: pytest.CaptureFixture[str]) -> None:
    item, mail = sent
    item.side_effect = [store.InboxError("offline"), None]
    _stored(2, 1)
    for _ in range(3):
        login_expiry.warn_ahead()
    assert item.call_count == 2
    mail.assert_not_called()
    assert "not delivered to proof: offline" in capsys.readouterr().err


@pytest.mark.feature("master-login-expiry-warning")
def test_a_message_already_in_the_inbox_counts_as_delivered(sent: tuple[Mock, Mock]) -> None:
    item, _ = sent
    item.side_effect = store.DuplicateItem("sent before")
    _stored(2, 1)
    login_expiry.warn_ahead()
    login_expiry.warn_ahead()
    item.assert_called_once()


@pytest.mark.feature("master-login-expiry-warning")
def test_a_login_with_no_near_end_date_warns_nobody_and_the_check_calls_no_claude_and_locks_no_slot(
    sent: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    called = Mock()
    monkeypatch.setattr(native_login, "check", called)
    monkeypatch.setattr(native_login, "rejected", called)
    monkeypatch.setattr(login, "_locked", called)
    _stored(2, 10)
    _stored(3, None)
    _stored(4, 1)
    login_expiry.warn_ahead()
    called.assert_not_called()
    sent[0].assert_called_once()
    assert "slot 4 " in sent[0].call_args.args[2]


@pytest.mark.feature("master-login-expiry-warning")
def test_no_stored_login_warns_nobody(sent: tuple[Mock, Mock]) -> None:
    login_expiry.warn_ahead()
    sent[0].assert_not_called()
    sent[1].assert_not_called()


@pytest.mark.feature("master-login-expiry-warning")
def test_a_master_start_always_checks_and_a_stop_only_once_a_day(
    sent: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    fork = Mock()
    monkeypatch.setattr(login_warning_kick, "fork_and_call", fork)
    assert login_warning_kick.kick(start=False)
    assert not login_warning_kick.kick(start=False)
    assert login_warning_kick.kick(start=True)
    assert not login_warning_kick.kick(start=False)
    stamp = Path(login.hooks_config.AGENTIHOOKS_HOME) / login_warning_kick.STAMP
    old = time.time() - login_warning_kick.DAY_S
    os.utime(stamp, (old, old))
    assert login_warning_kick.kick(start=False)
    assert fork.call_count == 3
    assert fork.call_args.args == (login_expiry.warn_ahead,)


@pytest.mark.feature("master-login-expiry-warning")
@pytest.mark.parametrize(
    ("name", "value"), [("AGENTIHOOKS_SWARM", ""), ("AGENTIHOOKS_AGENT_NAME", "engineer@a1b2c3-1")]
)
def test_a_session_that_is_no_master_or_slave_of_a_swarm_checks_nothing(
    sent: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    fork = Mock()
    monkeypatch.setattr(login_warning_kick, "fork_and_call", fork)
    monkeypatch.setenv(name, value)
    assert not login_warning_kick.kick(start=True)
    fork.assert_not_called()


@pytest.mark.feature("master-login-expiry-warning")
def test_a_check_that_cannot_start_never_breaks_the_hook(
    sent: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(login_warning_kick, "fork_and_call", Mock(side_effect=OSError("no processes")))
    assert not login_warning_kick.kick(start=True)


@pytest.mark.feature("master-login-expiry-warning")
def test_a_session_start_kicks_the_codex_refresh_and_the_login_check(monkeypatch: pytest.MonkeyPatch) -> None:
    codex, check = Mock(), Mock()
    monkeypatch.setattr(codex_refresh_kick, "kick", codex)
    monkeypatch.setattr(login_warning_kick, "kick", check)
    start_kicks.kick()
    codex.assert_called_once_with()
    check.assert_called_once_with(start=True)


class Reached(BaseException):
    pass


@pytest.mark.feature("master-login-expiry-warning")
@pytest.mark.parametrize(("event", "start"), [("SessionStart", True), ("Stop", False)])
def test_the_session_start_and_stop_hooks_run_the_check(
    monkeypatch: pytest.MonkeyPatch, event: str, start: bool
) -> None:
    kick = Mock(side_effect=Reached)
    monkeypatch.setattr(login_warning_kick, "kick", kick)
    monkeypatch.setattr("hooks.lifecycle.guard.session_event", Mock())
    with pytest.raises(Reached):
        hook_manager.EVENT_HANDLERS[event]({"session_id": "login-warning", "source": "startup"})
    kick.assert_called_once_with(start=start)


@pytest.mark.feature("master-login-expiry-warning")
def test_a_stop_keeps_the_recovery_copy_of_the_login_even_when_the_check_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    copy = Mock()
    monkeypatch.setattr(login, "checkpoint", copy)
    monkeypatch.setattr(login_warning_kick, "kick", Mock(side_effect=ValueError("unforeseen")))
    with pytest.raises(ValueError, match="unforeseen"):
        login_warning_kick.stop()
    copy.assert_called_once_with(os.environ)


@pytest.mark.feature("master-login-expiry-warning")
def test_a_check_that_fails_in_any_way_leaves_the_session_start_going(monkeypatch: pytest.MonkeyPatch) -> None:
    kick = Mock(side_effect=ValueError("unforeseen"))
    monkeypatch.setattr(login_warning_kick, "kick", kick)
    monkeypatch.setattr("hooks.lifecycle.guard.session_event", Mock())
    monkeypatch.setattr(hook_manager, "_herdr_resume", Mock(side_effect=Reached))
    with pytest.raises(Reached):
        hook_manager.EVENT_HANDLERS["SessionStart"]({"session_id": "login-warning", "source": "startup"})
    kick.assert_called_once_with(start=True)

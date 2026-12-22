import fcntl
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks import hook_manager
from hooks.lifecycle import login_warning_kick
from scripts import master_claude_login as login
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


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> Mock:
    rejected = Mock(return_value=False)
    monkeypatch.setattr(native_login, "rejected", rejected)
    return rejected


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
@pytest.mark.parametrize(("days", "word"), [(2.9, "expires at"), (-1, "expired at")])
def test_a_login_ending_within_three_days_warns_the_slave_and_the_operator_once(
    sent: tuple[Mock, Mock], asked: Mock, days: float, word: str
) -> None:
    item, mail = sent
    _stored(2, days)
    _stored(3, 10)
    login_expiry.warn_ahead(False)
    login_expiry.warn_ahead(True)
    item.assert_called_once()
    mail.assert_called_once()
    sender, address, text = item.call_args.args
    assert (sender, address) == ("swarm", "slave@proof")
    assert f"slot 2 ({ACCOUNT})" in text and word in text
    assert "--master --slot 2" in text and "Other stored logins: slot 3." in text
    assert mail.call_args.args[1] == text
    assert "synthetic" not in text


@pytest.mark.feature("master-login-expiry-warning")
def test_a_new_sign_in_that_ends_soon_warns_again(sent: tuple[Mock, Mock], asked: Mock) -> None:
    item, mail = sent
    _stored(2, 1)
    login_expiry.warn_ahead(False)
    _stored(2, 2)
    login_expiry.warn_ahead(False)
    assert item.call_count == mail.call_count == 2
    assert len({sending.kwargs["item_id"] for sending in item.call_args_list}) == 2


@pytest.mark.feature("master-login-expiry-warning")
@pytest.mark.parametrize("days", [10, None])
def test_a_refused_refresh_warns_once_and_the_login_is_tried_last(
    sent: tuple[Mock, Mock], asked: Mock, days: float | None
) -> None:
    item, mail = sent
    asked.return_value = True
    _stored(2, days)
    login_expiry.warn_ahead(False)
    asked.assert_not_called()
    login_expiry.warn_ahead(True)
    login_expiry.warn_ahead(True)
    asked.assert_called_once()
    item.assert_called_once()
    mail.assert_called_once()
    assert "no longer refreshes" in item.call_args.args[2]
    assert login.failed(2)


@pytest.mark.feature("master-login-expiry-warning")
def test_a_login_that_failed_a_launch_is_asked_at_the_next_start(sent: tuple[Mock, Mock], asked: Mock) -> None:
    asked.return_value = True
    _stored(2, 10)
    login.mark_failed(2)
    login_expiry.warn_ahead(False)
    sent[0].assert_called_once()


@pytest.mark.feature("master-login-expiry-warning")
def test_a_daily_check_refreshes_a_free_login_and_leaves_a_held_one_to_its_master(
    sent: tuple[Mock, Mock], asked: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept: list[str] = []

    def keep(environ: dict[str, str]) -> bool:
        kept.append(environ["CLAUDE_CONFIG_DIR"])
        return True

    monkeypatch.setattr(login, "checkpoint", keep)
    _stored(2, 10)
    _stored(3, 10)
    (login.root(3) / login.OWNER).write_text(json.dumps({"holders": {"master@a1b2c3-1": os.getpid()}, "epoch": 1}))
    login_expiry.warn_ahead(True)
    asked.assert_called_once()
    assert kept == [str(login.home(2))]
    sent[0].assert_not_called()
    sent[1].assert_not_called()


@pytest.mark.feature("master-login-expiry-warning")
def test_the_refresh_call_leaves_every_slot_unlocked_and_shares_its_home_with_a_launch(
    sent: tuple[Mock, Mock], asked: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    launched = {"master@a1b2c3-2": os.getppid()}
    monkeypatch.setenv(login.SLOT_ENV, "2")
    _stored(2, 10)

    def hanging(environ: dict[str, str], account: str) -> bool:
        with (login.root(2) / login.LOCK).open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        login.prune_all()
        assert login.holders(login.root(2)) == {login.CHECK: os.getpid()}
        login.claim(*next(iter(launched.items())))
        return False

    asked.side_effect = hanging
    login_expiry.warn_ahead(True)
    asked.assert_called_once()
    assert login.holders(login.root(2)) == launched


@pytest.mark.feature("master-login-expiry-warning")
@pytest.mark.parametrize("later", [{"epoch": "9", "generation": "1"}, {"epoch": "0", "generation": "2"}])
@pytest.mark.parametrize("days", [1, 10])
def test_a_login_another_computer_uses_is_neither_asked_nor_announced(
    sent: tuple[Mock, Mock], asked: Mock, monkeypatch: pytest.MonkeyPatch, later: dict[str, str], days: float
) -> None:
    monkeypatch.setattr(login.openbao_kv, "from_env", Mock(return_value="bao"))
    monkeypatch.setattr(login.openbao_kv, "read", Mock(return_value=(later, 1)))
    asked.return_value = True
    _stored(2, days)
    login_expiry.warn_ahead(True)
    asked.assert_not_called()
    sent[0].assert_not_called()
    sent[1].assert_not_called()


@pytest.mark.feature("master-login-expiry-warning")
def test_an_unreadable_record_keeps_the_date_warning_and_asks_nothing(
    sent: tuple[Mock, Mock], asked: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(login.openbao_kv, "from_env", Mock(return_value="bao"))
    monkeypatch.setattr(login.openbao_kv, "read", Mock(side_effect=login.openbao_kv.OpenBaoError("sealed")))
    _stored(2, 1)
    _stored(3, 10)
    login_expiry.warn_ahead(True)
    asked.assert_not_called()
    sent[0].assert_called_once()


@pytest.mark.feature("master-login-expiry-warning")
def test_a_refused_mail_and_an_undelivered_message_are_each_tried_again(
    sent: tuple[Mock, Mock], asked: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    item, mail = sent
    item.side_effect = [store.InboxError("offline"), None]
    mail.side_effect = ["relay down", ""]
    _stored(2, 1)
    for _ in range(3):
        login_expiry.warn_ahead(False)
    assert item.call_count == mail.call_count == 2
    shown = capsys.readouterr().err
    assert "not delivered: offline" in shown and "not mailed: relay down" in shown


@pytest.mark.feature("master-login-expiry-warning")
def test_a_message_already_in_the_inbox_counts_as_delivered(sent: tuple[Mock, Mock], asked: Mock) -> None:
    item, mail = sent
    item.side_effect = store.DuplicateItem("sent before")
    _stored(2, 1)
    login_expiry.warn_ahead(False)
    login_expiry.warn_ahead(False)
    item.assert_called_once()
    mail.assert_called_once()


@pytest.mark.feature("master-login-expiry-warning")
def test_no_stored_login_warns_nobody(sent: tuple[Mock, Mock], asked: Mock) -> None:
    login_expiry.warn_ahead(True)
    asked.assert_not_called()
    sent[0].assert_not_called()
    sent[1].assert_not_called()


@pytest.mark.feature("master-login-expiry-warning")
def test_a_master_start_always_checks_and_a_stop_only_once_a_day(
    sent: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[bool] = []

    def fork(work: Callable[[bool], None], refresh: bool, **options: object) -> None:
        assert work is login_expiry.warn_ahead
        started.append(refresh)

    monkeypatch.setattr(login_warning_kick, "fork_and_call", fork)
    assert login_warning_kick.kick(start=False)
    assert not login_warning_kick.kick(start=False)
    assert login_warning_kick.kick(start=True)
    stamp = Path(login.hooks_config.AGENTIHOOKS_HOME) / login_warning_kick.STAMP
    old = time.time() - login_warning_kick.DAY_S
    os.utime(stamp, (old, old))
    assert login_warning_kick.kick(start=False)
    assert started == [True, False, True]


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


class Reached(Exception):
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

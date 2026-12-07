import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts.inbox import store
from scripts.routing import native_login


@pytest.mark.feature("master-login-expiry-alert")
@pytest.mark.parametrize("number", range(1, login.MAX_SLOTS + 1))
def test_an_expired_master_slot_notifies_its_master(monkeypatch: pytest.MonkeyPatch, number: int) -> None:
    inbox = Mock()
    monkeypatch.setattr(store, "connect", Mock(return_value=inbox))
    env = login.child(
        {"AGENTIHOOKS_SWARM": "proof", "AGENTIHOOKS_AGENT_NAME": "engineer@proof", "AGENTIHOOKS_SWARM_TASK": "expiry"},
        login.home(number),
    )
    run = Mock(return_value=subprocess.CompletedProcess([], 1, "Login: Expired private output", "private error"))
    with pytest.raises(native_login.LoginError, match=native_login.EXPIRED):
        native_login.check(env, "private_account", run)
    inbox.send.assert_called_once()
    args, kwargs = inbox.send.call_args
    assert args[:2] == ("engineer@proof", "master@proof")
    assert f"slot {number}" in args[2]
    assert "expired" in args[2]
    assert "private" not in args[2]
    assert kwargs["task"] == "expiry"
    assert kwargs["item_id"]
    assert kwargs["fyi"] is False
    assert run.call_count == 1


@pytest.mark.feature("master-login-expiry-alert")
@pytest.mark.parametrize("status", ["Login method: Claude account", "Login method: Claude Ultra account"])
def test_a_valid_slot_has_no_expiry_notice(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    connect = Mock()
    monkeypatch.setattr(store, "connect", connect)
    assert native_login.check(
        login.child({}, login.home(2)), "master", Mock(return_value=subprocess.CompletedProcess([], 0, status))
    )
    connect.assert_not_called()


@pytest.mark.feature("master-login-expiry-alert")
@pytest.mark.parametrize("failure", [OSError("missing"), subprocess.TimeoutExpired("claude", 30)])
def test_an_unavailable_check_has_no_expiry_notice(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    connect = Mock()
    monkeypatch.setattr(store, "connect", connect)
    with pytest.raises(native_login.LoginError, match=native_login.UNAVAILABLE):
        native_login.check(login.child({}, login.home(2)), "master", Mock(side_effect=failure))
    connect.assert_not_called()


@pytest.mark.feature("master-login-expiry-alert")
@pytest.mark.parametrize("missing", ["AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME"])
def test_an_expired_check_without_swarm_identity_keeps_its_refusal(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    env = login.child({"AGENTIHOOKS_SWARM": "proof", "AGENTIHOOKS_AGENT_NAME": "engineer@proof"}, login.home(2))
    env.pop(missing)
    connect = Mock()
    monkeypatch.setattr(store, "connect", connect)
    with pytest.raises(native_login.LoginError, match=native_login.EXPIRED):
        native_login.check(env, "master", Mock(return_value=subprocess.CompletedProcess([], 1, "")))
    connect.assert_not_called()


@pytest.mark.feature("master-login-expiry-alert")
def test_an_expired_non_slot_check_has_no_master_notice(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env = login.child({"AGENTIHOOKS_SWARM": "proof", "AGENTIHOOKS_AGENT_NAME": "engineer@proof"}, tmp_path)
    connect = Mock()
    monkeypatch.setattr(store, "connect", connect)
    with pytest.raises(native_login.LoginError, match=native_login.EXPIRED):
        native_login.check(env, "master", Mock(return_value=subprocess.CompletedProcess([], 1, "")))
    connect.assert_not_called()


@pytest.mark.feature("master-login-expiry-alert")
def test_a_notice_outage_preserves_expiry_and_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    from redis.exceptions import RedisError

    inbox = Mock()
    connect = Mock(side_effect=[RedisError("offline"), inbox])
    monkeypatch.setattr(store, "connect", connect)
    env = login.child({"AGENTIHOOKS_SWARM": "proof", "AGENTIHOOKS_AGENT_NAME": "engineer@proof"}, login.home(2))
    for _ in range(2):
        with pytest.raises(native_login.LoginError, match=native_login.EXPIRED):
            native_login.check(env, "master", Mock(return_value=subprocess.CompletedProcess([], 1, "")))
    assert connect.call_args_list == [((env,), {}), ((env,), {})]
    inbox.send.assert_called_once()
    assert inbox.send.call_args.kwargs["task"] == ""


@pytest.mark.feature("master-login-expiry-alert")
def test_secure_storage_identifies_the_slot_before_the_config_home(monkeypatch: pytest.MonkeyPatch) -> None:
    inbox = Mock()
    monkeypatch.setattr(store, "connect", Mock(return_value=inbox))
    env = login.child({"AGENTIHOOKS_SWARM": "proof", "AGENTIHOOKS_AGENT_NAME": "engineer@proof"}, login.home(1))
    env["CLAUDE_SECURESTORAGE_CONFIG_DIR"] = str(login.home(2))
    with pytest.raises(native_login.LoginError, match=native_login.EXPIRED):
        native_login.check(env, "master", Mock(return_value=subprocess.CompletedProcess([], 1, "")))
    assert "slot 2" in inbox.send.call_args.args[2]


@pytest.mark.feature("master-login-expiry-alert")
def test_the_config_home_identifies_a_slot_without_a_storage_selector(monkeypatch: pytest.MonkeyPatch) -> None:
    inbox = Mock()
    monkeypatch.setattr(store, "connect", Mock(return_value=inbox))
    env = {
        "AGENTIHOOKS_SWARM": "proof",
        "AGENTIHOOKS_AGENT_NAME": "engineer@proof",
        "CLAUDE_CONFIG_DIR": str(login.home(3)),
    }
    with pytest.raises(native_login.LoginError, match=native_login.EXPIRED):
        native_login.check(env, "master", Mock(return_value=subprocess.CompletedProcess([], 1, "")))
    assert "slot 3" in inbox.send.call_args.args[2]


@pytest.mark.feature("master-login-expiry-alert")
def test_repeated_expiry_uses_one_inbox_item_until_a_fresh_login(monkeypatch: pytest.MonkeyPatch) -> None:
    from fakeredis import FakeRedis

    from scripts.hive import scope
    from scripts.inbox import bus
    from scripts.routing import login_expiry

    monkeypatch.setattr(scope, "member", lambda: False)
    monkeypatch.setattr(bus, "publish", Mock())
    monkeypatch.setattr(login_expiry.socket, "gethostname", lambda: "workstation")
    inbox = store.InboxStore(FakeRedis(decode_responses=True))
    monkeypatch.setattr(store, "connect", Mock(return_value=inbox))
    env = login.child({"AGENTIHOOKS_SWARM": "proof", "AGENTIHOOKS_AGENT_NAME": "engineer@proof"}, login.home(2))
    for _ in range(2):
        with pytest.raises(native_login.LoginError, match=native_login.EXPIRED):
            native_login.check(env, "master", Mock(return_value=subprocess.CompletedProcess([], 1, "")))
    first = inbox.inbox("master@proof")
    assert len(first) == 1
    target = login.home(2)
    target.mkdir(parents=True, exist_ok=True)
    (target / login.CREDENTIALS).touch()
    with pytest.raises(native_login.LoginError, match=native_login.EXPIRED):
        native_login.check(env, "master", Mock(return_value=subprocess.CompletedProcess([], 1, "")))
    messages = inbox.inbox("master@proof")
    assert len(messages) == 2
    assert len({message.id for message in messages}) == 2
    assert messages[0].sender == "engineer@proof"
    assert messages[0].address == "master@proof"
    assert "on workstation reads expired" in messages[0].text
    monkeypatch.setattr(login_expiry.socket, "gethostname", lambda: "another-host")
    with pytest.raises(native_login.LoginError, match=native_login.EXPIRED):
        native_login.check(env, "master", Mock(return_value=subprocess.CompletedProcess([], 1, "")))
    assert len(inbox.inbox("master@proof")) == 3


@pytest.mark.feature("master-login-expiry-alert")
def test_an_already_recorded_missing_login_alert_is_not_sent_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from fakeredis import FakeRedis

    from scripts.hive import scope
    from scripts.inbox import bus
    from scripts.routing import login_expiry

    monkeypatch.setattr(scope, "member", lambda: False)
    monkeypatch.setattr(bus, "publish", Mock())
    monkeypatch.setattr(login_expiry.socket, "gethostname", lambda: "workstation")
    inbox = store.InboxStore(FakeRedis(decode_responses=True))
    monkeypatch.setattr(store, "connect", Mock(return_value=inbox))
    item = inbox.send(
        "engineer@proof",
        "master@proof",
        "Existing expiry alert",
        item_id="login-expired-891f354055437c5580de01a0480289c2cef2b34dca519fc4149582825bbd8b97",
    )
    env = login.child({"AGENTIHOOKS_SWARM": "proof", "AGENTIHOOKS_AGENT_NAME": "engineer@proof"}, login.home(2))
    assert not (login.home(2) / login.CREDENTIALS).exists()
    with pytest.raises(native_login.LoginError, match=native_login.EXPIRED):
        native_login.check(env, "master", Mock(return_value=subprocess.CompletedProcess([], 1, "")))
    assert inbox.inbox("master@proof") == [item]


@pytest.mark.feature("master-login-expiry-alert")
@pytest.mark.parametrize("failure", [OSError("metadata unavailable"), store.InboxError("delivery refused")])
def test_notice_failure_does_not_replace_the_login_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: Exception
) -> None:
    monkeypatch.setattr(store, "connect", Mock(side_effect=failure))
    env = login.child({"AGENTIHOOKS_SWARM": "proof", "AGENTIHOOKS_AGENT_NAME": "engineer@proof"}, login.home(2))
    with pytest.raises(native_login.LoginError, match=native_login.EXPIRED):
        native_login.check(env, "master", Mock(return_value=subprocess.CompletedProcess([], 1, "private output")))
    assert capsys.readouterr().err == "[agenti] master login expiry alert could not be delivered\n"

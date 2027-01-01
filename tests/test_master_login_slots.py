import json
import os
import time
from pathlib import Path

import pytest

from scripts import claude_login, master_logins, openbao_kv, openbao_step
from scripts import master_claude_login as login
from scripts import master_login_renewal as renewal

WORKER = "AH_CC_TOKEN_workeratexample_com"
NOON = 1_798_200_000.0
QUIET = NOON + 15 * 3600


@pytest.fixture(autouse=True)
def ah(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from types import SimpleNamespace

    from scripts.events import memory
    from scripts.events.config import BusConfig
    from scripts.routing import login_clock_holders as holders
    from scripts.routing import login_clock_state as state

    shared = memory.open_bus(BusConfig(backend="memory")).state("clock")
    monkeypatch.setattr(state.swarm_store, "connect", lambda environ: SimpleNamespace(redis=None))
    monkeypatch.setattr(state.hive_state, "records", lambda redis, identity: shared)
    monkeypatch.setattr(holders, "snapshot", lambda: holders.Snapshot({}, {}, ()))
    monkeypatch.setattr(login, "MANAGED", tmp_path / "no-managed-settings.json")
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.delenv(login.SLOT_ENV, raising=False)
    return tmp_path / "ah"


@pytest.fixture
def rendered(tmp_path):
    out = tmp_path / "profiles" / "master" / "claude"
    out.mkdir(parents=True)
    (out / "settings.json").write_text("{}")
    (out / login.CONFIG).write_text("{}")
    return out


def _stored(number, email):
    home = login.home(number)
    home.mkdir(parents=True)
    (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"refreshToken": email}}))
    (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": email}}))


def _environ(rendered, name):
    return {"AGENTIHOOKS_AGENT_NAME": name, "CLAUDE_CONFIG_DIR": str(rendered), WORKER: "x"}


def _launch_elsewhere(monkeypatch, rendered, name):
    with monkeypatch.context() as patch:
        patch.setattr(login.os, "getpid", os.getppid)
        return login.prepare(_environ(rendered, name), rendered.parent)


def _room(monkeypatch, **left):
    monkeypatch.setattr(master_logins, "left", lambda account, now: left[account] + 0 * now)


@pytest.mark.parametrize("number", [1, 2])
def test_two_live_front_doors_share_the_current_stored_login(monkeypatch, rendered, number):
    _stored(1, "one@example.com")
    _stored(2, "two@example.com")
    login.keep_current({"slot": number, "account": ["oneatexample_com", "twoatexample_com"][number - 1]})
    _room(monkeypatch, oneatexample_com=50.0 if number == 2 else 40.0, twoatexample_com=50.0 if number == 1 else 40.0)
    first, first_account = _launch_elsewhere(monkeypatch, rendered, "master@rig-1")
    second, second_account = login.prepare(_environ(rendered, "master@doctor-1"), rendered.parent)
    assert first == login.home(number)
    assert first_account == ("oneatexample_com" if number == 1 else "twoatexample_com")
    assert (second, second_account) == (first, first_account)
    assert login.holders(login.root(number)) == {"master@rig-1": os.getppid(), "master@doctor-1": os.getpid()}
    assert login.holders(login.root(3 - number)) == {}


def test_a_first_master_launches_on_the_first_stored_login_not_the_one_with_the_most_room(monkeypatch, rendered):
    for number, email in ((1, "one@example.com"), (2, "two@example.com"), (3, "three@example.com")):
        _stored(number, email)
    _room(monkeypatch, oneatexample_com=10.0, twoatexample_com=70.0, threeatexample_com=30.0)
    target, found = login.prepare(_environ(rendered, "master@rig-1"), rendered.parent)
    assert (target, found) == (login.home(1), "oneatexample_com")


def test_releasing_one_front_door_preserves_the_other_holder(monkeypatch, rendered):
    _stored(1, "one@example.com")
    first, _ = _launch_elsewhere(monkeypatch, rendered, "master@rig-1")
    second, _ = login.prepare(_environ(rendered, "master@doctor-1"), rendered.parent)
    login.release(second, _environ(rendered, "master@doctor-1"))
    assert first == second == login.home(1)
    assert login.holders(login.root(1)) == {"master@rig-1": os.getppid()}
    with pytest.raises(login.LoginRefused, match="master@rig-1"):
        login.claim(claude_login.PROG, os.getpid(), alone=True)


def test_free_lists_logins_no_other_live_master_holds(monkeypatch, rendered):
    _stored(1, "one@example.com")
    _stored(2, "two@example.com")
    _room(monkeypatch, oneatexample_com=50.0, twoatexample_com=40.0)
    _launch_elsewhere(monkeypatch, rendered, "master@rig-1")
    assert login.free("master@rig-1") == ["oneatexample_com", "twoatexample_com"]
    assert login.free("master@doctor-1") == ["twoatexample_com"]


def test_a_master_at_98_percent_of_its_week_hands_off_and_its_successor_takes_the_next_slot(monkeypatch, rendered):
    from hooks.context import quota_policy
    from hooks.context.quota_policy import Candidate

    _stored(1, "one@example.com")
    _stored(2, "two@example.com")
    _stored(3, "three@example.com")
    used = {"oneatexample_com": (40.0, 98.0), "twoatexample_com": (20.0, 60.0), "threeatexample_com": (5.0, 10.0)}
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (*used[account], now))
    environ = _environ(rendered, "master@rig-1")
    token = Candidate("workeratexample_com", 0.0, 0, 0.0, 6)
    others = quota_policy.master_targets([token, *quota_policy._login_accounts(environ)], environ)
    decision = quota_policy.decide(
        account="oneatexample_com",
        week_used=98.0,
        week_reset=None,
        others=others,
        push=False,
    )
    assert decision.action == "handoff"
    assert (decision.target.account, decision.target.login) == ("threeatexample_com", True)
    assert "workeratexample_com" not in {c.account for c in decision.others}
    target, found = login.prepare(_environ(rendered, "master@rig-2"), rendered.parent)
    assert (target, found) == (login.home(2), "twoatexample_com")


def test_a_master_with_no_free_stored_login_gets_no_token_target(monkeypatch, rendered):
    from hooks.context import quota_policy
    from hooks.context.quota_policy import Candidate

    _stored(1, "one@example.com")
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (40.0, 98.0, now))
    environ = _environ(rendered, "master@rig-1")
    token = Candidate("workeratexample_com", 0.0, 0, 0.0, 6)
    others = quota_policy.master_targets([token, *quota_policy._login_accounts(environ)], environ)
    decision = quota_policy.decide(
        account="oneatexample_com",
        week_used=98.0,
        week_reset=None,
        others=others,
        push=False,
    )
    assert decision.action == "stop"
    assert decision.target is None


def test_a_worker_gets_no_login_candidates():
    from hooks.context import quota_policy

    assert quota_policy._login_accounts({"AGENTIHOOKS_AGENT_NAME": "engineer@rig-1"}) == []


def test_a_new_login_takes_the_first_empty_slot_and_a_full_set_refuses(monkeypatch):
    _stored(1, "one@example.com")
    assert login.empty() == 2
    monkeypatch.setattr(login, "MAX_SLOTS", 2)
    _stored(2, "two@example.com")
    with pytest.raises(login.LoginRefused, match="^all 2 master login slots hold a login"):
        login.empty()


def test_listing_names_each_login_and_its_holder(
    monkeypatch: pytest.MonkeyPatch, rendered: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert claude_login.main(["--list"], {}) == 0
    assert capsys.readouterr().out == "no master claude ai login is stored: run agentihooks claude login --master\n"
    _stored(1, "one@example.com")
    _stored(3, "three@example.com")
    _room(monkeypatch, oneatexample_com=50.0, threeatexample_com=40.0)
    _launch_elsewhere(monkeypatch, rendered, "master@rig-1")
    used = {"oneatexample_com": (12.4, 98.0), "threeatexample_com": (0.0, 3.6)}
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (*used[account], 0 * now))
    assert claude_login.main(["--list"], {}) == 0
    assert capsys.readouterr().out == (
        "slot 1: oneatexample_com, master@rig-1, 5h 12% used, 7d 98% used, Chrome profile not set, Fable unknown, reset unknown, age unknown, "
        "ends unknown, no renewal tried\n"
        "slot 3: threeatexample_com, free, 5h 0% used, 7d 4% used, Chrome profile not set, Fable unknown, reset unknown, age unknown, "
        "ends unknown, no renewal tried\n"
    )


@pytest.mark.feature("master-login-renewal-clock")
def test_listing_shows_the_end_the_last_try_and_its_result_of_each_login(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _stored(2, "two@example.com")
    grant = {"accessToken": "made-up-access", "refreshTokenExpiresAt": 1_798_804_800_000}
    (login.home(2) / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    result = "the browser authorization ended in captcha"
    entry = {"at": 1_798_200_000.0, "account": "twoatexample_com", "result": result}
    (Path(login.hooks_config.AGENTIHOOKS_HOME) / renewal.TRIES).write_text(json.dumps({"2": entry}))
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 0.0, now))
    assert claude_login.main(["--list"], {}) == 0
    out = capsys.readouterr().out
    assert out.endswith(f", ends 2027-01-01 12:00 UTC, last try 2026-12-25 12:00 UTC: {result}\n")
    assert "made-up" not in out


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_listing_names_protection_and_the_expiry_day(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.routing import login_clock_holders as holders

    _stored(2, "two@example.com")
    monkeypatch.setattr(holders, "snapshot", lambda: holders.Snapshot({2: "master on remote"}, {}, ()))
    monkeypatch.setattr(login, "refresh_expires", lambda number: 1_798_804_800_000)
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 0.0, now))
    assert claude_login.main(["--list"], {}) == 0
    out = capsys.readouterr().out
    assert "protected: master on remote" in out
    assert "ends 2027-01-01" in out
    assert "waits until" not in out


@pytest.mark.feature("master-login-clock-waits-in-use")
@pytest.mark.parametrize(("now", "waits"), [(NOON, True), (QUIET, False)], ids=["noon", "quiet-hour"])
def test_listing_says_in_use_with_the_sessions_and_until_when_the_renewal_waits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], now: float, waits: bool
) -> None:
    monkeypatch.setattr(time, "time", lambda: now)
    for number in (1, 2, 3, 4):
        _stored(number, f"n{number}@example.com")
    grant = {"accessToken": "made-up-access", "refreshTokenExpiresAt": int((now + 5 * 86_400) * 1000)}
    (login.home(1) / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    monkeypatch.setattr(login, "readers", lambda: {1: 3, 2: 1, 3: 0})
    monkeypatch.setattr(login, "in_use", lambda number: number in (1, 2, 3))
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 0.0, now))
    assert claude_login.main(["--list"], {}) == 0
    lines = capsys.readouterr().out.splitlines()
    states = [line.split(", 5h ")[0].partition("example_com, ")[2] for line in lines]
    assert states == ["in use by 3 sessions", "in use by 1 session", "in use", "free"]
    assert (", sessions read it, so its renewal waits until 20" in lines[0]) is waits
    assert not any("waits" in line for line in lines[1:])


def _console():
    return openbao_step.Console(lambda prompt: "", lambda prompt: "", lambda: False)


def test_removing_a_free_login_clears_its_home_and_record(monkeypatch, capsys):
    _stored(2, "two@example.com")
    merged = []
    monkeypatch.setattr(openbao_step, "target", lambda *_: "bao")
    monkeypatch.setattr(openbao_kv, "merge", lambda bao, path, entries, stale=(): merged.append((path, stale)))
    assert claude_login.main(["--remove", "2"], {}, console=_console()) == 0
    assert capsys.readouterr().out == "master login slot 2 (twoatexample_com) removed\n"
    assert not login.home(2).exists()
    assert merged == [("agentihooks/master-claude-login-2", login.RECORD_KEYS)]


def test_removing_a_held_or_empty_login_is_refused(monkeypatch, rendered, capsys):
    monkeypatch.setattr(openbao_step, "target", lambda *_: None)
    assert claude_login.main(["--remove", "2"], {}, console=_console()) == 1
    assert "master login slot 2 holds no login" in capsys.readouterr().err
    _stored(1, "one@example.com")
    _launch_elsewhere(monkeypatch, rendered, "master@rig-1")
    assert claude_login.main(["--remove", "1"], {}, console=_console()) == 1
    assert "held by master@rig-1, still running" in capsys.readouterr().err
    assert login.home(1).exists()
    assert claude_login.main(["--remove", str(login.MAX_SLOTS + 1)], {}, console=_console()) == 1
    assert f"outside 1 to {login.MAX_SLOTS}" in capsys.readouterr().err

import json
import os
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.context import account_sessions, operator_words
from scripts import herdr_host
from scripts import master_claude_login as login
from scripts.hive import master_login_recovery, refused_logins
from scripts.routing import claude_ai, native_login
from scripts.swarm import idle, typed_time
from scripts.swarm.store import AgentRecord
from tests.store_double import StoreDouble

NOW = 1_800_000_000.0
ENDS = 1_900_000_000_000
RULE = "─" * 40
DEAD = "● OAuth token revoked · Please run /login\n\n" + RULE + "\n❯ \n" + RULE + "\n"
WORKING = "● Reading the ledger\n\n" + RULE + "\n❯ \n" + RULE + "\n"
TYPED = WORKING.replace("❯ ", "❯ half a sentence")
MASTER = AgentRecord(name="master@rig-2", lane="master", task="master", pane_id="p1", harness="claude")
SLAVE = AgentRecord(name="slave@rig-2", lane="slave", task="slave", pane_id="p2", harness="claude")
Store = Any


def _slot(number: int, access: str = "", *holders: str, refused: bool = False) -> None:
    target = login.home(number)
    target.mkdir(parents=True, exist_ok=True)
    grant = {"accessToken": access or f"access-{number}", "expiresAt": ENDS}
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": f"slot{number}@example.com"}}))
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    owner = {"epoch": 1, "holders": dict.fromkeys(holders, os.getpid())}
    (login.root(number) / login.OWNER).write_text(json.dumps(owner))
    if refused:
        (login.root(number) / login.MARK).write_text(json.dumps({"login": login.digest(grant)}))


@pytest.fixture(autouse=True)
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(refused_logins, "_answered", dict[int, float]())
    monkeypatch.setattr(refused_logins, "_tried", dict[int, float]())
    monkeypatch.setattr(herdr_host, "styled", Mock(return_value=WORKING))
    monkeypatch.setattr(operator_words, "_publish_pending", Mock())
    yield tmp_path


@pytest.fixture
def store() -> Store:
    return StoreDouble()


def _beat(store: Store, *hosted: AgentRecord, shown: str = DEAD, episodes: Any = None, now: float = NOW) -> None:
    herdr = SimpleNamespace(pane_tail=lambda pane_id, lines: shown)
    refused_logins.step(store, [("rig", agent) for agent in hosted], herdr, now, episodes or {})


def _left(store: Store, agent: AgentRecord, now: float = NOW) -> idle.RefusedLogin | None:
    return idle.refused_login(store, "rig", agent.name, int(now * 1000))


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_session_on_a_refused_slot_is_left_for_the_tick_once_another_login_answers(store: Store) -> None:
    _slot(3, "", MASTER.name, refused=True)
    _slot(2)
    _beat(store, MASTER)
    assert _left(store, MASTER) is None and not login.failed(3)
    refused_logins._answered[2] = NOW - 10
    _beat(store, MASTER, SLAVE)
    assert _left(store, MASTER) == {"slot": 3, "silent": True, "words": [], "at": int(NOW * 1000)}
    assert _left(store, SLAVE) is None
    assert login.failed(3) and login.in_order(login.logins(), NOW)[0] == 2


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_slot_that_took_another_login_or_whose_file_was_emptied_is_not_refused() -> None:
    _slot(3, refused=True)
    assert refused_logins.refused(3)
    _slot(3, "signed-in-anew")
    assert not refused_logins.refused(3)
    _slot(3, refused=True)
    (login.home(3) / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {}}))
    assert not refused_logins.refused(3)


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_reading_ends_by_itself_once_its_hive_says_nothing_more(store: Store) -> None:
    _slot(3, "", MASTER.name, refused=True)
    _slot(2)
    refused_logins._answered[2] = NOW
    _beat(store, MASTER)
    assert _left(store, MASTER, NOW + 89) is not None
    assert _left(store, MASTER, NOW + 90) is None


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_slave_that_claims_no_slot_is_found_by_the_login_folder_of_its_process(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _slot(3, "", MASTER.name, refused=True)
    monkeypatch.setattr(account_sessions, "_is_interactive_claude", lambda pid, proc: pid != 13)
    proc = machine / "proc"
    for pid, name, folder in ((11, SLAVE.name, 3), (12, "slave@rig-9", 2), (13, "helper", 3), (14, "", 3)):
        (proc / str(pid)).mkdir(parents=True)
        environ = f"PATH=/bin\0AGENTIHOOKS_AGENT_NAME={name}\0{login.SELECTORS[1]}={login.home(folder)}\0"
        (proc / str(pid) / "environ").write_text(environ)
    (proc / "15").mkdir()
    (proc / "self").mkdir()
    assert refused_logins.sessions(proc) == {MASTER.name: 3, SLAVE.name: 3}


@pytest.mark.feature("master-login-refused-seats-restart")
def test_the_words_he_sent_since_the_login_died_and_the_ones_he_typed_are_kept_whole(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    _slot(3, "", MASTER.name, refused=True)
    _slot(2)
    refused_logins._answered[2] = NOW
    for text, at in (("answered long ago", NOW - 4000), ("one\ntwo", NOW - 30), ("three", NOW - 5)):
        operator_words.record(MASTER.name, text, at, "rig")
    monkeypatch.setattr(herdr_host, "styled", Mock(return_value=TYPED))
    _beat(store, MASTER, episodes={MASTER.name: {"since": NOW - 20}})
    left = _left(store, MASTER)
    assert left and left["words"] == ["one\ntwo", "three", "half a sentence"]


@pytest.mark.feature("master-login-refused-seats-restart")
@pytest.mark.parametrize(("answered", "kept"), [(None, True), (NOW - 100, False), (NOW - 25, True)])
def test_his_last_message_counts_unless_a_turn_ended_after_it_a_minute_before_the_dead_line_was_seen(
    store: Store, answered: float | None, kept: bool
) -> None:
    _slot(3, "", MASTER.name, refused=True)
    _slot(2)
    refused_logins._answered[2] = NOW
    operator_words.record(MASTER.name, "a long order", NOW - 900, "rig")
    typed_time.keep("rig", MASTER.name, int((NOW - 900) * 1000))
    if answered is not None:
        typed_time.keep_answered("rig", MASTER.name, int(answered * 1000))
    _beat(store, MASTER, episodes={MASTER.name: {"since": NOW - 20}})
    left = _left(store, MASTER)
    assert left and left["words"] == (["a long order"] if kept else [])


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_session_that_still_answers_is_left_as_one_that_is_not_silent(store: Store) -> None:
    _slot(3, "", MASTER.name, refused=True)
    _slot(2)
    refused_logins._answered[2] = NOW
    operator_words.record(MASTER.name, "answered", NOW - 5, "rig")
    _beat(store, MASTER, shown=WORKING)
    left = _left(store, MASTER)
    assert left and (left["silent"], left["words"]) == (False, [])


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_fault_for_one_session_is_named_and_leaves_the_other_its_beat(
    store: Store, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _slot(3, "", MASTER.name, SLAVE.name, refused=True)
    _slot(2)
    refused_logins._answered[2] = NOW
    monkeypatch.setattr(herdr_host, "styled", Mock(side_effect=herdr_host.HerdrError("gone")))

    def tail(pane_id: str, lines: int) -> str:
        if pane_id == "p1":
            raise OSError("pane away")
        return DEAD

    refused_logins.step(store, [("rig", MASTER), ("rig", SLAVE)], SimpleNamespace(pane_tail=tail), NOW, {})
    assert _left(store, MASTER) is None and _left(store, SLAVE) is not None
    assert "hive refused logins failed (OSError: pane away)" in capsys.readouterr().err


def _probing(monkeypatch: pytest.MonkeyPatch, *good: str) -> list[str]:
    asked = list[str]()

    def answered(environ: object, account: str) -> bool:
        asked.append(account)
        return account in good

    monkeypatch.setattr(claude_ai, "session", Mock(return_value={}))
    monkeypatch.setattr(native_login, "answered", answered)
    return asked


@pytest.mark.feature("master-login-refused-seats-restart")
def test_the_probe_asks_nothing_while_no_session_runs_on_a_refused_login(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _probing(monkeypatch, "slot2atexample_com")
    _slot(3, refused=True)
    _slot(2)
    refused_logins.probe({}, {})
    assert asked == []


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_probe_that_breaks_comes_after_the_front_door_was_told(monkeypatch: pytest.MonkeyPatch) -> None:
    told = Mock()
    monkeypatch.setattr(master_login_recovery, "_snapshot", (0.0, dict[int, str]()))
    monkeypatch.setattr(master_login_recovery, "_tell", told)
    monkeypatch.setattr(master_login_recovery.openbao_kv, "from_env", Mock(return_value=None))
    monkeypatch.setattr(refused_logins, "probe", Mock(side_effect=RuntimeError("broken probe")))
    with pytest.raises(RuntimeError, match="broken probe"):
        master_login_recovery.refresh({})
    told.assert_called_once_with({})


@pytest.mark.feature("master-login-refused-seats-restart")
def test_the_probe_finds_the_first_login_that_answers_and_rests_a_silent_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(refused_logins.time, "time", lambda: NOW)
    _slot(3, "", MASTER.name, refused=True)
    _slot(1)
    _slot(2)
    first, second = login.login_account(1), login.login_account(2)
    asked = _probing(monkeypatch)
    refused_logins.probe({}, {})
    refused_logins.probe({}, {})
    assert asked == [first, second] and not refused_logins.ready(NOW)
    monkeypatch.setattr(refused_logins.time, "time", lambda: NOW + refused_logins.TRY_AGAIN_S)
    again = _probing(monkeypatch, second)
    refused_logins.probe({}, {})
    refused_logins.probe({}, {})
    assert again == [first, second]
    assert refused_logins.ready(NOW + refused_logins.TRY_AGAIN_S)
    assert not refused_logins.ready(NOW + refused_logins.TRY_AGAIN_S + refused_logins.ANSWER_S)
    login.mark_failed(2)
    assert not refused_logins.ready(NOW + refused_logins.TRY_AGAIN_S)


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_login_this_machine_holds_no_file_of_is_taken_from_its_record_before_it_is_asked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(refused_logins.time, "time", lambda: NOW)
    _slot(3, "", MASTER.name, refused=True)
    asked = _probing(monkeypatch, login.aicode_tokens.slug("slot2@example.com"))
    monkeypatch.setattr(login, "recover", lambda target, environ: _slot(2))
    refused_logins.probe({}, {2: "slot2"})
    assert len(asked) == 1 and refused_logins.ready(NOW)
    monkeypatch.setattr(refused_logins, "_answered", dict[int, float]())
    monkeypatch.setattr(refused_logins, "_tried", dict[int, float]())
    monkeypatch.setattr(claude_ai, "session", Mock(side_effect=login.LoginRefused("no folder")))
    refused_logins.probe({}, {})
    assert not refused_logins.ready(NOW) and "LoginRefused: no folder" in capsys.readouterr().err

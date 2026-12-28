import json
import os
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts.feature_checks import login_expired_screen, login_moved_sessions
from scripts.hive import login_screens, master_login_recovery
from scripts.inbox import store as inbox_store
from scripts.swarm.store import AgentRecord

RULE = "─" * 40
SCREEN = "● Login expired · Please run /login\n\n" + RULE + "\n❯ \n" + RULE + "\n"
TYPED = "● Login expired · Please run /login\n\n" + RULE + "\n❯ half a sentence\n" + RULE + "\n"
WORKING = "● Reading the ledger\n\n" + RULE + "\n❯ \n" + RULE + "\n"
ENDED: dict[str, object] = {
    "accessToken": "ended-access",
    "refreshToken": "ended-renewal",
    "refreshTokenExpiresAt": 9_000_000_000_000,
    "expiresAt": 1000,
}
LIVE: dict[str, object] = {**ENDED, "accessToken": "live-access", "expiresAt": 9_000_000_000_000}
NOW = 2_000_000.0
MASTER = AgentRecord(name="master@rig-2", lane="master", task="", pane_id="p1", harness="claude")


class Herdr:
    def __init__(self, tails: dict[str, str], live: set[str] | None = None) -> None:
        self.tails = tails
        self.live = {MASTER.name} if live is None else live
        self.told: list[tuple[str, str]] = []

    def live_names(self, *, others: bool = True) -> set[str]:
        return self.live

    def pane_tail(self, pane_id: str, lines: int) -> str:
        return self.tails[pane_id]

    def nudge(self, agent: AgentRecord, text: str) -> str | None:
        self.told.append((agent.name, text))
        return None


@pytest.fixture
def item(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Mock]:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(login_screens.socket, "gethostname", lambda: "hive-j5ba")
    inbox = Mock()
    monkeypatch.setattr(inbox_store, "connect", Mock(return_value=inbox))
    master_login_recovery.due.clear()
    yield inbox.send
    master_login_recovery.due.clear()


def _slot(grant: dict[str, object], holder: str = MASTER.name, number: int = 1) -> None:
    target = login.home(number)
    target.mkdir(parents=True, exist_ok=True)
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": "master@example.com"}}))
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    (login.root(number) / login.OWNER).write_text(json.dumps({"epoch": 1, "holders": {holder: os.getpid()}}))


@pytest.mark.feature("login-expired-screen-healed")
def test_a_session_that_shows_login_expired_tells_the_front_door_once_and_asks_for_the_keeper_at_once(
    item: Mock,
) -> None:
    _slot(ENDED, number=2)
    herdr = Herdr({"p1": SCREEN})
    for beat in range(3):
        login_screens.step([("rig", MASTER)], herdr, NOW + 15 * beat)
    item.assert_called_once()
    sender, address, text = item.call_args.args
    assert (sender, address) == ("master@rig-2", "master@rig")
    assert "master@rig-2 on hive-j5ba shows Login expired" in text and "slot 2" in text
    assert item.call_args.kwargs["ref"].startswith("inbox-escalation:")
    assert not any(key in text for key in ("ended-access", "ended-renewal"))
    assert master_login_recovery.due.is_set()
    assert herdr.told == []


@pytest.mark.feature("login-expired-screen-healed")
def test_an_undelivered_item_is_sent_again_under_the_same_id_and_a_new_episode_gets_another(item: Mock) -> None:
    _slot(ENDED)
    herdr = Herdr({"p1": SCREEN})
    item.side_effect = [inbox_store.InboxError("offline"), None, None]
    login_screens.step([("rig", MASTER)], herdr, NOW)
    login_screens.step([("rig", MASTER)], herdr, NOW + 15)
    login_screens.step([("rig", MASTER)], herdr, NOW + 30)
    first = [call.kwargs["item_id"] for call in item.call_args_list]
    assert len(first) == 2 and first[0] == first[1]
    herdr.tails["p1"] = WORKING
    login_screens.step([("rig", MASTER)], herdr, NOW + 45)
    herdr.tails["p1"] = SCREEN
    login_screens.step([("rig", MASTER)], herdr, NOW + 600)
    assert item.call_count == 3
    assert item.call_args.kwargs["item_id"] != first[0]


@pytest.mark.feature("login-expired-screen-healed")
def test_the_session_is_told_to_go_on_once_its_slot_holds_a_login_again_at_most_once_a_minute(item: Mock) -> None:
    _slot(ENDED)
    herdr = Herdr({"p1": SCREEN})
    login_screens.step([("rig", MASTER)], herdr, NOW)
    assert herdr.told == []
    _slot(LIVE)
    login_screens.step([("rig", MASTER)], herdr, NOW + 15)
    login_screens.step([("rig", MASTER)], herdr, NOW + 30)
    assert herdr.told == [("master@rig-2", login_screens.GO_ON)]
    login_screens.step([("rig", MASTER)], herdr, NOW + 15 + login_screens.AGAIN_S)
    assert len(herdr.told) == 2
    item.assert_called_once()


@pytest.mark.feature("login-expired-screen-healed")
def test_nothing_is_said_to_a_session_while_something_is_typed_in_its_pane(item: Mock) -> None:
    _slot(LIVE)
    herdr = Herdr({"p1": TYPED})
    login_screens.step([("rig", MASTER)], herdr, NOW)
    login_screens.step([("rig", MASTER)], herdr, NOW + 120)
    assert herdr.told == []
    item.assert_called_once()


REVOKED = SCREEN.replace("Login expired", "OAuth token revoked")
OTHER: dict[str, object] = {**LIVE, "accessToken": "other-access"}


def _beats(herdr: Herdr, *seconds: float) -> int:
    for second in seconds:
        login_screens.step([("rig", MASTER)], herdr, NOW + second)
    return len(herdr.told)


@pytest.mark.feature("login-expired-screen-healed")
def test_a_session_on_a_revoked_login_goes_on_once_when_its_slot_takes_another_one(item: Mock) -> None:
    _slot(LIVE)
    herdr = Herdr({"p1": WORKING})
    _beats(herdr, 0, 300)
    herdr.tails["p1"] = REVOKED
    assert _beats(herdr, 315, 330, 390) == 0
    assert master_login_recovery.due.is_set()
    _slot(OTHER)
    assert _beats(herdr, 405) == 1
    assert herdr.told == [(MASTER.name, login_screens.GO_ON)]
    assert _beats(herdr, 420, 480, 600) == 1
    item.assert_called_once()
    assert "master@rig-2 on hive-j5ba shows OAuth token revoked on master login slot 1" in item.call_args.args[2]


@pytest.mark.feature("login-expired-screen-healed")
def test_a_login_that_came_in_between_the_refusal_and_the_beat_that_sees_it_counts_as_another_one(item: Mock) -> None:
    _slot(LIVE)
    herdr = Herdr({"p1": WORKING})
    _beats(herdr, 0)
    _slot(OTHER)
    herdr.tails["p1"] = REVOKED
    assert _beats(herdr, 15, 30, 90) == 1


@pytest.mark.feature("login-expired-screen-healed")
def test_a_session_refused_on_an_unchanged_login_is_never_told_to_go_on(item: Mock) -> None:
    herdr = Herdr({"p1": REVOKED})
    _slot(LIVE)
    assert _beats(herdr, 0, 60, 120) == 0
    _slot({})
    assert _beats(herdr, 135) == 0
    _slot(LIVE)
    assert _beats(herdr, 150, 210) == 0
    _slot(OTHER)
    assert _beats(herdr, 225) == 1
    herdr.tails["p1"] = WORKING
    _beats(herdr, 240)
    herdr.tails["p1"] = REVOKED
    assert _beats(herdr, 255, 315, 600) == 1


@pytest.mark.feature("login-expired-screen-healed")
def test_a_revoked_session_with_typed_text_or_an_undelivered_word_is_told_later(
    item: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _slot(LIVE)
    herdr = Herdr({"p1": WORKING})
    _beats(herdr, 0)
    _slot(OTHER)
    herdr.tails["p1"] = TYPED.replace("Login expired", "OAuth token revoked")
    assert _beats(herdr, 15, 90) == 0
    herdr.tails["p1"] = REVOKED
    with monkeypatch.context() as away:
        away.setattr(herdr, "nudge", lambda agent, text: "no pane")
        assert _beats(herdr, 105) == 0
    assert _beats(herdr, 120, 135) == 1


@pytest.mark.feature("login-expired-screen-healed")
def test_the_memory_of_the_slot_logins_holds_no_key(item: Mock) -> None:
    _slot(LIVE)
    herdr = Herdr({"p1": REVOKED})
    _beats(herdr, 0)
    _slot(OTHER)
    assert _beats(herdr, 15) == 1
    kept = (Path(login.hooks_config.AGENTIHOOKS_HOME) / login_screens.LOGINS).read_text()
    assert json.loads(kept)["1"] == {"login": login.digest(OTHER), "since": NOW + 15, "told": [MASTER.name]}
    assert not any(key in kept for key in ("live-access", "other-access", "ended-renewal"))


@pytest.mark.feature("login-expired-screen-healed")
def test_a_session_that_works_or_holds_no_slot_and_a_pane_that_cannot_be_read_ask_for_nothing(item: Mock) -> None:
    herdr = Herdr({"p1": WORKING})
    login_screens.step([("rig", MASTER)], herdr, NOW)
    herdr.tails.clear()
    login_screens.step([("rig", MASTER)], herdr, NOW + 15)
    assert item.call_count == 0 and not master_login_recovery.due.is_set()
    herdr.tails["p1"] = SCREEN
    login_screens.step([("rig", MASTER)], herdr, NOW + 30)
    assert "its master login slot" in item.call_args.args[2]
    login_screens.step([("rig", MASTER)], herdr, NOW + 120)
    assert herdr.told == []


@pytest.mark.feature("login-expired-screen-healed")
def test_a_fault_for_one_session_keeps_what_the_beat_did_for_the_others(
    item: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    slave = AgentRecord(name="slave@rig-7", lane="slave", task="", pane_id="p2", harness="claude")
    _slot(LIVE)
    _slot(ENDED, holder=slave.name, number=2)
    herdr = Herdr({"p1": SCREEN, "p2": SCREEN}, live={MASTER.name, slave.name})
    told: list[str] = []

    def tell(slug: str, name: str, since: float, text: str) -> bool:
        told.append(name)
        if name == slave.name and len(told) < 4:
            raise RuntimeError("relay broke")
        return True

    for beat in range(3):
        login_screens.step([("rig", slave), ("rig", MASTER)], herdr, NOW + 15 * beat, tell)
    assert told == [slave.name, MASTER.name, slave.name, slave.name]
    assert herdr.told == [(MASTER.name, login_screens.GO_ON)]
    kept = login_screens.episodes()
    assert {"since": NOW, "item": 1.0, "told": NOW}.items() <= kept[MASTER.name].items()
    assert {"since": NOW, "item": 1.0}.items() <= kept[slave.name].items()
    assert capsys.readouterr().err.count("RuntimeError: relay broke") == 2


@pytest.mark.feature("login-expired-screen-healed")
def test_an_episode_is_carried_over_a_beat_that_lists_no_such_session_and_ends_by_itself_after_a_day(
    item: Mock,
) -> None:
    _slot(ENDED)
    herdr = Herdr({"p1": SCREEN})
    login_screens.step([("rig", MASTER)], herdr, NOW)
    login_screens.step([], herdr, NOW + 15)
    login_screens.step([("rig", MASTER)], herdr, NOW + 30)
    item.assert_called_once()
    assert login_screens.episodes()[MASTER.name]["since"] == NOW
    login_screens.step([], herdr, NOW + login_screens.EPISODE_S)
    assert login_screens.episodes() == {}
    login_screens.step([("rig", MASTER)], herdr, NOW + login_screens.EPISODE_S + 15)
    assert item.call_count == 2
    assert login_screens.episodes()[MASTER.name]["since"] == NOW + login_screens.EPISODE_S + 15


@pytest.mark.feature("login-expired-screen-healed")
def test_only_claude_masters_and_slaves_live_on_this_machine_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    slave = AgentRecord(name="slave@rig-3", lane="slave", task="", pane_id="p2", harness="claude")
    others = [
        AgentRecord(name="engineer@rig-4", lane="engineer", task="t1", pane_id="p3", harness="claude"),
        AgentRecord(name="master@rig-5", lane="master", task="", pane_id="p4", harness="codex"),
        AgentRecord(name="master@rig-6", lane="master", task="", pane_id="p5", harness="claude"),
    ]
    store = Mock()
    store.slugs.return_value = ["rig"]
    store.agents.return_value = [MASTER, slave, *others]
    monkeypatch.setattr(login_screens, "RedisStore", lambda redis: store)
    herdr = Herdr({}, live={MASTER.name, slave.name, "engineer@rig-4", "master@rig-5"})
    assert login_screens.sessions(Mock(), herdr) == [("rig", MASTER), ("rig", slave)]
    store.agents.return_value = others[:2]
    monkeypatch.setattr(herdr, "live_names", Mock(side_effect=AssertionError("no master or slave to look for")))
    assert login_screens.sessions(Mock(), herdr) == []


@pytest.mark.feature("login-expired-screen-healed")
def test_a_fault_of_the_step_is_named_and_never_ends_the_beat(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(redis: object, herdr: object) -> list[tuple[str, AgentRecord]]:
        raise ValueError("no store")

    monkeypatch.setattr(login_screens, "sessions", broken)
    login_screens.beat(Mock(), Herdr({}), NOW)
    assert "hive login screens failed (ValueError: no store)" in capsys.readouterr().err


@pytest.mark.feature("login-expired-screen-healed")
def test_a_pass_asked_for_at_once_starts_the_keeper_before_its_minute_is_over(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_login_recovery.openbao_kv, "from_env", lambda environ: object())
    started: list[object] = []

    def thread(*, target: Callable[..., object], args: tuple[object, ...], daemon: bool) -> Mock:
        started.append(target)
        return Mock()

    monkeypatch.setattr(master_login_recovery, "threading", SimpleNamespace(Thread=thread))
    assert master_login_recovery.start({}, None, 100.0, now=110.0) == (None, 100.0)
    master_login_recovery.due.set()
    worker, attempted_at = master_login_recovery.start({}, None, 100.0, now=110.0)
    assert (started, attempted_at) == ([master_login_recovery.refresh], 110.0)
    assert not master_login_recovery.due.is_set()
    assert master_login_recovery.start({}, None, 110.0, now=120.0) == (None, 110.0)


@pytest.mark.feature("login-expired-screen-healed")
def test_the_play_on_a_throwaway_folder_shows_the_screen_seen_told_and_healed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert login_expired_screen.main() == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed[-1] == "ok: the screen was seen, told once, the keeper asked at once and the session told to go on"
    assert printed[4:7] == [
        "waits: told 0 times while slot 1 held the revoked login",
        "go on: told 1 time over two minutes after slot 1 took another login",
        "go on: told 1 time where the other login came in before the line was seen",
    ]
    assert len(printed) == 8


SLAVE = AgentRecord(name="slave@rig-2", lane="slave", task="", pane_id="p2", harness="claude")
BEFORE = [
    ("rig", replace(MASTER, account="formeratexample_com")),
    ("rig", replace(SLAVE, account="formeratexample_com")),
]
AFTER = [("rig", replace(agent, account="masteratexample_com")) for _, agent in BEFORE]


@pytest.mark.feature("master-login-dead-sessions-move")
def test_the_record_of_a_session_whose_login_moved_names_the_account_of_its_slot_and_the_front_door_is_told_once(
    item: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    _slot(LIVE)
    (login.root(1) / login.MOVED).write_text(json.dumps({"sessions": [MASTER.name, SLAVE.name]}))
    written: list[tuple[str, str, str]] = []

    def put(slug: str, agent: AgentRecord) -> None:
        written.append((slug, agent.name, agent.account))

    login_screens.moves(BEFORE, put)
    assert written == [("rig", MASTER.name, "masteratexample_com"), ("rig", SLAVE.name, "masteratexample_com")]
    assert [call.args[0] for call in item.call_args_list] == [MASTER.name, SLAVE.name]
    assert all(call.kwargs["fyi"] is True for call in item.call_args_list)
    told = [call.args[2] for call in item.call_args_list]
    assert all(name in text and "master login slot 1" in text for name, text in zip((MASTER.name, SLAVE.name), told))
    assert not any(word in text for text in told for word in ("example", "live-access", "ended-renewal"))
    logged = capsys.readouterr().err.splitlines()
    assert len(logged) == 2 and all("slot 1" in line and "example" not in line for line in logged)
    login_screens.moves(AFTER, put)
    assert (len(written), item.call_count, login.moved()) == (2, 2, {1: [MASTER.name, SLAVE.name]})
    login_screens.moves(BEFORE[:1], put)
    assert written[2:] == [("rig", MASTER.name, "masteratexample_com")]
    assert item.call_args_list[2].kwargs["item_id"] == item.call_args_list[0].kwargs["item_id"]
    login_screens.moves([], put)
    assert login.moved() == {1: [MASTER.name, SLAVE.name]}
    (login.root(1) / login.OWNER).write_text(json.dumps({"epoch": 1, "holders": {}}))
    login_screens.moves([], put)
    assert login.moved() == {}


@pytest.mark.feature("master-login-dead-sessions-move")
def test_a_line_that_was_not_delivered_and_a_record_that_was_not_written_are_tried_again_next_beat(
    item: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    _slot(LIVE)
    (login.root(1) / login.MOVED).write_text(json.dumps({"sessions": [MASTER.name, SLAVE.name]}))
    written: list[str] = []
    delivered = iter([True, False, True, True])

    def put(slug: str, agent: AgentRecord) -> None:
        written.append(agent.name if written else "refused")
        if written == ["refused"]:
            raise OSError("fenced")

    def tell(slug: str, name: str, number: int, account: str, text: str) -> bool:
        return next(delivered)

    login_screens.moves(BEFORE, put, tell)
    assert written == ["refused"]
    assert "fenced" in capsys.readouterr().err
    login_screens.moves(BEFORE, put, tell)
    assert written == ["refused", MASTER.name, SLAVE.name]


@pytest.mark.feature("master-login-dead-sessions-move")
def test_a_beat_settles_the_moved_sessions_before_it_reads_the_screens(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(login_screens, "sessions", lambda redis, herdr: BEFORE)
    monkeypatch.setattr(login_screens, "RedisStore", lambda redis: SimpleNamespace(put_agent="put"))
    monkeypatch.setattr(login_screens, "moves", lambda hosted, put: order.append(f"moves {len(hosted)} {put}"))
    monkeypatch.setattr(login_screens, "step", lambda hosted, herdr, now: order.append(f"step {len(hosted)}"))
    login_screens.beat(Mock(), Mock(), NOW)
    assert order == ["moves 2 put", "step 2"]
    monkeypatch.setattr(login_screens, "moves", Mock(side_effect=OSError("store away")))
    login_screens.beat(Mock(), Mock(), NOW)
    assert order[2:] == ["step 2"]


@pytest.mark.feature("master-login-dead-sessions-move")
def test_the_play_of_moved_sessions_on_a_throwaway_folder_holds(capsys: pytest.CaptureFixture[str]) -> None:
    assert login_moved_sessions.main() == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed[-1] == login_moved_sessions.OK
    assert [line.partition(":")[0] for line in printed[:-1]] == ["stays", "taken", "aside", "records", "silent"]

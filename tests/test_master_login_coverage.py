import json
import os
import socket
import time
from collections.abc import Iterator, Mapping
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts import master_login_browser, master_login_history, master_login_renewal, openbao_kv
from scripts.hive import login_screens, master_login_recovery
from scripts.routing import login_clock
from scripts.swarm.store import AgentRecord

pytestmark = pytest.mark.unit

NOW = 1_798_200_000.0
NAME = "master@rig-2"
RULE = "─" * 40
SCREEN = "● {reason} · Please run /login\n\n" + RULE + "\n❯ \n" + RULE + "\n"


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    home = tmp_path / "ah"
    home.mkdir()
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", home)
    monkeypatch.setattr(socket, "gethostname", lambda: "workstation")
    monkeypatch.setattr(time, "time", lambda: NOW)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    master_login_recovery.due.clear()
    yield
    master_login_recovery.due.clear()


def slot() -> None:
    target = login.home(1)
    target.mkdir(parents=True, exist_ok=True)
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": "master@example.com"}}))
    (target / login.CREDENTIALS).write_text(
        json.dumps({login.GRANT: {"expiresAt": 1, "refreshTokenExpiresAt": int((NOW + 86_400) * 1000)}})
    )
    (login.root(1) / login.OWNER).write_text(json.dumps({"epoch": 1, "holders": {NAME: os.getpid()}}))


@pytest.mark.feature("master-login-coverage")
def test_the_machine_records_start_and_hourly_before_store_and_busy_gates(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = Mock()
    worker.is_alive.return_value = True
    master_login_recovery.start({}, worker, 10.0, now=11.0)
    monkeypatch.setattr(time, "time", lambda: NOW + 3599)
    master_login_recovery.start({}, worker, 10.0, now=12.0)
    monkeypatch.setattr(time, "time", lambda: NOW + 3600)
    master_login_recovery.start({}, None, 10.0, now=13.0)
    for number in login.numbers():
        rows = master_login_history.rows(login.root(number), number)
        assert [(row["event"], row["why"], row["at"]) for row in rows] == [
            ("recording", "started", NOW),
            ("recording", "hourly", NOW + 3600),
        ]
        assert all(row["access_ends"] == row["sign_in_ends"] == 0 for row in rows)


@pytest.mark.feature("master-login-coverage")
def test_a_restarted_recorder_starts_again_and_a_late_beat_never_invents_missing_hours(tmp_path: Path) -> None:
    first = master_login_history.Recorder()
    first.beat(tmp_path, now=NOW)
    first.beat(tmp_path, now=NOW + 7200)
    master_login_history.Recorder().beat(tmp_path, now=NOW + 7201)
    rows = master_login_history.rows(tmp_path, 1)
    assert [(row["why"], row["at"]) for row in rows] == [
        ("started", NOW),
        ("hourly", NOW + 7200),
        ("started", NOW + 7201),
    ]


@pytest.mark.feature("master-login-coverage")
def test_a_recording_write_failure_is_retried_on_the_next_beat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = master_login_history.Recorder()
    write = master_login_history.atomic_write
    monkeypatch.setattr(master_login_history, "atomic_write", Mock(side_effect=OSError("disk unavailable")))
    recorder.beat(tmp_path, now=NOW)
    monkeypatch.setattr(master_login_history, "atomic_write", write)
    recorder.beat(tmp_path, now=NOW + 1)
    assert [(row["why"], row["at"]) for row in master_login_history.rows(tmp_path, 1)] == [("started", NOW + 1)]


@pytest.mark.feature("master-login-coverage")
def test_each_machine_keeps_its_proof_day_when_other_machines_record_more(tmp_path: Path) -> None:
    for machine in ("workstation", "automation", "hive-one", "hive-three", "hive-five", "another-hive"):
        for hour in range(49):
            master_login_history.add(
                tmp_path,
                master_login_history.Row(
                    at=NOW + hour * 3600,
                    machine=machine,
                    event="recording",
                    why="started" if hour == 0 else "hourly",
                    account="",
                    sign_in_ends=0,
                    access_ends=0,
                ),
            )
    found = master_login_history.rows(tmp_path, 1)
    for machine in ("workstation", "automation", "hive-one", "hive-three", "hive-five", "another-hive"):
        rows = [row for row in found if row["machine"] == machine]
        assert len(rows) == 49
        assert rows[0]["why"] == "started"
        assert rows[-1]["at"] == NOW + 48 * 3600


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (login.LoginRefused("do not retain exception text"), "automatic renewal refused"),
        (openbao_kv.OpenBaoError(0, "do not retain exception text"), "automatic renewal store failure"),
        (RuntimeError("do not retain exception text"), "automatic renewal interrupted"),
    ],
)
@pytest.mark.feature("master-login-coverage")
def test_a_failed_automatic_renewal_keeps_only_its_safe_reason(
    error: Exception, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.routing import login_clock_holders, login_clock_state

    monkeypatch.setattr(login_clock_holders, "snapshot", lambda: login_clock_holders.Snapshot({}, {}, ()))
    monkeypatch.setattr(login_clock_state, "_shared", lambda number, change=None: None)
    monkeypatch.setattr(login_clock_state, "alone", nullcontext)
    slot()
    (login.root(1) / login.OWNER).unlink()
    monkeypatch.setattr(master_login_browser, "held", lambda account, environ: True)

    def renew(number: int, environ: Mapping[str, str], sign_in: master_login_renewal.SignIn) -> str:
        raise error

    monkeypatch.setattr(master_login_renewal, "renew", renew)
    if isinstance(error, RuntimeError) and not isinstance(error, (login.LoginRefused, openbao_kv.OpenBaoError)):
        with pytest.raises(RuntimeError, match="do not retain"):
            login_clock.main()
    else:
        assert login_clock.main() == 1
    (row,) = master_login_history.rows(login.root(1), 1)
    assert (row["event"], row["why"], row["at"]) == ("renewal-failed", reason, NOW)
    assert "do not retain" not in (login.root(1) / master_login_history.FILENAME).read_text()


class Pane:
    def __init__(self, text: str) -> None:
        self.text = text

    def pane_tail(self, pane_id: str, lines: int) -> str:
        return self.text

    def nudge(self, agent: AgentRecord, text: str) -> str:
        raise AssertionError("no session action was requested")


@pytest.mark.parametrize(("line", "reason"), [("Login expired", "expired"), ("OAuth token revoked", "revoked")])
@pytest.mark.feature("master-login-coverage")
def test_a_running_refusal_is_kept_once_before_inbox_delivery_and_again_in_a_new_episode(
    line: str, reason: str
) -> None:
    slot()
    agent = AgentRecord(name=NAME, lane="master", task="", pane_id="p1", harness="claude")
    pane = Pane("do not retain pane text\n" + SCREEN.format(reason=line))
    tell = Mock(return_value=False)
    login_screens.step([("rig", agent)], pane, NOW, tell)
    login_screens.step([("rig", agent)], pane, NOW + 1, tell)
    (row,) = master_login_history.rows(login.root(1), 1)
    assert (row["event"], row["why"], row["at"]) == ("refused", f"running session {NAME}: {reason}", NOW)
    pane.text = "Working normally"
    login_screens.step([("rig", agent)], pane, NOW + 2, tell)
    pane.text = SCREEN.format(reason=line)
    login_screens.step([("rig", agent)], pane, NOW + 3, tell)
    assert [row["at"] for row in master_login_history.rows(login.root(1), 1)] == [NOW, NOW + 3]
    assert "do not retain" not in (login.root(1) / master_login_history.FILENAME).read_text()


@pytest.mark.feature("master-login-coverage")
def test_a_running_refusal_record_retries_even_after_the_inbox_item_was_delivered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slot()
    agent = AgentRecord(name=NAME, lane="master", task="", pane_id="p1", harness="claude")
    pane = Pane(SCREEN.format(reason="Login expired"))
    write = master_login_history.atomic_write
    monkeypatch.setattr(master_login_history, "atomic_write", Mock(side_effect=OSError("disk unavailable")))
    login_screens.step([("rig", agent)], pane, NOW, Mock(return_value=True))
    monkeypatch.setattr(master_login_history, "atomic_write", write)
    login_screens.step([("rig", agent)], pane, NOW + 1, Mock(return_value=True))
    assert [row["at"] for row in master_login_history.rows(login.root(1), 1)] == [NOW]


@pytest.mark.feature("master-login-coverage")
def test_a_working_pane_or_unknown_slot_never_records_a_refusal() -> None:
    agent = AgentRecord(name=NAME, lane="master", task="", pane_id="p1", harness="claude")
    login_screens.step([("rig", agent)], Pane(SCREEN.format(reason="Login expired")), NOW, Mock(return_value=True))
    slot()
    login_screens.step([("rig", agent)], Pane("Working normally"), NOW + 1, Mock(return_value=True))
    assert master_login_history.rows(login.root(1), 1) == []


@pytest.mark.feature("master-login-coverage")
def test_restarting_every_five_minutes_does_not_restart_the_hour(tmp_path: Path) -> None:
    for minute in range(0, 181, 5):
        master_login_history.Recorder().beat(tmp_path, now=NOW + minute * 60)
    found = master_login_history.rows(tmp_path, 1)
    assert [row["at"] for row in found if row["why"] == "hourly"] == [NOW + 3600, NOW + 7200, NOW + 10800]
    assert len([row for row in found if row["why"] == "started"]) == 37


@pytest.mark.feature("master-login-coverage")
def test_start_bursts_never_remove_the_hourly_proof_of_a_whole_day(tmp_path: Path) -> None:
    for hour in range(25):
        master_login_history.add(
            tmp_path,
            master_login_history.Row(
                at=NOW + hour * 3600,
                machine="workstation",
                event="recording",
                why="hourly",
                account="",
                sign_in_ends=0,
                access_ends=0,
            ),
        )
    for restart in range(120):
        master_login_history.add(
            tmp_path,
            master_login_history.Row(
                at=NOW + 86400 - 1 + restart / 1000,
                machine="workstation",
                event="recording",
                why="started",
                account="",
                sign_in_ends=0,
                access_ends=0,
            ),
        )
    found = master_login_history.rows(tmp_path, 1)
    assert [row["at"] for row in found if row["why"] == "hourly"] == [NOW + hour * 3600 for hour in range(25)]
    assert len([row for row in found if row["why"] == "started"]) == master_login_history.KEPT

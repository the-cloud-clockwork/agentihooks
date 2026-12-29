import json
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts import master_login_history as history
from scripts import master_login_provenance as provenance
from scripts import openbao_kv
from scripts.feature_checks import login_renewal_kept
from scripts.hive import master_login_recovery
from scripts.swarm import fresh_proof, reaper

ACCOUNT = {"emailAddress": "master@example.com"}
HELD: dict[str, object] = {
    "accessToken": "made-up-access",
    "refreshToken": "made-up-renewal",
    "refreshTokenExpiresAt": 1_799_900_000_000,
    "expiresAt": 1_798_400_000_000,
}
EMPTIED: dict[str, object] = {**HELD, "accessToken": "", "refreshToken": "", "expiresAt": 0}
KEYLESS = {key: value for key, value in HELD.items() if key != login.RENEWAL}


@pytest.fixture(autouse=True)
def ah(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(login, "machine", lambda: "workstation")
    monkeypatch.setattr(login, "renews", lambda: True)


@pytest.mark.feature("session-end-waits-login-renewal")
def test_a_retired_seat_gets_no_signal_while_a_login_renews(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = login.home(1) / ".oauth_refresh.lock"
    lock.mkdir(parents=True)
    seat = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], start_new_session=True)
    renewing: list[bool] = []
    send = reaper._signal

    def signalled(found: reaper.Targets, number: int) -> str:
        renewing.append(lock.exists())
        return send(found, number)

    monkeypatch.setattr(reaper, "_signal", signalled)
    ends = threading.Timer(0.3, lock.rmdir)
    ends.start()
    try:
        reaper.end(reaper.Targets(singles=frozenset({seat.pid})))
    finally:
        ends.join()
        seat.kill()
        seat.wait()
    assert renewing[0] is False


def _stop(monkeypatch: pytest.MonkeyPatch) -> Callable[[int, object], None]:
    handlers: dict[int, Callable[[int, object], None]] = {}
    monkeypatch.setattr(signal, "signal", handlers.__setitem__)
    master_login_recovery.outlive_stop()
    return handlers[signal.SIGTERM]


@pytest.mark.feature("login-renewal-outlives-stop")
def test_a_stop_ends_the_service_only_after_the_running_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = threading.Event()
    renewal = threading.Timer(0.3, stored.set)
    monkeypatch.setattr(master_login_recovery, "_passes", [renewal])
    renewal.start()
    with pytest.raises(SystemExit) as ended:
        _stop(monkeypatch)(signal.SIGTERM, None)
    assert stored.is_set()
    assert ended.value.code == 143


@pytest.mark.feature("login-renewal-outlives-stop")
def test_a_stop_waits_for_a_pass_that_hangs_less_than_systemd_does(monkeypatch: pytest.MonkeyPatch) -> None:
    hung = Mock()
    monkeypatch.setattr(master_login_recovery, "_passes", [hung])
    with pytest.raises(SystemExit):
        _stop(monkeypatch)(signal.SIGTERM, None)
    hung.join.assert_called_once_with(80.0)


@pytest.mark.feature("login-renewal-outlives-stop")
def test_a_stop_with_no_pass_ends_the_service_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_login_recovery, "_passes", [])
    with pytest.raises(SystemExit):
        _stop(monkeypatch)(signal.SIGTERM, None)


@pytest.mark.feature("login-renewal-outlives-stop")
def test_the_stop_waits_for_the_pass_the_keeper_started_last(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_login_recovery, "_passes", [Mock()])
    monkeypatch.setattr(master_login_recovery, "refresh", lambda environ: None)
    monkeypatch.setattr(master_login_recovery, "_recorder", Mock())
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: object())
    worker, _ = master_login_recovery.start({}, None, 0.0, 100.0)
    assert master_login_recovery._passes == [worker]


class Store:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, renewer: str) -> None:
        self.record = {"grant": json.dumps(HELD), "account": json.dumps(ACCOUNT), "renewer": renewer}
        monkeypatch.setattr(openbao_kv, "from_env", lambda environ: self)
        monkeypatch.setattr(openbao_kv, "read", lambda bao, path: (dict(self.record), 1))
        monkeypatch.setattr(openbao_kv, "update", self.update)

    def update(self, bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        self.record |= change(dict(self.record))
        return len(self.record)


def _synced(monkeypatch: pytest.MonkeyPatch, renewer: str, held_last: int) -> tuple[Store, dict[str, object]]:
    store, target = Store(monkeypatch, renewer), login.home(1)
    target.mkdir(parents=True)
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: EMPTIED}))
    provenance.recovery(login.root(1), "restored", 1, held_last, held_last)
    assert login.sync({}, 1) == login.TAKE
    return store, cast("dict[str, object]", json.loads((target / login.CREDENTIALS).read_text())[login.GRANT])


@pytest.mark.feature("refused-login-never-put-back")
def test_a_login_whose_key_was_refused_comes_back_without_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    store, held = _synced(monkeypatch, "workstation", 1_798_400_000_000)
    assert held == KEYLESS
    assert store.record["refused"] == login.digest(HELD)
    rows = [row for row in history.rows(login.root(1), 1) if row["event"] == "refused"]
    assert [(row["why"], row["access_ends"]) for row in rows] == [("renewal key", 1_798_400_000_000)]


@pytest.mark.feature("refused-login-never-put-back")
def test_a_login_renewed_since_the_file_was_emptied_comes_back_unmarked(monkeypatch: pytest.MonkeyPatch) -> None:
    store, held = _synced(monkeypatch, "workstation", 1_798_300_000_000)
    assert held == KEYLESS
    assert "refused" not in store.record


@pytest.mark.feature("refused-login-never-put-back")
def test_a_machine_that_does_not_renew_the_login_marks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    store, held = _synced(monkeypatch, "other-machine", 1_798_400_000_000)
    assert held == KEYLESS
    assert "refused" not in store.record


@pytest.mark.feature("login-renewal-outlives-stop")
@pytest.mark.parametrize(
    ("broken", "value"),
    [
        ("", None),
        ("scripts.master_claude_login.await_renewal", None),
        ("scripts.hive.master_login_recovery.outlive_stop", None),
        ("scripts.hive.daemon.unit", "[Service]\nType=simple\n"),
        ("scripts.hive.master_login_recovery.running", False),
    ],
)
def test_the_registered_check_fails_once_a_wait_is_gone(
    monkeypatch: pytest.MonkeyPatch, broken: str, value: object
) -> None:
    if broken:
        monkeypatch.setattr(broken, lambda *_, **__: value)
    assert fresh_proof.CHECKS["login-renewal-kept"] is login_renewal_kept.kept
    assert login_renewal_kept.kept() is not bool(broken)
    assert not login.root(1).exists()


@pytest.mark.feature("login-renewal-outlives-stop")
def test_the_renewal_check_marks_its_end_before_releasing_the_waiter(monkeypatch: pytest.MonkeyPatch) -> None:
    released, inspected = threading.Event(), threading.Event()

    class Ended(threading.Event):
        def is_set(self) -> bool:
            marked = super().is_set()
            inspected.set()
            return marked

    def release() -> None:
        released.set()
        assert inspected.wait(10)

    def wait() -> None:
        assert released.wait(10)

    monkeypatch.setattr(login_renewal_kept, "threading", SimpleNamespace(Event=Ended, Timer=threading.Timer))
    assert login_renewal_kept._outlasts(wait, release)

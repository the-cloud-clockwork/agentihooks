import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hooks.lifecycle import timer
from scripts.events import state
from scripts.events.redis_state import RedisStateStore
from scripts.feature_checks import login_end_warned
from scripts.host_guard import sync
from scripts.routing import login_expiry, login_schedule
from scripts.scheduler import service
from scripts.scheduler.core import Scheduler
from scripts.scheduler.lease import held
from scripts.swarm import fresh_proof
from tests.store_double import StoreDouble


@pytest.fixture
def scheduler(monkeypatch: pytest.MonkeyPatch) -> Scheduler:
    found = Scheduler(RedisStateStore(StoreDouble(), "scheduler"), machine="proof")
    monkeypatch.setattr(login_schedule, "Scheduler", lambda: found)
    monkeypatch.setattr(service, "ensure_running", Mock())
    return found


@pytest.mark.feature("master-login-expiry-warning")
def test_every_install_leaves_one_hourly_login_check_on_the_scheduler(scheduler: Scheduler) -> None:
    assert login_schedule.reconcile().startswith("[OK]")
    assert login_schedule.reconcile().startswith("[OK]")
    (live,) = [row for row in scheduler.records() if row["state"] == "active"]
    assert (live["kind"], live["owner"], live["expression"]) == ("cron", login_schedule.OWNER, "21 * * * *")
    assert [slot["reference"] for slot in live["slots"]] == ["scripts.routing.login_schedule:fire"]


@pytest.mark.feature("master-login-expiry-warning")
def test_a_due_check_runs_once_in_its_own_process_and_stays_scheduled(
    scheduler: Scheduler, monkeypatch: pytest.MonkeyPatch
) -> None:
    login_schedule.reconcile()
    started = Mock()
    monkeypatch.setattr(login_schedule.subprocess, "Popen", started)
    monkeypatch.setattr(login_schedule.shutil, "which", lambda name: f"/usr/bin/{name}")
    (live,) = scheduler.records()
    assert scheduler.run_due(now=live["due"]) == 1
    assert scheduler.run_due(now=live["due"]) == 0
    started.assert_called_once()
    assert started.call_args.args[0] == ["timeout", "300", sys.executable, "-m", "scripts.routing.login_schedule"]
    assert scheduler.get(live["id"]).state == "active"


@pytest.mark.feature("master-login-expiry-warning")
def test_a_scheduler_store_that_is_silent_never_fails_the_install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(login_schedule, "Scheduler", Mock(side_effect=state.unavailable()[0]("silent")))
    assert login_schedule.reconcile().startswith("[--]")


@pytest.mark.feature("master-login-expiry-warning")
def test_the_check_warns_each_open_swarm_and_no_ended_or_proof_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    states = {"one": "running", "two": "paused", "three": "stopped", "four": "stopping", "proof-a1b2c3-x-1": "running"}
    swarms = SimpleNamespace(slugs=lambda: list(states), config=lambda slug: SimpleNamespace(state=states[slug]))
    monkeypatch.setattr(login_schedule.store, "connect", lambda: swarms)
    warned = Mock()
    monkeypatch.setattr(login_expiry, "warn_ahead", warned)
    assert login_schedule.main() == 0
    warned.assert_called_once_with(["one", "two"])


@pytest.mark.feature("master-login-expiry-warning")
@pytest.mark.parametrize("broken", ["", "unscheduled", "silent"])
def test_the_registered_check_fails_once_the_job_or_the_warning_is_gone(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    if broken == "unscheduled":
        monkeypatch.setattr(login_schedule, "reconcile", lambda: "[--]")
    if broken == "silent":
        monkeypatch.setattr(login_expiry, "WARN_MS", 0)
    assert fresh_proof.CHECKS["login-end-warned"] is login_end_warned.warned
    assert login_end_warned.warned() is not bool(broken)


@pytest.mark.feature("master-login-expiry-warning")
def test_a_check_with_no_open_swarm_is_still_recorded_and_warns_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path(login_expiry.hooks_config.AGENTIHOOKS_HOME)
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.setattr(login_schedule.store, "connect", lambda: SimpleNamespace(slugs=lambda: []))
    monkeypatch.setattr(login_expiry.login, "logins", lambda: {2: "operatoratexample_com"})
    monkeypatch.setattr(login_expiry.login, "refresh_expires", lambda number: 1)
    monkeypatch.setattr(login_expiry.store, "connect", Mock(side_effect=AssertionError("nobody to warn")))
    assert login_schedule.main() == 0
    (row,) = json.loads((home / login_expiry.CHECK).read_text())["logins"]
    assert row == {"slot": 2, "account": "operatoratexample_com", "ends": "1970-01-01 00:00 UTC"}


@pytest.mark.feature("master-login-expiry-warning")
def test_an_install_leaves_the_schedule_alone_while_another_one_writes_it(
    scheduler: Scheduler, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(login_schedule, "LOCK_WAIT_S", 0)
    with held(scheduler.state, scheduler.name("login-check-lock"), 0):
        assert login_schedule.reconcile().startswith("[--]")
    assert scheduler.records() == []


@pytest.mark.feature("master-login-expiry-warning")
@pytest.mark.parametrize("enabled", [True, False])
def test_an_install_registers_the_login_check_whether_or_not_the_sweep_is_on(
    scheduler: Scheduler, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    monkeypatch.setattr(timer.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(timer, "_live_home", lambda: True)
    monkeypatch.setattr(timer, "install_timer", lambda python, root: "sweep")
    monkeypatch.setattr(timer, "remove_timer", lambda: "sweep")
    monkeypatch.setattr("hooks.lifecycle.reinstall.reconcile_units", lambda python, root, on: "reinstall")
    monkeypatch.setattr(sync, "reconcile", lambda home: "guard")
    assert "[OK] Master login check" in timer.reconcile_units("/venv/bin/python", "/opt/agentihooks", enabled)
    assert [row["owner"] for row in scheduler.records() if row["state"] == "active"] == [login_schedule.OWNER]

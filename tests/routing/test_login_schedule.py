import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hooks.lifecycle import timer
from scripts.events import state
from scripts.events.redis_state import RedisStateStore
from scripts.host_guard import sync
from scripts.routing import login_expiry, login_schedule
from scripts.scheduler import service
from scripts.scheduler.core import Scheduler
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
    started = Mock()
    monkeypatch.setattr(login_schedule.subprocess, "Popen", started)
    login_schedule.reconcile()
    (live,) = scheduler.records()
    assert scheduler.run_due(now=live["due"]) == 1
    assert scheduler.run_due(now=live["due"]) == 0
    started.assert_called_once()
    assert started.call_args.args[0] == [sys.executable, "-m", "scripts.routing.login_schedule"]
    assert scheduler.get(live["id"]).state == "active"


@pytest.mark.feature("master-login-expiry-warning")
def test_a_scheduler_store_that_is_silent_never_fails_the_install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(login_schedule, "Scheduler", Mock(side_effect=state.unavailable()[0]("silent")))
    assert login_schedule.reconcile().startswith("[--]")


@pytest.mark.feature("master-login-expiry-warning")
def test_the_check_warns_the_running_swarms_and_no_ended_or_proof_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    states = {"one": "running", "two": "paused", "three": "stopped", "four": "stopping", "proof-a1b2c3-x-1": "running"}
    swarms = SimpleNamespace(slugs=lambda: list(states), config=lambda slug: SimpleNamespace(state=states[slug]))
    monkeypatch.setattr(login_schedule.store, "connect", lambda: swarms)
    warned = Mock()
    monkeypatch.setattr(login_expiry, "warn_ahead", warned)
    assert login_schedule.main() == 0
    warned.assert_called_once_with(["one", "two"])


@pytest.mark.feature("master-login-expiry-warning")
def test_a_computer_with_no_running_swarm_checks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(login_schedule.store, "connect", lambda: SimpleNamespace(slugs=lambda: []))
    warned = Mock()
    monkeypatch.setattr(login_expiry, "warn_ahead", warned)
    assert login_schedule.main() == 0
    warned.assert_not_called()


@pytest.mark.feature("master-login-expiry-warning")
@pytest.mark.parametrize("enabled", [True, False])
def test_an_install_registers_the_login_check_whether_or_not_the_sweep_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    monkeypatch.setattr(timer.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(timer, "install_timer", lambda python, root: "sweep")
    monkeypatch.setattr(timer, "remove_timer", lambda: "sweep")
    monkeypatch.setattr("hooks.lifecycle.reinstall.reconcile_units", lambda python, root, on: "reinstall")
    monkeypatch.setattr(sync, "reconcile", lambda home: "guard")
    monkeypatch.setattr(login_schedule, "reconcile", lambda: "login check")
    assert "  login check" in timer.reconcile_units("/venv/bin/python", "/opt/agentihooks", enabled).splitlines()

"""An install from a private home leaves the timers of the machine as the machine's own install wrote them."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks.lifecycle import maintenance, reinstall, timer
from scripts.events.redis_state import RedisStateStore
from scripts.host_guard import sync
from scripts.routing import login_schedule
from scripts.scheduler.core import Scheduler
from tests.store_double import StoreDouble

pytestmark = [pytest.mark.unit, pytest.mark.feature("scheduler-one-per-machine-store")]


@pytest.fixture
def scheduler(monkeypatch: pytest.MonkeyPatch) -> Scheduler:
    live = Scheduler(RedisStateStore(StoreDouble(), "scheduler"), machine="proof")
    for module in (timer, reinstall):
        monkeypatch.setattr(module, "_scheduler", lambda: live)
    monkeypatch.setattr(login_schedule, "Scheduler", lambda: live)
    monkeypatch.setattr(maintenance, "load_roots", lambda: [])
    monkeypatch.setattr(sync, "reconcile", lambda home: f"guard {home}")
    monkeypatch.setattr("scripts.lifecycle.html_service.install", lambda python, root: "")
    monkeypatch.setattr("scripts.scheduler.service.ensure_running", Mock(return_value=True))
    return live


@pytest.mark.parametrize("enabled", [True, False])
def test_a_private_install_leaves_every_timer_of_the_machine_alone(
    scheduler: Scheduler, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    monkeypatch.setattr(timer, "real_home", Path.home)
    timer.reconcile_units("/venv/bin/python", "/opt/agentihooks", True)
    written = scheduler.document()
    owners = {row["owner"] for row in scheduler.records() if row["state"] == "active"}
    assert owners == {timer.UNIT, reinstall.UNIT, login_schedule.OWNER}

    monkeypatch.setattr(timer, "real_home", lambda: tmp_path / "account")
    said = timer.reconcile_units("/private/bin/python", "/private/agentihooks", enabled)
    assert scheduler.document() == written
    assert said == (
        f"[--] {Path.home()} is not the home of this account, so the timers of this machine stay as they are\n"
        f"  guard {Path.home()}"
    )

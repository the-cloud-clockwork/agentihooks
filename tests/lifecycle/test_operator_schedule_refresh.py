import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks.lifecycle import reinstall
from scripts.events.redis_state import RedisStateStore
from scripts.scheduler import Scheduler
from scripts.swarm_v2.herdr import operator_setup
from tests.store_double import StoreDouble


@pytest.mark.feature("operator-watch-schedule-upgrades")
def test_successful_reinstall_reconciles_existing_operator_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reinstall, "_pending_path", lambda: tmp_path / "pending")
    ran = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(reinstall.subprocess, "run", ran)
    assert reinstall.reinstall_once("/venv/bin/python", tmp_path, True) is True
    assert [call.args[0][3:] for call in ran.call_args_list] == [
        ["init", "--defer-profile-render"],
        ["swarm-terminal", "install", "--if-configured"],
        ["refresh-rules"],
    ]


@pytest.mark.feature("operator-watch-schedule-upgrades")
def test_failed_watch_registration_is_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pending = tmp_path / "pending"
    monkeypatch.setattr(reinstall, "_pending_path", lambda: pending)
    good = subprocess.CompletedProcess([], 0, "", "")
    ran = Mock(side_effect=[good, subprocess.CompletedProcess([], 1, "", "scheduler unavailable")])
    monkeypatch.setattr(reinstall.subprocess, "run", ran)
    assert reinstall.reinstall_once("/venv/bin/python", tmp_path, True) is False
    assert pending.exists()
    ran.side_effect = [good, good, good]
    assert reinstall.reinstall_once("/venv/bin/python", tmp_path, False) is True
    assert not pending.exists()


@pytest.mark.feature("operator-watch-schedule-upgrades")
def test_unconfigured_home_does_not_install_operator_jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installed = Mock()
    monkeypatch.setattr(operator_setup, "install", installed)
    assert operator_setup.main(["install", "--if-configured"], {}, home=tmp_path) == 0
    installed.assert_not_called()


@pytest.mark.feature("operator-watch-schedule-upgrades")
def test_reinstall_upgrades_the_recorded_schedule_with_the_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = Scheduler(RedisStateStore(StoreDouble(), "scheduler"), machine="proof")
    root, other = tmp_path / "operator", tmp_path / "other"
    with monkeypatch.context() as earlier:
        earlier.setattr(operator_setup, "JOBS", tuple(job for job in operator_setup.JOBS if job[0] != "watch"))
        operator_setup.schedule(root, machine)
        operator_setup.schedule(other, machine)
    path = root / operator_setup.FOLDER / "schedule.json"
    before = json.loads(path.read_text())
    other_jobs = json.loads((other / operator_setup.FOLDER / "schedule.json").read_text())
    assert "watch" not in before

    def install(home: Path) -> None:
        operator_setup.schedule(home, machine)

    monkeypatch.setattr(operator_setup, "install", install)
    assert operator_setup.main(["install", "--if-configured"], {}, home=root) == 0
    after = json.loads(path.read_text())
    assert machine.get(after["watch"]).state == "active"
    assert machine.get(before["sync"]).state == "cancelled"
    assert all(machine.get(other_jobs[name]).state == "active" for name in ("sync", "refresh"))
    assert operator_setup.main(["install", "--if-configured"], {}, home=root) == 0
    assert json.loads(path.read_text()) == after

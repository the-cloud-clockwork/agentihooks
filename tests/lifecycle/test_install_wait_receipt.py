from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.lifecycle import reinstall

pytestmark = pytest.mark.feature("install-ends-task-wait")
HEAD = "a" * 40


def setup_sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from hooks import config

    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(reinstall, "_commits", lambda repos: {str(repo): HEAD for repo in repos})
    monkeypatch.setattr(reinstall, "decide", lambda repo: reinstall.Decision.UP_TO_DATE)
    monkeypatch.setattr(reinstall, "runtime_moved", lambda *args: True)
    monkeypatch.setattr(reinstall, "refresh_packages", lambda *args: None)
    monkeypatch.setattr(reinstall, "reinstall_once", lambda *args: True)
    monkeypatch.setattr(reinstall, "is_clean", lambda repo: True)
    return tmp_path


@pytest.mark.feature("install-ends-task-wait")
def test_hourly_sweep_keeps_one_install_and_its_hourly_pace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup_sweep(tmp_path, monkeypatch)
    install = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "reinstall_once", install)
    reinstall.run_sweep("python", tmp_path, [tmp_path], "")
    install.assert_called_once()
    assert reinstall.CRON == "0 * * * *"
    assert len((tmp_path / "reinstall-sweep.log").read_text().splitlines()) == 1


@pytest.mark.feature("install-ends-task-wait")
def test_sweep_records_measured_boundaries_and_names_unmeasured_parts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup_sweep(tmp_path, monkeypatch)
    reinstall.run_sweep("python", tmp_path, [tmp_path], "")
    entry = json.loads((tmp_path / "reinstall-sweep.log").read_text())
    assert entry["started_at"] <= entry["ended_at"]
    assert set(entry["steps_seconds"]) >= {"repositories", "packages", "install_and_rules"}
    assert all(seconds >= 0 for seconds in entry["steps_seconds"].values())
    assert entry["revisions"] == {str(tmp_path): HEAD}
    assert set(entry["missing"]) >= {"init.seconds", "swarm_terminal.seconds", "rules_refresh.seconds"}


@pytest.mark.feature("install-ends-task-wait")
def test_a_checkout_moved_during_install_has_no_proven_revision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup_sweep(tmp_path, monkeypatch)
    heads = iter([{str(tmp_path): HEAD}, {str(tmp_path): HEAD}, {str(tmp_path): "b" * 40}])
    monkeypatch.setattr(reinstall, "_commits", lambda repos: next(heads))
    reinstall.run_sweep("python", tmp_path, [tmp_path], "")
    entry = json.loads((tmp_path / "reinstall-sweep.log").read_text())
    assert entry["revisions"] == {}
    assert "stable_installed_revision" in entry["missing"]


@pytest.mark.feature("install-ends-task-wait")
def test_receipt_delivery_failure_does_not_change_successful_install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import install_wait

    setup_sweep(tmp_path, monkeypatch)
    monkeypatch.setattr(install_wait, "publish", Mock(side_effect=RuntimeError("record unavailable")))
    outcomes = reinstall.run_sweep("python", tmp_path, [tmp_path], "")
    assert len(outcomes) == 1
    assert json.loads((tmp_path / "reinstall-sweep.log").read_text())["init"] is True


@pytest.mark.feature("install-ends-task-wait")
def test_failed_measurement_is_named_and_does_not_change_the_install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import install_wait

    setup_sweep(tmp_path, monkeypatch)
    monkeypatch.setattr(install_wait.time, "perf_counter", Mock(side_effect=RuntimeError("clock unavailable")))
    reinstall.run_sweep("python", tmp_path, [tmp_path], "")
    entry: dict[str, Any] = json.loads((tmp_path / "reinstall-sweep.log").read_text())
    assert entry["init"] is True
    assert entry["steps_seconds"] == {}
    assert "repositories.seconds" in entry["missing"]


def setup_real_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mock:
    from scripts.swarm import install_wait

    coordinator = reinstall.reinstall_once
    setup_sweep(tmp_path, monkeypatch)
    monkeypatch.setattr(reinstall, "reinstall_once", coordinator)
    monkeypatch.setattr(install_wait, "repository_url", lambda repo: "")
    monkeypatch.setattr(install_wait, "publish", Mock())
    runner = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(reinstall.subprocess, "run", runner)
    return runner


@pytest.mark.feature("install-profiles-once")
@pytest.mark.feature("install-ends-task-wait")
def test_real_install_records_each_inner_step_and_releases_measurement_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import install_wait

    runner = setup_real_install(tmp_path, monkeypatch)
    measured = install_wait.Measurement()
    monkeypatch.setattr(install_wait, "Measurement", lambda: measured)
    monkeypatch.setattr(install_wait.time, "perf_counter", Mock(side_effect=range(30)))
    reinstall.run_sweep("python", tmp_path, [tmp_path], "")
    entry = json.loads((tmp_path / "reinstall-sweep.log").read_text())
    assert entry["steps_seconds"] == {
        "repositories": 1,
        "packages": 1,
        "init": 1,
        "swarm_terminal": 1,
        "rules_refresh": 1,
        "install_and_rules": 7,
    }
    assert entry["missing"] == []
    assert [call.args[0][3:] for call in runner.call_args_list] == [
        ["init", "--defer-profile-render"],
        ["swarm-terminal", "install", "--if-configured"],
        ["refresh-rules"],
    ]
    assert all(call.kwargs["timeout"] == 600 for call in runner.call_args_list)
    assert entry["init"] is True
    assert not reinstall._pending_path().exists()
    before = measured.record()
    assert reinstall._install("python", tmp_path, "init")
    assert measured.record()["steps_seconds"] == before["steps_seconds"]


@pytest.mark.feature("install-profiles-once")
@pytest.mark.feature("install-ends-task-wait")
@pytest.mark.parametrize("failed_step", ["init", "swarm_terminal", "rules_refresh"])
@pytest.mark.parametrize("timeout", [False, True])
def test_failed_inner_step_is_measured_and_keeps_later_steps_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_step: str, timeout: bool
) -> None:
    from scripts.swarm import install_wait

    runner = setup_real_install(tmp_path, monkeypatch)
    names = ["init", "swarm_terminal", "rules_refresh"]
    count = names.index(failed_step) + 1
    failure = subprocess.TimeoutExpired("install", 600) if timeout else subprocess.CompletedProcess([], 1, "", "failed")
    runner.side_effect = [subprocess.CompletedProcess([], 0, "", "")] * (count - 1) + [failure]
    monkeypatch.setattr(install_wait.time, "perf_counter", Mock(side_effect=range(30)))
    reinstall.run_sweep("python", tmp_path, [tmp_path], "")
    entry = json.loads((tmp_path / "reinstall-sweep.log").read_text())
    assert entry["init"] is False
    assert entry["revisions"] == {}
    assert reinstall._pending_path().exists()
    assert runner.call_count == count
    assert {name: entry["steps_seconds"].get(name) for name in names} == {
        name: 1 if index < count else None for index, name in enumerate(names)
    }
    assert set(entry["missing"]) == {
        *(f"{name}.seconds" for name in names[count:]),
        "stable_installed_revision",
    }


@pytest.mark.feature("install-profiles-once")
@pytest.mark.feature("install-ends-task-wait")
def test_skipped_install_does_not_invent_inner_step_timings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = setup_real_install(tmp_path, monkeypatch)
    monkeypatch.setattr(reinstall, "runtime_moved", lambda *args: False)
    reinstall.run_sweep("python", tmp_path, [tmp_path], "")
    entry = json.loads((tmp_path / "reinstall-sweep.log").read_text())
    runner.assert_not_called()
    assert entry["init"] is None
    assert set(entry["steps_seconds"]) == {"repositories", "packages", "install_and_rules"}
    assert set(entry["missing"]) >= {"init.seconds", "swarm_terminal.seconds", "rules_refresh.seconds"}
    assert not reinstall._pending_path().exists()


@pytest.mark.feature("install-profiles-once")
@pytest.mark.feature("install-ends-task-wait")
def test_inner_measurement_clock_failure_preserves_success_and_missing_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import install_wait

    runner = setup_real_install(tmp_path, monkeypatch)
    monkeypatch.setattr(install_wait.time, "perf_counter", Mock(side_effect=RuntimeError("clock unavailable")))
    reinstall.run_sweep("python", tmp_path, [tmp_path], "")
    entry = json.loads((tmp_path / "reinstall-sweep.log").read_text())
    assert runner.call_count == 3
    assert entry["init"] is True
    assert entry["steps_seconds"] == {}
    assert set(entry["missing"]) >= {"init.seconds", "swarm_terminal.seconds", "rules_refresh.seconds"}
    assert not reinstall._pending_path().exists()

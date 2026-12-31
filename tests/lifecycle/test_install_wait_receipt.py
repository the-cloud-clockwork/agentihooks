from __future__ import annotations

import json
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

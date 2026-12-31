from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import hive_reading_survives_dead_drive
from scripts.feature_checks.registered.hive_reading_survives_dead_drive import check
from scripts.hive import headroom


@pytest.mark.feature("hive-reading-survives-dead-drive")
def test_fresh_check_publishes_all_other_figures_and_keeps_resource_refusals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_AGENT_CPU", "1000")
    assert check()


@pytest.mark.feature("hive-reading-survives-dead-drive")
def test_fresh_check_detects_the_original_unreadable_windows_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def original_free_gb(root: Path, *args: Any, **kwargs: Any) -> int:
        while not root.is_dir():
            root = root.parent
        return (
            min(headroom.shutil.disk_usage(target).free for target in (root, headroom.WINDOWS) if target.is_dir())
            // 2**30
        )

    monkeypatch.setattr(headroom, "_free_gb", original_free_gb)
    assert not hive_reading_survives_dead_drive.holds()


@pytest.mark.feature("hive-reading-survives-dead-drive")
def test_fresh_check_refuses_an_invented_clean_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hive_reading_survives_dead_drive, "reading", lambda _failure: None)
    assert not check()

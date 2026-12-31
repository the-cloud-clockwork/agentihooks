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
@pytest.mark.parametrize("operation", ["stat", "usage", "access", "listdir", "readlink"])
def test_fresh_check_detects_any_windows_access(monkeypatch: pytest.MonkeyPatch, operation: str) -> None:
    original = headroom._free_gb

    def windows_free_gb(root: Path, *args: Any, **kwargs: Any) -> int:
        if operation == "stat":
            Path("/mnt/c/Windows").stat()
        elif operation == "usage":
            headroom.shutil.disk_usage(Path("/mnt/c"))
        elif operation == "access":
            headroom.os.access("/mnt/c/Windows", headroom.os.F_OK)
        elif operation == "listdir":
            headroom.os.listdir("/mnt/c")
        else:
            headroom.os.readlink("/mnt/c/Windows")
        return original(root, *args, **kwargs)

    monkeypatch.setattr(headroom, "_free_gb", windows_free_gb)
    assert not check()


@pytest.mark.feature("hive-reading-survives-dead-drive")
def test_fresh_check_refuses_an_invented_clean_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hive_reading_survives_dead_drive, "reading", lambda: None)
    assert not check()

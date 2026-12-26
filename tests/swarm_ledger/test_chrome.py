import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.swarm_ledger import chrome

TESTS = Path(__file__).resolve().parents[1]
OWN_LAUNCH = {
    "swarm_ledger/chrome.py": "the one launch",
    "swarm_ledger/test_artifact_sanity_coverage.py": "a test it writes into a folder of its own",
    "performance/swarm_v2/workloads/browser.py": "a load whose figures are compared with older ones",
}


class Launcher:
    def __init__(self) -> None:
        self.asked: dict[str, Any] = {}

    def launch(self, **asked: Any) -> str:
        self.asked = asked
        return "browser"


def flags_dropped(monkeypatch: pytest.MonkeyPatch, free: int) -> object:
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=free))
    monkeypatch.setattr(chrome, "MEMORY", TESTS)
    launcher = Launcher()
    playwright: Any = SimpleNamespace(chromium=launcher)
    assert str(chrome.launch(playwright)) == "browser"
    return launcher.asked.get("ignore_default_args")


@pytest.mark.feature("page-tests-chrome-shared-memory")
def test_chrome_uses_memory_from_the_least_room_on(monkeypatch: pytest.MonkeyPatch) -> None:
    assert flags_dropped(monkeypatch, chrome.ROOM) == ["--disable-dev-shm-usage"]


@pytest.mark.feature("page-tests-chrome-shared-memory")
def test_chrome_keeps_to_the_drive_one_byte_below_the_least_room(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not flags_dropped(monkeypatch, chrome.ROOM - 1)


@pytest.mark.feature("page-tests-chrome-shared-memory")
def test_chrome_keeps_to_the_drive_on_a_machine_without_the_memory_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(chrome, "MEMORY", tmp_path / "missing")
    assert chrome.in_memory() is False


@pytest.fixture
def launched() -> Iterator[None]:
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            browser = chrome.launch(pw)
        except Exception as exc:
            pytest.skip(f"no chromium: {exc}")
        yield
        browser.close()


@pytest.mark.browser
@pytest.mark.feature("page-tests-chrome-shared-memory")
def test_the_running_chrome_has_the_flag_only_where_memory_is_short(launched: None) -> None:
    lines = [path.read_bytes() for path in Path("/proc/self/task").glob("*/children")]
    pending = [pid for line in lines for pid in line.decode().split()]
    commands = []
    while pending:
        folder = Path("/proc") / pending.pop()
        try:
            commands.append((folder / "cmdline").read_bytes().split(b"\0"))
            for children in folder.glob("task/*/children"):
                pending += children.read_text().split()
        except OSError:
            continue
    mains = [args for args in commands if b"--headless" in args and not any(a.startswith(b"--type=") for a in args)]
    assert mains
    assert all((b"--disable-dev-shm-usage" in args) is not chrome.in_memory() for args in mains)


@pytest.mark.feature("page-tests-chrome-shared-memory")
def test_no_test_file_starts_chrome_by_itself() -> None:
    found = {
        str(path.relative_to(TESTS))
        for path in TESTS.rglob("*.py")
        if path != Path(__file__) and re.search(r"\bchromium\.launch\(", path.read_text())
    }
    assert found == set(OWN_LAUNCH)

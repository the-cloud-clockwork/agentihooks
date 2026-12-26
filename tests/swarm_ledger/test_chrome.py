import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.swarm_ledger import chrome
from tests.swarm_ledger.ledger_page import chromium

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


def flags_dropped(monkeypatch: pytest.MonkeyPatch, free: int) -> list[str] | None:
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


def child_commands() -> list[list[bytes]]:
    """The arguments of every process below this one."""
    commands: list[list[bytes]] = []
    pending = [Path("/proc/self")]
    while pending:
        folder = pending.pop()
        try:
            commands.append((folder / "cmdline").read_bytes().split(b"\0"))
            for children in folder.glob("task/*/children"):
                pending += [Path("/proc", pid) for pid in children.read_text().split()]
        except OSError:
            continue
    return commands[1:]


@pytest.mark.browser
@pytest.mark.feature("page-tests-chrome-shared-memory")
def test_the_running_chrome_has_the_flag_only_where_memory_is_short() -> None:
    flagged = not chrome.in_memory()
    with chromium():
        commands = child_commands()
    mains = [args for args in commands if b"--headless" in args and b"--type=" not in b" ".join(args)]
    assert mains
    assert [chrome.DRIVE_FLAG.encode() in args for args in mains] == [flagged] * len(mains)


@pytest.mark.feature("page-tests-chrome-shared-memory")
def test_no_test_file_starts_chrome_by_itself() -> None:
    found = {
        str(path.relative_to(TESTS))
        for path in TESTS.rglob("*.py")
        if path != Path(__file__) and re.search(r"\bchromium\s*\.\s*launch\w*\s*\(", path.read_text())
    }
    assert found == set(OWN_LAUNCH)

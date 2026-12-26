"""The shared MCP server answers a tool call from one state of its code after a pull changed the files under it."""

import asyncio
import os
import shutil
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from hooks import config
from hooks.mcp import _current
from scripts.feature_checks import mcp_changed_code
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]
WAIT = 30


@pytest.fixture
def pulled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The file of a project module this process loaded."""
    file = tmp_path / "pulled.py"
    file.write_text("")
    module = ModuleType("scripts.pulled")
    module.__file__ = str(file)
    monkeypatch.setitem(sys.modules, "scripts.pulled", module)
    return file


def _changed() -> bool:
    return "scripts.pulled" in _current.changed_modules()


@pytest.mark.feature("mcp-server-one-code-state")
def test_a_file_nobody_touched_since_the_start_is_no_change(monkeypatch: pytest.MonkeyPatch, pulled: Path) -> None:
    os.utime(pulled, (time.time() + 3600, time.time() + 3600))
    monkeypatch.setattr(_current, "STARTED", pulled.stat().st_ctime)
    assert not _changed()


@pytest.mark.feature("mcp-server-one-code-state")
def test_a_copy_that_keeps_its_old_date_and_a_removed_file_are_changes(
    monkeypatch: pytest.MonkeyPatch, pulled: Path
) -> None:
    monkeypatch.setattr(_current, "STARTED", time.time() - 60)
    os.utime(pulled, (0, 0))
    assert _changed()
    monkeypatch.setattr(_current, "STARTED", float("inf"))
    assert not _changed()
    pulled.unlink()
    assert _changed()


@pytest.fixture
def noted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The file of a loaded project module the start of the server noted, dated long before it."""
    file = tmp_path / "scripts" / "pulled.py"
    file.parent.mkdir()
    file.write_text("old")
    os.utime(file, (1, 1))
    module = ModuleType("scripts.pulled")
    module.__file__ = str(file)
    monkeypatch.setitem(sys.modules, "scripts.pulled", module)
    monkeypatch.setattr(_current, "FOUND", {})
    monkeypatch.setattr(_current, "STARTED", time.time() - 60)
    _current.remember(tmp_path)
    return file


@pytest.mark.feature("mcp-server-one-code-state")
def test_a_hard_link_added_to_or_removed_from_a_file_the_start_noted_is_no_change(noted: Path) -> None:
    link = noted.with_name("linked.py")
    link.hardlink_to(noted)
    assert not _changed()
    link.unlink()
    assert not _changed()


@pytest.mark.feature("mcp-server-one-code-state")
@pytest.mark.parametrize("change", ["write", "older copy in place", "copy of the same date", "removal"])
def test_other_content_of_a_file_the_start_noted_is_a_change(noted: Path, change: str) -> None:
    if change == "write":
        noted.write_text("new")
    elif change == "older copy in place":
        noted.write_text("new")
        os.utime(noted, (0, 0))
    elif change == "copy of the same date":
        copy = noted.with_name("copy.py")
        copy.write_text("new")
        os.utime(copy, (1, 1))
        copy.replace(noted)
    else:
        noted.unlink()
    assert _changed()


@pytest.mark.feature("mcp-server-one-code-state")
def test_a_restart_that_fails_is_logged_and_the_next_call_tries_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp import Client, FastMCP

    from scripts.mcp_serving import restart

    logged: list[Any] = []
    monkeypatch.setattr(restart, "log", lambda *entry: logged.append(entry))
    monkeypatch.setattr(_current, "changed_modules", lambda: ["scripts.events.config"])
    monkeypatch.setattr(restart, "ANSWER_SECONDS", 0)

    def refused() -> None:
        raise OSError("no such interpreter")

    async def play() -> None:
        mcp: FastMCP[Any] = FastMCP("probe", middleware=[restart.OneCodeState(refused)])
        async with Client(mcp) as client:
            for tries in (1, 2):
                await client.call_tool_mcp("absent", {})
                deadline = time.monotonic() + WAIT
                while len(logged) < tries and time.monotonic() < deadline:
                    await asyncio.sleep(0.01)

    asyncio.run(play())
    assert [entry[1] for entry in logged] == [{"error": "no such interpreter"}] * 2


@pytest.mark.feature("mcp-server-one-code-state")
def test_the_server_restarts_once_and_only_after_the_calls_in_flight(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp import Client, FastMCP

    from scripts.mcp_serving import restart

    changed: list[str] = []
    replaced: list[int] = []
    monkeypatch.setattr(_current, "changed_modules", lambda: changed)
    monkeypatch.setattr(restart, "ANSWER_SECONDS", 0)

    async def play() -> tuple[list[Any], list[int], Any]:
        entered, release, left = asyncio.Event(), asyncio.Event(), asyncio.Event()

        def replace() -> None:
            replaced.append(1)
            left.set()

        mcp: FastMCP[Any] = FastMCP("probe", middleware=[restart.OneCodeState(replace)], mask_error_details=True)

        @mcp.tool
        async def slow() -> str:
            entered.set()
            await release.wait()
            return "finished"

        async with Client(mcp) as client:
            running = asyncio.create_task(client.call_tool_mcp("slow", {}))
            await asyncio.wait_for(entered.wait(), WAIT)
            changed.append("scripts.events.config")
            refused = [await client.call_tool_mcp("slow", {}) for _ in range(2)]
            await asyncio.sleep(0.1)
            early = list(replaced)
            release.set()
            finished = await asyncio.wait_for(running, WAIT)
            await asyncio.wait_for(left.wait(), WAIT)
        return refused, early, finished

    refused, early, finished = asyncio.run(play())
    assert [answer.content[0].text for answer in refused] == [restart.RESTARTING] * 2
    assert early == []
    assert finished.content[0].text == "finished"
    assert replaced == [1]


@pytest.mark.feature("mcp-server-one-code-state")
def test_the_new_process_runs_the_same_command_without_the_values_read_from_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.mcp_serving import restart

    ran: list[tuple[str, list[str], dict[str, str]]] = []
    monkeypatch.setattr(os, "execve", lambda *call: ran.append(call))
    monkeypatch.setattr(sys, "orig_argv", ["python", "-m", "hooks.mcp"])
    monkeypatch.setattr(config, "_FILE_OWNED_KEYS", {"FROM_A_FILE"})
    monkeypatch.setenv("FROM_A_FILE", "old")
    monkeypatch.setenv("FROM_THE_SUPERVISOR", "kept")
    restart.replace_process()
    [(program, command, environ)] = ran
    assert (program, command) == (sys.executable, [sys.executable, "-m", "hooks.mcp"])
    assert "FROM_A_FILE" not in environ
    assert environ["FROM_THE_SUPERVISOR"] == "kept"


@pytest.mark.feature("mcp-server-one-code-state")
def test_a_call_after_a_pull_says_the_server_restarts_and_the_next_ones_run_the_new_code() -> None:
    first, later = mcp_changed_code.replayed()
    assert "cannot import name" not in first
    assert "the server restarts" in first
    assert len(first.splitlines()) == 1
    assert later


@pytest.mark.feature("mcp-server-one-code-state")
def test_another_process_writes_the_copy_and_removes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "copytree", None)
    with mcp_changed_code.copied() as home:
        for file in (mcp_changed_code.LOADED_AT_START, mcp_changed_code.LOADED_BY_THE_CALL):
            assert (home / "project" / file).read_bytes() == (mcp_changed_code.ROOT / file).read_bytes()
            assert not (home / "project" / file).is_symlink()
        assert not list(home.rglob("__pycache__"))
    assert not home.exists()


@pytest.mark.feature("mcp-server-one-code-state")
def test_a_copy_that_cannot_be_made_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_changed_code, "PACKAGES", ("absent",))
    with pytest.raises(RuntimeError, match="copy"), mcp_changed_code.copied():
        pass


@pytest.mark.feature("mcp-server-one-code-state")
def test_the_registered_check_fails_on_a_server_that_sees_no_change(monkeypatch: pytest.MonkeyPatch) -> None:
    copied = mcp_changed_code.copied

    @contextmanager
    def blind() -> Generator[Path]:
        with copied() as home:
            with (home / "project/hooks/mcp/_current.py").open("a") as file:
                file.write("\n\ndef changed_modules() -> list[str]:\n    return []\n")
            yield home

    monkeypatch.setattr(mcp_changed_code, "copied", blind)
    assert mcp_changed_code.one_state() is False


@pytest.mark.feature("mcp-server-one-code-state")
@pytest.mark.parametrize(
    ("answers", "holds"),
    [
        (("it changed, so the server restarts", True), True),
        (("it changed, so the server restarts", False), False),
        (("cannot import name", True), False),
    ],
)
def test_the_registered_check_needs_the_line_and_the_later_answer(
    monkeypatch: pytest.MonkeyPatch, answers: tuple[str, bool], holds: bool
) -> None:
    monkeypatch.setattr(mcp_changed_code, "replayed", lambda: answers)
    assert fresh_proof.CHECKS["mcp-server-changed-code"]() is holds


@pytest.mark.feature("mcp-server-one-code-state")
@pytest.mark.parametrize("notes", [True, False])
def test_the_registered_link_check_fails_on_a_server_that_notes_no_file(
    monkeypatch: pytest.MonkeyPatch, notes: bool
) -> None:
    copied = mcp_changed_code.copied

    @contextmanager
    def forgetful() -> Generator[Path]:
        with copied() as home:
            with (home / "project/hooks/mcp/_current.py").open("a") as file:
                file.write("\n\ndef remember() -> None:\n    return None\n")
            yield home

    if not notes:
        monkeypatch.setattr(mcp_changed_code, "copied", forgetful)
    assert fresh_proof.CHECKS["mcp-server-hard-link"]() is notes

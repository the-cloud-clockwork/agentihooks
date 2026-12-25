"""The shared MCP server answers a tool call from one state of its code after a pull changed the files under it."""

import asyncio
import os
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from hooks import config
from hooks.mcp import _current, _restart
from scripts.feature_checks import mcp_changed_code
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]
WAIT = 30


def _loaded(monkeypatch: pytest.MonkeyPatch, file: Path, age: float) -> None:
    """A project module this process loaded, whose file was written age seconds after the server started."""
    file.write_text("")
    os.utime(file, (_current.STARTED + age, _current.STARTED + age))
    module = ModuleType("scripts.pulled")
    module.__file__ = str(file)
    monkeypatch.setitem(sys.modules, "scripts.pulled", module)


@pytest.mark.feature("mcp-server-one-code-state")
@pytest.mark.parametrize(("age", "changed"), [(-5, False), (5, True), (3600, False)])
def test_only_a_file_written_between_the_start_and_now_changed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, age: float, changed: bool
) -> None:
    monkeypatch.setattr(_current, "STARTED", time.time() - 60)
    _loaded(monkeypatch, tmp_path / "pulled.py", age)
    assert ("scripts.pulled" in _current.changed_modules()) is changed


@pytest.mark.feature("mcp-server-one-code-state")
def test_the_server_restarts_once_and_only_after_the_calls_in_flight(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp import Client, FastMCP

    changed: list[str] = []
    replaced: list[int] = []
    monkeypatch.setattr(_current, "changed_modules", lambda: changed)
    monkeypatch.setattr(_restart, "ANSWER_SECONDS", 0)

    async def play() -> tuple[list[Any], list[int], Any]:
        entered, release, left = asyncio.Event(), asyncio.Event(), asyncio.Event()

        def replace() -> None:
            replaced.append(1)
            left.set()

        mcp: FastMCP[Any] = FastMCP("probe", middleware=[_restart.OneCodeState(replace)], mask_error_details=True)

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
    assert [answer.content[0].text for answer in refused] == [_restart.RESTARTING] * 2
    assert early == []
    assert finished.content[0].text == "finished"
    assert replaced == [1]


@pytest.mark.feature("mcp-server-one-code-state")
def test_the_new_process_runs_the_same_command_without_the_values_read_from_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[tuple[str, list[str], dict[str, str]]] = []
    monkeypatch.setattr(os, "execve", lambda *call: ran.append(call))
    monkeypatch.setattr(sys, "orig_argv", ["python", "-m", "hooks.mcp"])
    monkeypatch.setattr(config, "_FILE_OWNED_KEYS", {"FROM_A_FILE"})
    monkeypatch.setenv("FROM_A_FILE", "old")
    monkeypatch.setenv("FROM_THE_SUPERVISOR", "kept")
    _restart.replace_process()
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

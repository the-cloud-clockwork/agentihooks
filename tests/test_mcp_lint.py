"""The lint of the shared MCP server: a planted fault and a clean case for each rule, and the server as shipped."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from hooks.mcp._tools import tool
from scripts import mcp_client, mcp_lint

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

SENTENCE = "Read one document at a time."


@pytest.mark.parametrize(
    "line",
    ["from mcp.server.fastmcp import FastMCP", "import mcp.server.fastmcp", "from mcp.server import fastmcp"],
)
@pytest.mark.feature("mcp-server-lint")
def test_an_import_of_the_old_server_is_a_fault(line: str) -> None:
    assert mcp_lint.source_faults("planted.py", line) == ["planted.py imports the old server mcp.server.fastmcp"]


@pytest.mark.feature("mcp-server-lint")
@pytest.mark.parametrize("line", ["server._tool_manager.tools", 'getattr(server, "_tool_manager", None)'])
def test_a_reach_into_a_private_manager_is_a_fault(line: str) -> None:
    assert mcp_lint.source_faults("planted.py", line) == ["planted.py reaches into the private _tool_manager"]


@pytest.mark.feature("mcp-server-lint")
def test_a_module_on_the_public_server_is_clean() -> None:
    assert mcp_lint.source_faults("clean.py", "from fastmcp import FastMCP\nFastMCP('x').list_tools()") == []


@pytest.mark.feature("mcp-server-lint")
def test_instructions_over_their_limit_are_a_fault() -> None:
    text = f"{SENTENCE}\n\n" + "x" * (2_001 - len(SENTENCE) - 2)
    assert mcp_lint.instruction_faults("planted", text) == ["planted says 2001 characters of instructions, over 2000"]
    assert mcp_lint.instruction_faults("clean", text[:-1]) == []


@pytest.mark.parametrize("opening", ["x" * 512 + ".", "Read one document at a", ""])
@pytest.mark.feature("mcp-server-lint")
def test_an_opening_that_does_not_end_on_a_sentence_in_time_is_a_fault(opening: str) -> None:
    assert mcp_lint.instruction_faults("planted", f"{opening}\n\nMore.") == [
        "planted opens its instructions with no whole sentence within 512 characters"
    ]


@pytest.mark.feature("mcp-server-lint")
def test_an_opening_of_exactly_the_limit_is_clean() -> None:
    assert mcp_lint.instruction_faults("clean", "x" * 511 + ".") == []


@pytest.mark.feature("mcp-server-lint")
async def test_a_blocking_registration_is_a_fault() -> None:
    def register(mcp: Any) -> None:
        @mcp.tool(output_schema=None)
        def slow() -> str:
            return "late"

    assert await mcp_lint.registration_faults("planted", register) == ["planted registers slow as a blocking function"]


@pytest.mark.feature("mcp-server-lint")
async def test_a_long_first_docstring_paragraph_is_a_fault() -> None:
    def described(size: int) -> Any:
        def run() -> str:
            return ""

        run.__doc__ = "x" * size + "\n\nA second paragraph " + "y" * 2_000
        return lambda mcp: tool(mcp)(run)

    assert await mcp_lint.registration_faults("planted", described(1_025)) == [
        "planted tool run opens its docstring with 1025 characters, over 1024"
    ]
    assert await mcp_lint.registration_faults("clean", described(1_024)) == []


@pytest.mark.parametrize("name", ["note_read", "note_list", "note_show", "note_status", "note_lookup"])
@pytest.mark.feature("mcp-server-lint")
async def test_a_reader_without_the_read_only_hint_is_a_fault(name: str) -> None:
    def run() -> str:
        return ""

    planted = await mcp_lint.registration_faults("planted", lambda mcp: tool(mcp, name=name)(run))
    clean = await mcp_lint.registration_faults("clean", lambda mcp: tool(mcp, reads=True, name=name)(run))
    assert planted == [f"planted tool {name} only reads by its name and carries no read only hint"]
    assert clean == []


@pytest.mark.feature("mcp-server-lint")
async def test_a_server_that_replaces_tools_and_shows_errors_has_both_faults() -> None:
    from fastmcp import FastMCP

    assert await mcp_lint.server_faults(lambda: FastMCP("planted", mask_error_details=False)) == [
        "the server shows a caller the detail of an unexpected error",
        "the server takes a second tool of one name without an error",
    ]
    clean = FastMCP("clean", mask_error_details=True, on_duplicate="error")
    assert await mcp_lint.server_faults(lambda: clean) == []


@pytest.mark.feature("mcp-server-lint")
async def test_the_shipped_server_has_no_fault() -> None:
    assert await mcp_lint.faults() == []


def test_tool_package_is_discovered_and_linted() -> None:
    from hooks.mcp.tools import CATEGORY_MODULES
    from scripts import mcp_lint

    found = mcp_lint.discovered()
    for name in ("channels", "conditions", "enforcement", "scheduler"):
        assert CATEGORY_MODULES[name] in found
    assert mcp_lint.ROOT / "hooks" / "mcp" / "tools" / "__init__.py" in mcp_lint._files(mcp_lint.SOURCES)


@pytest.mark.feature("mcp-server-lint")
async def test_a_registered_tool_runs_off_the_event_loop() -> None:
    from fastmcp import Client, FastMCP

    def where() -> str:
        return str(threading.get_ident())

    server: FastMCP[Any] = FastMCP("threads")
    assert tool(server)(where) is where
    async with Client(server) as client:
        [thread] = mcp_client.texts(await client.call_tool_mcp("where", {}))
    assert thread != str(threading.get_ident())

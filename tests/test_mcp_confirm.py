"""The question before a tool clears everything: asked over both protocols, refused where nobody can answer."""

import json
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

import pytest

from hooks.context import enforcement
from tests import test_mcp_http

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

url = test_mcp_http.url
state = test_mcp_http.state
loaded_file = test_mcp_http.loaded_file

REFUSED = {"success": False, "error": "needs the operator; refused"}
NEWEST = "2026-07-28"
MODES = ("legacy", "auto")
Handler = Callable[..., Awaitable[Any]]
Action = Literal["accept", "decline", "cancel"]


class Asked:
    """A user who gives one answer to every question and keeps what they were asked."""

    def __init__(self, action: Action, value: bool = True) -> None:
        self.action: Action = action
        self.value = value
        self.questions: list[str] = []

    async def __call__(self, message: str, *_details: object) -> Any:
        from fastmcp.client.elicitation import ElicitResult

        self.questions.append(message)
        content = {"value": self.value} if self.action == "accept" else None
        return ElicitResult(action=self.action, content=content)


async def _clear(user: Handler | None, mode: str, **arguments: Any) -> dict[str, Any]:
    from fastmcp import Client

    from hooks.mcp import build_server
    from scripts import mcp_client

    async with Client(build_server(["enforcement"]), mode=mode, elicitation_handler=user) as client:
        assert (client.protocol_version == NEWEST) is (mode == "auto")
        return json.loads(mcp_client.texts(await client.call_tool_mcp("enforcement_clear", arguments))[0])


@pytest.fixture
def held() -> list[str]:
    """Two enforcements that stand, one of them tagged."""
    ids = [enforcement.add_enforcement("read the plan", 5), enforcement.add_enforcement("land on dev", 5, tag="lane")]
    return [str(found) for found in ids]


def _standing() -> list[str]:
    return [entry["id"] for entry in enforcement.list_enforcements()]


@pytest.mark.feature("mcp-clear-all-asks-first")
@pytest.mark.parametrize("mode", MODES)
async def test_clearing_all_enforcements_asks_once_and_clears_on_a_yes(mode: str, held: list[str]) -> None:
    user = Asked("accept")
    assert await _clear(user, mode) == {"success": True, "cleared": len(held)}
    assert len(user.questions) == 1 and "all enforcements" in user.questions[0]
    assert _standing() == []


@pytest.mark.feature("mcp-clear-all-asks-first")
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("user", [("decline", True), ("cancel", True), ("accept", False)])
async def test_any_answer_but_a_yes_clears_nothing(mode: str, user: tuple[Action, bool], held: list[str]) -> None:
    asked = Asked(*user)
    reply = await _clear(asked, mode)
    assert reply["success"] is False and "nothing was done" in reply["error"]
    assert len(asked.questions) == 1
    assert _standing() == held


@pytest.mark.feature("mcp-clear-all-asks-first")
@pytest.mark.parametrize("mode", MODES)
async def test_a_client_that_cannot_ask_its_user_is_refused(mode: str, held: list[str]) -> None:
    assert await _clear(None, mode) == REFUSED
    assert _standing() == held


@pytest.mark.feature("mcp-clear-all-asks-first")
@pytest.mark.parametrize("mode", MODES)
async def test_clearing_by_id_or_tag_asks_nothing(mode: str, held: list[str]) -> None:
    user = Asked("decline")
    assert await _clear(user, mode, tag="lane") == {"success": True, "cleared": 1}
    assert await _clear(user, mode, enforcement_id=held[0]) == {"success": True, "cleared": 1}
    assert user.questions == []


@pytest.mark.feature("mcp-clear-all-asks-first")
@pytest.mark.parametrize("mode", MODES)
async def test_the_question_names_the_repository_it_clears(mode: str, tmp_path: Path, held: list[str]) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    repo = str(tmp_path / "repo")
    enforcement.add_enforcement("only here", 5, local=True, cwd=repo)
    user = Asked("accept")
    assert await _clear(user, mode, local=True, cwd=repo) == {"success": True, "cleared": 1}
    assert len(user.questions) == 1 and repo in user.questions[0]
    assert _standing() == held


@pytest.mark.feature("mcp-clear-all-asks-first")
@pytest.mark.parametrize(("mode", "answered"), [("legacy", False), ("auto", True)])
async def test_the_shared_server_asks_on_the_newest_protocol_and_refuses_the_older_one(
    url: str, state: Path, mode: str, answered: bool
) -> None:
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    from scripts import mcp_client

    user = Asked("accept")

    async def call(client: Any, tool: str, **arguments: Any) -> dict[str, Any]:
        return json.loads(mcp_client.texts(await client.call_tool_mcp(tool, arguments))[0])

    async with Client(StreamableHttpTransport(url), mode=mode, elicitation_handler=user) as client:
        assert (await call(client, "enforcement_set", message="read the plan"))["success"] is True
        reply = await call(client, "enforcement_clear")
        left = (await call(client, "enforcement_list"))["count"]
    assert reply == ({"success": True, "cleared": 1} if answered else REFUSED)
    assert (len(user.questions), left) == ((1, 0) if answered else (0, 1))


@pytest.mark.feature("mcp-clear-all-asks-first")
@pytest.mark.parametrize("mode", MODES)
async def test_an_answer_counts_only_for_the_question_it_was_given_to(mode: str) -> None:
    from fastmcp import Client, Context, FastMCP

    from hooks.mcp import _confirm
    from scripts import mcp_client

    server: FastMCP[Any] = FastMCP("probe")

    @server.tool(output_schema=None)
    async def ask(ctx: Context) -> Any:
        try:
            first = await _confirm.confirm(ctx, "First?")
            return str([first, await _confirm.confirm(ctx, "Second?")])
        except _confirm.Unanswered as waiting:
            return waiting.question

    user = Asked("accept")
    async with Client(server, mode=mode, elicitation_handler=user, input_required_max_rounds=3) as client:
        if mode == "legacy":
            assert mcp_client.texts(await client.call_tool_mcp("ask", {})) == ["[True, True]"]
        else:
            with pytest.raises(Exception, match="round"):
                await client.call_tool_mcp("ask", {})
    assert user.questions[:2] == ["First?", "Second?"]

"""The fresh session check that the tool server lists every tool at its first question and loads no proxy client."""

import pytest

from scripts.feature_checks import mcp_lean_start
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

FAULTS = {
    "a proxy client loaded at the start": "import fastmcp.server.providers.proxy\n",
    "a tool missing from the list": "import hooks.mcp\nhooks.mcp._resolve_categories = lambda: ['doctrine']\n",
    "a server that does not start": "raise SystemExit(1)\n",
}


@pytest.mark.feature("mcp-server-lean-start")
def test_the_registered_check_holds() -> None:
    assert fresh_proof._observe("mcp-server-lean-start") is True


@pytest.mark.feature("mcp-server-lean-start")
@pytest.mark.parametrize(("listed", "expected"), [(["one", "shared"], True), (["one", "shared", "shared"], False)])
def test_shared_category_tools_are_listed_once(
    monkeypatch: pytest.MonkeyPatch, listed: list[str], expected: bool
) -> None:
    monkeypatch.setattr(
        mcp_lean_start,
        "first_list",
        lambda folder: {"listed": listed, "offered": {"one": ["one", "shared"], "two": ["shared"]}, "client": []},
    )
    assert mcp_lean_start.lean() is expected


@pytest.mark.feature("mcp-server-lean-start")
@pytest.mark.parametrize("fault", FAULTS)
def test_the_registered_check_fails_on_each_planted_fault(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    monkeypatch.setattr(mcp_lean_start, "FIRST_LIST", FAULTS[fault] + mcp_lean_start.FIRST_LIST)
    assert fresh_proof._observe("mcp-server-lean-start") is False

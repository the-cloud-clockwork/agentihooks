"""The shared MCP server answers a tool call from one state of its code after a pull changed the files under it."""

import pytest

from scripts.feature_checks import mcp_changed_code
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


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

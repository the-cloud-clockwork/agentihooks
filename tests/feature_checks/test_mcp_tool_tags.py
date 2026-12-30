"""The fresh session check of the tags of the shared MCP server, its swarm components and the question of a guarded tool."""

from collections.abc import Callable
from typing import Any

import pytest

from hooks.mcp import culture, enforcement
from scripts.feature_checks import mcp_tool_tags
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("mcp-swarm-visibility")
def test_the_registered_check_holds_on_the_code_as_it_is() -> None:
    assert fresh_proof.CHECKS["mcp-tool-tags"] is mcp_tool_tags.read
    assert mcp_tool_tags.read() is True
    assert mcp_tool_tags.probe() is True


def _culture_for_everyone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(culture, "SWARM", "other")


def _untagged_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enforcement, "OPERATOR", "other")


def _always_asking(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.mcp_serving.visibility import GuardedTools

    original = GuardedTools._marked

    def marked(self: Any, tool: Any) -> Any:
        found = original(self, tool)
        return found.model_copy(update={"meta": {**(found.meta or {}), "anthropic/requiresUserInteraction": True}})

    monkeypatch.setattr(GuardedTools, "_marked", marked)


def _never_asking(monkeypatch: pytest.MonkeyPatch) -> None:
    def asks(_self: Any) -> bool:
        return False

    monkeypatch.setattr("scripts.mcp_serving.visibility.GuardedTools._asks", asks)


@pytest.mark.feature("mcp-swarm-visibility")
@pytest.mark.parametrize("broken", [_culture_for_everyone, _untagged_rules, _always_asking, _never_asking])
def test_the_check_fails_once_a_tag_or_the_question_is_wrong(
    broken: Callable[[pytest.MonkeyPatch], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    broken(monkeypatch)
    assert mcp_tool_tags.probe() is False

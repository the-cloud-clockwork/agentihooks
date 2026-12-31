"""A home that names no brain connector gets no brain feed, though the brain is on, installed and full."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks.connectors import lifecycle

pytestmark = pytest.mark.unit


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Mock:
    feed = import_module("agentibrain.connector.feed")
    fetch = Mock(return_value=[feed.Entry("arcs", "Active Hot Arcs", "the arcs of the feed", severity="critical")])
    monkeypatch.setattr(feed, "fetch", fetch)
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("BRAIN_ENABLED", "true")
    monkeypatch.setenv("BRAIN_URL", "")
    return fetch


@pytest.mark.feature("brain-feed-not-injected")
@pytest.mark.parametrize("named", [False, True], ids=["not named", "named"])
def test_only_a_home_that_names_the_brain_is_told_its_feed(
    named: bool, fetched: Mock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "brain" if named else "")
    told = Mock()
    monkeypatch.setattr(lifecycle, "inject_context", told)
    for session in ("new", "helper"):
        lifecycle.start(session, str(tmp_path))
        lifecycle.prompt({"cwd": str(tmp_path), "prompt": "go"}, session)
        lifecycle.after_tool({"cwd": str(tmp_path)}, session)
    assert fetched.call_count == (2 if named else 0)
    assert ["the arcs of the feed" in call.args[0] for call in told.call_args_list] == ([True, True] if named else [])

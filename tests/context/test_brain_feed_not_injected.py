"""No session gets the brain feed, at its start or once a refresh read it again; the recall stays."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from hooks import config
from hooks.context import brain_adapter, broadcast, project_cache

pytestmark = pytest.mark.unit

FEED, RECALL = "the arcs of the feed", "the recall of the task"


class Source(brain_adapter.BrainSource):
    text = FEED

    def fetch(self) -> list[brain_adapter.BrainEntry]:
        return [brain_adapter.BrainEntry("arcs", "Active Hot Arcs", self.text, severity="critical")]


@pytest.fixture(autouse=True)
def source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Source:
    found = Source()
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(config, "BRAIN_ENABLED", True)
    monkeypatch.setattr(config, "reload_brain_env", dict)
    monkeypatch.setattr(broadcast, "BASE_CHANNELS", ("brain",))
    monkeypatch.setattr(brain_adapter, "_get_source", lambda: found)
    monkeypatch.setattr(brain_adapter, "task_recall", lambda session=None: RECALL)
    return found


@pytest.fixture
def start(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> Callable[[str], str]:
    def said(session: str) -> str:
        brain_adapter.inject_on_session_start(session, str(tmp_path))
        return capsys.readouterr().out

    return said


@pytest.mark.feature("brain-feed-not-injected")
def test_a_start_brings_the_recall_and_no_feed(start: Callable[[str], str]) -> None:
    said = start("new")
    assert FEED not in said
    assert RECALL in said


@pytest.mark.feature("brain-feed-not-injected")
def test_no_refresh_brings_the_feed(source: Source, capsys: pytest.CaptureFixture[str]) -> None:
    brain_adapter.force_refresh()
    source.text = f"{FEED}, changed"
    brain_adapter.force_refresh()
    assert FEED not in capsys.readouterr().out
    assert source.text in project_cache.feed_file().read_text()


@pytest.mark.feature("brain-feed-not-injected")
def test_the_feed_is_still_kept_on_disk(start: Callable[[str], str]) -> None:
    start("new")
    assert [row["content"] for row in json.loads(project_cache.feed_file().read_text())["entries"]] == [FEED]


@pytest.mark.feature("brain-feed-not-injected")
def test_a_refresh_tells_whether_the_feed_changed(source: Source) -> None:
    assert [brain_adapter.force_refresh(), brain_adapter.force_refresh()] == [True, False]
    source.text = "other arcs"
    assert brain_adapter.force_refresh() is True


@pytest.mark.feature("brain-feed-not-injected")
def test_the_status_names_no_missing_broadcast() -> None:
    assert not [line for line in brain_adapter.get_status()["warnings"] if "broadcast" in line]

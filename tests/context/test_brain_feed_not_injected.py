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
        broadcast.check_and_inject_broadcasts(session)
        return capsys.readouterr().out

    return said


def _refreshed(session: str) -> str:
    brain_adapter.force_refresh()
    return "\n".join(str(message["message"]) for message in broadcast.get_pretool_broadcasts(session))


@pytest.mark.feature("brain-feed-not-injected")
def test_a_start_brings_the_recall_and_no_feed(start: Callable[[str], str]) -> None:
    said = start("new")
    assert FEED not in said
    assert RECALL in said


@pytest.mark.feature("brain-feed-not-injected")
def test_no_refresh_brings_the_feed(source: Source) -> None:
    said = _refreshed("busy")
    source.text = f"{FEED}, changed"
    said += _refreshed("busy")
    assert FEED not in said
    assert source.text in project_cache.feed_file().read_text()


@pytest.mark.feature("brain-feed-not-injected")
@pytest.mark.parametrize("away", [False, True], ids=["brain there", "brain away"])
def test_an_entry_an_older_version_stored_is_gone_at_the_next_start(
    start: Callable[[str], str], monkeypatch: pytest.MonkeyPatch, away: bool
) -> None:
    stored = {"message": f"[Active Hot Arcs]\n{FEED}", "source": "brain-adapter", "persistent": True}
    channel = brain_adapter.feed_channel()
    broadcast.reconcile_channel_broadcasts(channel, [stored])
    broadcast.create_broadcast("words of an agent", channel=channel, source="agent")
    if away:
        monkeypatch.setattr(brain_adapter, "_get_source", brain_adapter.BrainSource)
    said = start("later")
    assert FEED not in said
    assert "words of an agent" in said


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

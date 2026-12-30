"""The brain feed is read when a session starts and on no tool call; the fleet panel keeps its age."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks import config, hook_manager
from hooks.context import brain_adapter, project_cache
from scripts.feature_checks import brain_feed_read
from scripts.swarm import fresh_proof, metrics_fleet

pytestmark = pytest.mark.unit

LONG_AGO = 1_000


@pytest.fixture
def fetch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Mock:
    source = Mock(fetch=Mock(return_value=[brain_adapter.BrainEntry("arcs", "Arcs", "the feed")]))
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(config, "BRAIN_ENABLED", True)
    monkeypatch.setattr(config, "BRAIN_URL", "")
    monkeypatch.setattr(config, "reload_brain_env", dict)
    monkeypatch.setattr(brain_adapter, "_get_source", lambda: source)
    monkeypatch.setattr(brain_adapter, "task_recall", Mock(return_value=None))
    monkeypatch.setattr("hooks.lifecycle.guard.pretool", Mock(return_value=None))
    return source.fetch


@pytest.mark.feature("brain-feed-read-at-start")
def test_forty_tool_calls_read_no_feed(fetch: Mock) -> None:
    for number in range(40):
        call = {"tool_name": "Unknown", "tool_input": {}, "tool_use_id": f"call-{number}"}
        hook_manager.on_pre_tool_use({"session_id": "busy", **call})
    fetch.assert_not_called()


@pytest.mark.feature("brain-feed-read-at-start")
def test_a_start_reads_the_feed_and_the_panel_takes_its_age_from_that_read(fetch: Mock, tmp_path: Path) -> None:
    assert metrics_fleet.feed_at_ms() == 0
    brain_adapter.inject_on_session_start("new", str(tmp_path))
    fetch.assert_called_once_with()
    assert metrics_fleet.feed_at_ms() == int(project_cache.feed_file().stat().st_mtime * 1000)


@pytest.mark.feature("brain-feed-read-at-start")
def test_a_start_with_the_source_away_leaves_the_kept_feed_and_its_age(fetch: Mock, tmp_path: Path) -> None:
    brain_adapter.inject_on_session_start("new", str(tmp_path))
    os.utime(project_cache.feed_file(), (LONG_AGO, LONG_AGO))
    fetch.side_effect = brain_adapter.BrainSourceUnavailable("down")
    brain_adapter.inject_on_session_start("later", str(tmp_path))
    assert fetch.call_count == 2
    assert [row["content"] for row in json.loads(project_cache.feed_file().read_text())["entries"]] == ["the feed"]
    assert metrics_fleet.feed_at_ms() == LONG_AGO * 1000


@pytest.mark.feature("brain-feed-read-at-start")
def test_the_registered_check_passes() -> None:
    assert fresh_proof.CHECKS["brain-feed-read-at-start"] is brain_feed_read.read_at_start_only
    assert brain_feed_read.read_at_start_only() is True


READS_ON_A_CALL = """
from hooks import hook_manager
from hooks.context import brain_adapter

before = hook_manager.EVENT_HANDLERS["PreToolUse"]


def reads(payload):
    brain_adapter.force_refresh()
    return before(payload)


hook_manager.EVENT_HANDLERS["PreToolUse"] = reads
"""
READS_AT_NO_START = """
from hooks.context import brain_adapter

brain_adapter.inject_on_session_start = lambda *given: False
"""
DROPS_THE_KEPT_FEED = """
from hooks.context import brain_adapter, project_cache

read = brain_adapter.force_refresh


def drops():
    if not brain_adapter._get_source().brain_dir.is_dir():
        project_cache.store_feed([])
    return read()


brain_adapter.force_refresh = drops
"""


@pytest.mark.feature("brain-feed-read-at-start")
@pytest.mark.parametrize(
    ("fault", "step"),
    [(READS_AT_NO_START, "start"), (READS_ON_A_CALL, "calls"), (DROPS_THE_KEPT_FEED, "away")],
    ids=["no start reads", "a call reads", "the kept feed is dropped"],
)
def test_the_registered_check_names_each_planted_fault(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fault: str, step: str
) -> None:
    monkeypatch.setattr(brain_feed_read, "SESSION", fault + brain_feed_read.SESSION)
    assert brain_feed_read.seen(tmp_path)[step] != brain_feed_read.EXPECTED[step]
    assert brain_feed_read.read_at_start_only() is False


HOLDS_THE_WRITER = """
from hooks import _async

_async._WORKER = '''
import time
from pathlib import Path

time.sleep(2)
with (Path.home() / "late").open("a") as late:
    late.write("written ")
''' + _async._WORKER
"""


@pytest.mark.feature("brain-feed-read-at-start")
def test_the_session_ends_after_the_last_writer_it_left_behind(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(brain_feed_read, "SESSION", HOLDS_THE_WRITER + brain_feed_read.SESSION)
    assert brain_feed_read.seen(tmp_path) == brain_feed_read.EXPECTED
    late = tmp_path / "late"
    assert late.is_file() and late.read_text().split() == ["written"] * 3

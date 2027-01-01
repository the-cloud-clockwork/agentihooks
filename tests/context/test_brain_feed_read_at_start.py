"""The brain feed is read when a session starts and on no tool call; the fleet panel keeps its age."""

from __future__ import annotations

import json
import os
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks import config, hook_manager
from hooks.connectors import brain, contract, discovery, host
from scripts import owned_launches
from scripts.feature_checks import brain_feed_read
from scripts.swarm import fresh_proof, metrics_fleet

pytestmark = pytest.mark.unit

LONG_AGO = 1_000


@pytest.fixture
def fetch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Mock:
    feed = import_module("agentibrain.connector.feed")
    fetched = Mock(return_value=[feed.Entry("arcs", "Arcs", "the feed")])
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "brain")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIBRAIN_HOME", str(tmp_path / "brain-home"))
    monkeypatch.setenv("BRAIN_ENABLED", "true")
    monkeypatch.setenv("BRAIN_URL", "")
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(feed, "fetch", fetched)
    monkeypatch.setattr("hooks.lifecycle.guard.pretool", Mock(return_value=None))
    discovery.load.cache_clear()
    return fetched


@pytest.mark.feature("brain-feed-read-at-start")
def test_forty_tool_calls_read_no_feed(fetch: Mock) -> None:
    for number in range(40):
        call = {"tool_name": "Unknown", "tool_input": {}, "tool_use_id": f"call-{number}"}
        hook_manager.on_pre_tool_use({"session_id": "busy", **call})
    fetch.assert_not_called()


@pytest.mark.feature("brain-feed-read-at-start")
def test_a_start_reads_the_feed_and_the_panel_takes_its_age_from_that_read(fetch: Mock, tmp_path: Path) -> None:
    assert metrics_fleet.feed_at_ms() == 0
    host.ask(host.Caller(None, "new", str(tmp_path), "claude"), contract.START, [brain.NAME])
    fetch.assert_called_once()
    assert metrics_fleet.feed_at_ms() == int(brain.feed_file().stat().st_mtime * 1000)


@pytest.mark.feature("brain-feed-read-at-start")
def test_a_start_with_the_source_away_leaves_the_kept_feed_and_its_age(fetch: Mock, tmp_path: Path) -> None:
    host.ask(host.Caller(None, "new", str(tmp_path), "claude"), contract.START, [brain.NAME])
    os.utime(brain.feed_file(), (LONG_AGO, LONG_AGO))
    fetch.side_effect = import_module("agentibrain.connector.source").Unavailable("down")
    host.ask(host.Caller(None, "later", str(tmp_path), "claude"), contract.START, [brain.NAME])
    assert fetch.call_count == 2
    assert [row["content"] for row in json.loads(brain.feed_file().read_text())["answer"]] == ["the feed"]
    assert metrics_fleet.feed_at_ms() == LONG_AGO * 1000


@pytest.mark.feature("brain-feed-read-at-start")
def test_the_registered_check_passes() -> None:
    assert fresh_proof.CHECKS["brain-feed-read-at-start"] is brain_feed_read.read_at_start_only
    assert brain_feed_read.read_at_start_only() is True


READS_ON_A_CALL = """
from hooks import hook_manager
from hooks.connectors import contract, host

before = hook_manager.EVENT_HANDLERS["PreToolUse"]


def reads(payload: dict[str, object]) -> object:
    host.ask(host.Caller(None, str(payload["session_id"]), str(payload.get("cwd", "")), "claude"), contract.REFRESH, ["brain"])
    return before(payload)


hook_manager.EVENT_HANDLERS["PreToolUse"] = reads
"""
READS_AT_NO_START = """
from hooks.connectors import contract, host

before = host.ask


def no_start(caller: host.Caller, facet: str, names: list[str] | None = None) -> host.Said:
    return host.Said() if facet == contract.START else before(caller, facet, names)


host.ask = no_start
"""
DROPS_THE_KEPT_FEED = """
import json
from pathlib import Path
from hooks.connectors import brain, contract, host

before = host.ask


def drops(caller: host.Caller, facet: str, names: list[str] | None = None) -> host.Said:
    result = before(caller, facet, names)
    if facet == contract.START and not (Path.home() / ".agentihooks" / "brain-feed").is_dir():
        brain.feed_file().write_text(json.dumps({"at": 0, "answer": []}))
    return result


host.ask = drops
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


LOSES_ITS_BRAIN = """
from scripts.swarm import brain_binding

brain_binding.audience = lambda environ: False
"""


@pytest.mark.feature("brain-feed-read-at-start")
def test_the_start_of_a_hive_session_tells_the_feed_once(tmp_path: Path) -> None:
    assert brain_feed_read.told_on_a_hive(tmp_path) == 1


@pytest.mark.feature("brain-feed-read-at-start")
def test_the_registered_check_fails_when_a_hive_session_is_told_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(brain_feed_read, "HIVE_SESSION", LOSES_ITS_BRAIN + brain_feed_read.HIVE_SESSION)
    assert brain_feed_read.told_on_a_hive(tmp_path) == 0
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
    recorded = owned_launches.read_records(owned_launches.state_home())
    assert "hook-helper" in {record["kind"] for record in recorded}
    late = tmp_path / "late"
    assert late.is_file() and late.read_text().split() == ["written"] * 3

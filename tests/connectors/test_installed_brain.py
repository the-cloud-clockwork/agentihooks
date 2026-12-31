"""The installed brain connector under this host: what it reads, what it tells a session and what its status warns of."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from hooks import config
from hooks.connectors import brain, contract, host
from hooks.connectors.host import Caller

pytestmark = pytest.mark.unit

URL = "http://brain.example:8080"
READ = "agentibrain.connector.source.urlopen"
FEED: dict[str, list[dict[str, Any]]] = {
    "hot_arcs": [{"id": "hot", "title": "Hot", "content": "body1", "priority": 10}],
    "inject_blocks": [{"id": "inject", "title": "Inject", "content": "body2", "priority": 9}],
    "entries": [{"id": "intent", "title": "Intent", "content": "body3", "priority": 7}],
}


@pytest.fixture(autouse=True)
def folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A session served by the installed brain, which reads this folder and knows no address."""
    feed = tmp_path / "feed"
    feed.mkdir()
    for name in ("BRAIN_URL", "BRAIN_HTTP_TOKEN", "KB_ROUTER_TOKEN", "BRAIN_MCP_URL"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", brain.NAME)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIBRAIN_HOME", str(tmp_path / "brain-home"))
    monkeypatch.setenv("BRAIN_ENABLED", "true")
    monkeypatch.setenv("BRAIN_SOURCE_PATH", str(feed))
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    return feed


def _caller(folder: Path) -> Caller:
    return Caller(None, "one", str(folder.parent), "claude")


def _says(folder: Path, method: str) -> list[str]:
    said = host.ask(_caller(folder), method, [brain.NAME])
    assert said.faults == {}
    return [text.partition("\n")[2] for _, text in said.texts]


def _status(folder: Path) -> dict[str, Any]:
    return host.status(_caller(folder), brain.NAME)["status"]


def _answers(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    response = MagicMock()
    response.__enter__.return_value = BytesIO(json.dumps(answer).encode())
    monkeypatch.setattr(READ, MagicMock(return_value=response))


@pytest.mark.feature("brain-connector-reads-the-feed")
def test_a_start_tells_the_folder_with_the_highest_priority_first(folder: Path) -> None:
    (folder / "a-notes.md").write_text("Just plain text.")
    (folder / "hot-arcs.md").write_text('---\nid: hot\ntitle: "Hot Arcs"\npriority: 10\n---\nArc content here.')
    assert _says(folder, contract.START) == ["[Hot Arcs]\nArc content here.", "[a-notes]\nJust plain text."]
    assert _status(folder)["entries"] == 2


@pytest.mark.feature("brain-connector-reads-the-feed")
def test_an_empty_folder_is_no_fault_and_a_missing_one_is(folder: Path) -> None:
    assert (_status(folder)["entries"], _status(folder)["faults"]) == (0, [])
    folder.rmdir()
    [fault] = _status(folder)["faults"]
    assert fault.startswith("the feed cannot be read: ")


@pytest.mark.feature("brain-connector-reads-the-feed")
@pytest.mark.parametrize("changed", ["severity: info\n---\nhello changed", "severity: critical\n---\nhello"])
def test_a_refresh_tells_the_feed_again_only_once_it_changed(folder: Path, changed: str) -> None:
    entry = folder / "a.md"
    entry.write_text("---\ntitle: A\nseverity: info\n---\nhello")
    assert _says(folder, contract.START) == ["[A]\nhello"]
    assert _says(folder, contract.REFRESH) == []
    entry.write_text(f"---\ntitle: A\n{changed}")
    assert _says(folder, contract.REFRESH) == [f"[A]\n{changed.rpartition(chr(10))[2]}"]


@pytest.mark.feature("brain-connector-reads-the-feed")
def test_an_address_wins_over_the_folder_and_every_part_of_its_feed_counts(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (folder / "a.md").write_text("text of the folder")
    assert _status(folder)["source"] == "folder"
    monkeypatch.setenv("BRAIN_URL", URL)
    monkeypatch.setenv("KB_ROUTER_TOKEN", "t")
    _answers(monkeypatch, FEED)
    status = _status(folder)
    assert (status["source"], status["address"], status["entries"], status["faults"]) == ("http", URL, 3, [])


@pytest.mark.feature("brain-connector-reads-the-feed")
@pytest.mark.parametrize(
    ("env", "warned"),
    [
        ({"BRAIN_HTTP_TOKEN": "t", "BRAIN_ENABLED": "false"}, "BRAIN_ENABLED is false"),
        ({}, "401"),
        ({"BRAIN_HTTP_TOKEN": "t"}, ""),
    ],
    ids=["off", "no token", "wired"],
)
def test_the_status_warns_of_a_brain_that_reaches_no_session(
    env: dict[str, str], warned: str, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in {"BRAIN_URL": URL, **env}.items():
        monkeypatch.setenv(name, value)
    _answers(monkeypatch, FEED)
    status = _status(folder)
    assert status["enabled"] is (env.get("BRAIN_ENABLED") != "false")
    assert [warned in fault for fault in status["faults"]] == ([True] if warned else [])


@pytest.mark.feature("brain-connector-reads-the-feed")
def test_an_address_that_does_not_answer_is_named(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_URL", URL)
    monkeypatch.setenv("BRAIN_HTTP_TOKEN", "t")
    monkeypatch.setattr(READ, MagicMock(side_effect=OSError("boom")))
    [fault] = _status(folder)["faults"]
    assert fault.startswith("the feed cannot be read: ")

import importlib
import json
from typing import Any

import pytest


@pytest.mark.feature("swarm-progress-data")
def test_progress_data_preserves_every_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    progress_data = importlib.import_module("scripts.swarm.progress_data")
    names = ("tasks", "freezes", "plans", "phases", "followups", "alerts")
    expected = {name: [{"id": name, "value": index}] for index, name in enumerate(names)}
    calls: list[tuple[str, str, bool]] = []

    def resource(slug: str, path: str, collection: bool = False) -> list[dict[str, Any]]:
        calls.append((slug, path, collection))
        return expected[path]

    monkeypatch.setattr(progress_data, "resource", resource)
    assert progress_data.read("example-swarm") == expected
    assert calls == [("example-swarm", name, True) for name in names]


@pytest.mark.feature("swarm-progress-data")
def test_progress_data_gives_a_blocked_task_of_an_open_phase_its_newest_agent_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    progress_data = importlib.import_module("scripts.swarm.progress_data")
    tasks = [
        {"id": "held", "state": "blocked", "phase": "now"},
        {"id": "silent", "state": "blocked", "phase": "now"},
        {"id": "working", "state": "claimed", "phase": "now"},
        {"id": "old", "state": "blocked", "phase": "past"},
    ]
    stored: dict[str, list[dict[str, Any]]] = {
        "tasks": tasks,
        "phases": [{"id": "now", "done": False}, {"id": "past", "done": True}],
        "tasks/held/comments": [
            {"by": "eng", "text": "Started"},
            {"by": "eng", "text": "Waits for the release"},
            {"by": "dispatcher", "text": "Put first in the queue"},
        ],
        "tasks/silent/comments": [{"by": "dispatcher", "text": "Put first in the queue"}],
    }

    def resource(slug: str, path: str, collection: bool = False) -> list[dict[str, Any]]:
        assert (slug, collection) == ("example-swarm", True)
        return stored[path] if "/" in path else stored.get(path, [])

    monkeypatch.setattr(progress_data, "resource", resource)
    read = progress_data.read("example-swarm")
    assert [task.get("block_note") for task in read["tasks"]] == ["Waits for the release", "", None, None]


@pytest.mark.feature("swarm-progress-data")
def test_progress_data_propagates_read_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    progress_data = importlib.import_module("scripts.swarm.progress_data")
    failure = RuntimeError("resource unavailable")

    def resource(slug: str, path: str, collection: bool = False) -> list[dict[str, Any]]:
        raise failure

    monkeypatch.setattr(progress_data, "resource", resource)
    with pytest.raises(RuntimeError) as caught:
        progress_data.read("example-swarm")
    assert caught.value is failure


@pytest.mark.feature("progress-data-command")
def test_progress_data_command_prints_the_collections_as_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    progress_data = importlib.import_module("scripts.swarm.progress_data")
    read: dict[str, list[dict[str, Any]]] = {"tasks": [{"id": "t-a", "title": "Ünïcode"}], "alerts": []}
    asked: list[str] = []

    def reader(slug: str) -> dict[str, list[dict[str, Any]]]:
        asked.append(slug)
        return read

    monkeypatch.setattr(progress_data, "read", reader)

    assert progress_data.main(["example-swarm"]) == 0

    assert asked == ["example-swarm"]
    assert json.loads(capsys.readouterr().out) == read


@pytest.mark.feature("progress-data-command")
def test_progress_data_command_runs_through_the_agentihooks_command_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    progress_data = importlib.import_module("scripts.swarm.progress_data")
    cli_delegates = importlib.import_module("scripts.cli_delegates")

    assert cli_delegates.delegated_cli(["progress-data", "example-swarm"]) is progress_data.main
    with pytest.raises(SystemExit):
        progress_data.main([])
    assert capsys.readouterr().err.startswith("usage: agentihooks progress-data [-h] slug\n")

"""The end of a turn through the connector host: who gets it, in which job, and what the brain's writer keeps of it."""

import json
import pickle
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks import config
from hooks.connectors import contract, discovery, lifecycle
from hooks.connectors.contract import Event
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake

pytestmark = pytest.mark.unit

KINDS = ("lesson", "milestone", "signal", "decision")
MESSAGE = "\n".join(f"<!-- @{kind} -->{kind} of the turn<!-- @/{kind} -->" for kind in KINDS)


class Ending(Fake):
    def stop(self, event: Event) -> None:
        self._answer(event)


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The detached jobs, each run at once with the arguments a fresh interpreter would unpickle."""
    made: list[dict[str, Any]] = []

    def run(func: Callable[..., Any], *args: Any, timeout_sec: int, task_name: str, **kwargs: Any) -> None:
        made.append({"timeout_sec": timeout_sec, "task_name": task_name})
        step, given, named = pickle.loads(pickle.dumps((func, args, kwargs)))
        step(*given, **named)

    monkeypatch.setattr("hooks._async.fork_and_call", run)
    return made


@pytest.fixture
def outbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "outbox"
    monkeypatch.setattr(config, "BRAIN_WRITER_ENABLED", True)
    monkeypatch.setattr(config, "BRAIN_WRITER_OUTBOX", str(folder))
    monkeypatch.setattr(config, "BRAIN_URL", "")
    return folder


def _written(folder: Path) -> dict[str, tuple[str, str]]:
    rows = [json.loads(path.read_text()) for path in folder.rglob("*.json")]
    return {row["type"]: (row["content"], row["session_id"]) for row in rows}


@pytest.mark.feature("connector-turn-end")
def test_a_connector_that_takes_the_end_of_a_turn_gets_it_in_a_job_of_sixty_seconds(
    home: Homes, install: Install, jobs: list[dict[str, Any]]
) -> None:
    ending, plain = Ending(), Fake()
    install(ending=ending, plain=plain)
    home({"ending": {}, "plain": {}})
    lifecycle.stop("one", "/w", "turn.jsonl", "last words")
    [event] = ending.events
    assert (event.name, event.session, event.cwd, event.target) == ("stop", "one", "/w", "claude")
    assert (event.transcript, event.message) == ("turn.jsonl", "last words")
    assert plain.events == []
    assert jobs == [{"timeout_sec": 60, "task_name": "connector-stop-ending"}]


@pytest.mark.feature("connector-turn-end")
def test_a_turn_that_left_nothing_reaches_no_connector(
    home: Homes, install: Install, jobs: list[dict[str, Any]]
) -> None:
    install(ending=Ending())
    home({"ending": {}})
    lifecycle.stop("one", "/w", "", "")
    assert jobs == []


@pytest.mark.feature("connector-turn-end")
def test_a_stop_that_takes_no_event_breaks_the_contract() -> None:
    fake = Fake()
    assert contract.faults("fake", fake) == []
    fake.stop = lambda: None  # type: ignore[attr-defined]
    assert contract.faults("fake", fake) == ["stop is not a method that takes one event"]


@pytest.mark.feature("connector-turn-end")
def test_the_brain_keeps_the_four_markers_of_a_turn(
    home: Homes, install: Install, jobs: list[dict[str, Any]], outbox: Path
) -> None:
    install(brain=Fake())
    home({"brain": {}})
    lifecycle.stop("one", "/w", "", MESSAGE)
    assert _written(outbox) == {kind: (f"{kind} of the turn", "one") for kind in KINDS}
    assert jobs == [{"timeout_sec": 60, "task_name": "connector-stop-brain"}]


@pytest.mark.feature("connector-turn-end")
def test_a_home_without_the_brain_writes_nothing(
    home: Homes, install: Install, jobs: list[dict[str, Any]], outbox: Path
) -> None:
    install(brain=Fake(), other=Fake())
    for named in (None, {"other": {}}):
        home(named)
        lifecycle.stop("one", "/w", "", MESSAGE)
    assert (jobs, _written(outbox)) == ([], {})


@pytest.mark.feature("connector-turn-end")
def test_a_brain_whose_writer_is_off_starts_no_job(
    home: Homes, install: Install, jobs: list[dict[str, Any]], outbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(brain=Fake())
    home({"brain": {}})
    monkeypatch.setattr(config, "BRAIN_WRITER_ENABLED", False)
    lifecycle.stop("one", "/w", "", MESSAGE)
    assert (jobs, _written(outbox)) == ([], {})


@pytest.mark.feature("connector-turn-end")
@pytest.mark.parametrize("named", [("brain",), ("agentibrain",), ("brain", "agentibrain")])
def test_the_brain_under_either_of_its_names_writes_once(
    named: tuple[str, ...],
    home: Homes,
    install: Install,
    jobs: list[dict[str, Any]],
    outbox: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install()
    points = {name: SimpleNamespace(name=name, value="one", load=lambda: Fake) for name in ("brain", "agentibrain")}
    monkeypatch.setattr(discovery, "installed", lambda: points)
    home({name: {} for name in named})
    lifecycle.stop("one", "/w", "", MESSAGE)
    assert len(jobs) == 1
    assert len(list(outbox.rglob("*.json"))) == len(KINDS)

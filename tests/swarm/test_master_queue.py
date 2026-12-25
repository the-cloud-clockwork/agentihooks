"""The routes by which the master seat queues a pull request it holds no claim for."""

from typing import Any

import pytest

from scripts.swarm import focused_urgent, master_queue, stall_queue

URL = "https://github.com/o/r/pull/9"
STORE, LEDGER = object(), object()


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    return []


def answer(
    monkeypatch: pytest.MonkeyPatch,
    asked: list[tuple[Any, ...]],
    stalled: dict[str, str] | None,
    task: str,
) -> None:
    monkeypatch.setattr(stall_queue, "route", lambda *args: asked.append(("stall", *args)) or stalled)
    monkeypatch.setattr(focused_urgent, "task", lambda *args: asked.append(("urgent", *args)) or task)


@pytest.mark.feature("focused-urgent-master-queue")
@pytest.mark.parametrize(("task", "context"), [("t1", {"route": "focused urgent", "task": "t1"}), ("", None)])
def test_the_focused_urgent_route_names_its_task_or_opens_nothing(
    monkeypatch: pytest.MonkeyPatch, asked: list[tuple[Any, ...]], task: str, context: dict[str, str] | None
) -> None:
    answer(monkeypatch, asked, None, task)
    assert master_queue.urgent("sw", URL, LEDGER) == context
    assert asked == [("urgent", "sw", URL, LEDGER)]


@pytest.mark.feature("focused-urgent-master-queue")
def test_the_spawn_stall_route_comes_first_and_keeps_its_name(
    monkeypatch: pytest.MonkeyPatch, asked: list[tuple[Any, ...]]
) -> None:
    stalled = {"route": "spawn stall", "task": "t2"}
    answer(monkeypatch, asked, stalled, "t1")
    assert master_queue.route(STORE, "sw", URL, LEDGER) == stalled
    assert asked == [("stall", STORE, "sw", URL, LEDGER)]


@pytest.mark.feature("focused-urgent-master-queue")
@pytest.mark.parametrize(("task", "context"), [("t1", {"route": "focused urgent", "task": "t1"}), ("", None)])
def test_with_no_spawn_stall_the_urgent_route_answers(
    monkeypatch: pytest.MonkeyPatch, asked: list[tuple[Any, ...]], task: str, context: dict[str, str] | None
) -> None:
    answer(monkeypatch, asked, None, task)
    assert master_queue.route(STORE, "sw", URL, LEDGER) == context
    assert asked == [("stall", STORE, "sw", URL, LEDGER), ("urgent", "sw", URL, LEDGER)]

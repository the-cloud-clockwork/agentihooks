"""The note index fill tick step registers with its group, lane, feature and ports."""

from importlib import import_module

import pytest

from scripts.tick import registry


@pytest.mark.feature("note-write-bounded-index")
def test_note_index_fill() -> None:
    """The note index fill step registers in group wrapper metrics on the slow lane with its feature and ports."""
    import_module("scripts.tick.steps.note_index")
    found = {step.name: step for step in registry.steps()}["note index fill"]
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper metrics",
        "slow",
        "note-write-bounded-index",
        frozenset({"host"}),
    )


@pytest.mark.feature("note-write-bounded-index")
def test_the_tick_starts_index_filling_through_the_host_port() -> None:
    from types import SimpleNamespace

    from scripts.tick.steps.note_index import _note_index_fill

    calls: list[object] = []
    tools = SimpleNamespace(host=SimpleNamespace(run=lambda request, **kwargs: calls.append(request)))
    _note_index_fill(None, {"tools": tools, "deadline": 99}.__getitem__)
    assert calls == [{"job": "note index"}]

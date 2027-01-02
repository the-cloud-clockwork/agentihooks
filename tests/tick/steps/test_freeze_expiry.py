"""The freeze expiry tick step sends one freeze_expire write through the ledger port while the ledger still stores a
row of the deleted freeze verb, and writes nothing while every row is a focus, however old or near any ends_at it
still carries from before this rule."""

from importlib import import_module
from typing import Any, cast

import pytest

from scripts.swarm import cli
from scripts.tick import registry
from scripts.tick.adapters.fakes import FakeLedger, fake_tools
from scripts.tick.deadline import Deadline

NOW = 1_700_000_000_000
EFFECTS = frozenset({"ledger"})


def _step() -> Any:
    import_module("scripts.tick.steps.freeze_expiry")
    return {step.name: step for step in registry.steps()}["freeze expiry"]


def _run(rows: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], FakeLedger]:
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    tools = fake_tools()
    values = {
        "tools": tools.for_effects(EFFECTS),
        "deadline": Deadline.after(5),
        "doc": {"freezes": rows},
        "box": {},
    }
    lines = _step().call(import_module("scripts.swarm.tick"), values.__getitem__)
    return lines, cast(FakeLedger, tools.ledger)


@pytest.mark.feature("swarm-freeze-expiry")
def test_freeze_expiry() -> None:
    """The freeze expiry step registers in group wrapper phases on the slow lane with its feature and ports."""
    found = _step()
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper phases",
        "slow",
        "swarm-freeze-expiry",
        frozenset({"ledger"}),
    )


@pytest.mark.feature("standing-entries-never-end")
def test_live_focus_rows_send_nothing_however_old_or_near_an_old_end(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {"verb": "focus", "target": "tasks/a", "at": NOW - 1, "ends_at": NOW},
        {"verb": "focus", "target": "phases/p1", "at": 0},
        {"verb": "focus", "target": "tasks/b", "at": NOW, "ends_at": NOW + 1},
    ]
    lines, ledger = _run(rows, monkeypatch)
    assert lines == []
    assert ledger.calls == []


@pytest.mark.feature("swarm-freeze-expiry")
def test_a_stored_freeze_row_is_sent_out_before_its_end_date(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {"verb": "freeze", "target": "tasks/a", "at": NOW, "ends_at": NOW + 1},
        {"verb": "focus", "target": "phases/p1", "at": NOW, "ends_at": NOW + 1},
    ]
    lines, ledger = _run(rows, monkeypatch)
    assert lines == ["ended 1 stored freeze rows: tasks/a"]
    assert [call.operation for call in ledger.calls] == ["mutate"]

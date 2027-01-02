"""A focus row of the ledger's freezes collection never ends by time: only an explicit unfreeze, or a focus that
displaces it with --only, ends one. freeze_expire drops only a stored row of the deleted freeze verb."""

from importlib import import_module
from typing import Any, cast

import pytest

from scripts.swarm_ledger import ledger_freezes
from tests.swarm_ledger.test_ledger_freezes import (
    MASTER,
    focus_on,
    freeze_ledger,  # noqa: F401
    stored_without_freezes,
    targets,
    write,
)

pytestmark = pytest.mark.unit

TEN_YEARS_MS = 10 * 365 * 24 * 60 * 60 * 1000


@pytest.mark.feature("standing-entries-never-end")
def test_a_focus_row_written_now_carries_no_ends_at() -> None:
    state, rejected = focus_on("plans/a")
    assert rejected == []
    assert "ends_at" not in state["freezes"][0]


@pytest.mark.feature("standing-entries-never-end")
@pytest.mark.parametrize("locked", [False, True])
def test_a_focus_row_with_an_old_ends_at_or_at_stays_after_freeze_expire(locked: bool) -> None:
    state, ctx = stored_without_freezes()
    old_ends_at = {"verb": "focus", "target": "plans/a", "by": MASTER, "at": 0, "ends_at": 1, "locked": locked}
    old_at = {"verb": "focus", "target": "plans/b", "by": MASTER, "at": 0, "locked": locked}
    state["freezes"] = [old_ends_at, old_at]
    ctx.at = TEN_YEARS_MS

    assert ledger_freezes.apply(state, {"op": "freeze_expire", "id": "x", "by": "swarm"}, ctx) is True

    assert state["freezes"] == [old_ends_at, old_at]


@pytest.mark.feature("standing-entries-never-end")
def test_freeze_expire_still_drops_a_stored_row_of_the_deleted_freeze_verb() -> None:
    state, ctx = stored_without_freezes()
    stored = {"verb": "freeze", "target": "plans/a", "by": MASTER, "at": ctx.at}
    kept = {"verb": "focus", "target": "plans/b", "by": MASTER, "at": 0}
    state["freezes"] = [stored, kept]
    ctx.at = TEN_YEARS_MS

    assert ledger_freezes.apply(state, {"op": "freeze_expire", "id": "x", "by": "swarm"}, ctx) is True

    assert state["freezes"] == [kept]


@pytest.mark.feature("standing-entries-never-end")
def test_unfreeze_still_ends_a_focus() -> None:
    focus_on("plans/a")

    state, rejected = write("freeze_clear", target="plans/a")

    assert rejected == []
    assert targets(state) == []


@pytest.mark.feature("standing-entries-never-end")
def test_the_tick_step_sends_no_write_for_focus_rows_however_old(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import cli as swarm_cli
    from scripts.tick import registry
    from scripts.tick.adapters.fakes import FakeLedger, fake_tools
    from scripts.tick.deadline import Deadline

    import_module("scripts.tick.steps.freeze_expiry")
    step: Any = next(s for s in registry.steps() if s.name == "freeze expiry")
    monkeypatch.setattr(swarm_cli, "now_ms", lambda: TEN_YEARS_MS)
    tools = fake_tools()
    rows = [
        {"verb": "focus", "target": "tasks/a", "at": 0, "ends_at": 1},
        {"verb": "focus", "target": "tasks/b", "at": 0},
    ]
    values = {
        "tools": tools.for_effects(frozenset({"ledger"})),
        "deadline": Deadline.after(5),
        "doc": {"freezes": rows},
        "box": {},
    }

    lines = step.call(import_module("scripts.swarm.tick"), values.__getitem__)

    assert lines == []
    assert cast(FakeLedger, tools.ledger).calls == []

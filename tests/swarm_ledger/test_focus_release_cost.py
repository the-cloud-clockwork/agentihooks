import time
from copy import deepcopy
from typing import Any

import pytest

from hooks.context import operator_words
from scripts.swarm_ledger import ledger_core, ledger_freezes

MASTER = "master@f2e3d4-0001"


def ledger(size: int) -> dict[str, Any]:
    return {
        "tasks": [
            {"id": f"t{i}", "title": f"Work item {i}", "lane": "eng", "kind": "code", "state": "open"}
            for i in range(size)
        ],
        "freezes": [
            {"verb": "focus", "target": f"tasks/t{i}", "locked": i < 5, "at": 1, "quote": ""} for i in range(size)
        ],
    }


def write(doc: dict[str, Any], target: str, message: str, verb: str = "") -> ledger_core.Context:
    operator_words.record(MASTER, message)
    ctx = ledger_core.Context(
        {"rev": 0, "stamps": {}, "members": {MASTER: {"role": "orchestrator"}}},
        int(time.time() * 1000),
        "focus-release-cost",
    )
    op = {
        "op": "freeze_set" if verb else "freeze_clear",
        "id": "write",
        "by": MASTER,
        "target": target,
        "quote": message,
    }
    if verb:
        op["verb"] = verb
    ledger_freezes.apply(doc, op, ctx)
    return ctx


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_large_ledger_clears_one_named_locked_focus_within_budget() -> None:
    doc = ledger(6000)
    before = deepcopy(doc["freezes"])
    start = time.process_time()
    ctx = write(doc, "tasks/t0", "Clear Work item 0 now")
    elapsed = time.process_time() - start
    assert ctx.refused == []
    assert doc["freezes"] == before[1:]
    assert elapsed < 0.5, f"one locked focus clear used {elapsed:.3f} CPU seconds"


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_a_named_other_locked_title_keeps_the_requested_focus() -> None:
    doc = ledger(8)
    before = deepcopy(doc)
    ctx = write(doc, "tasks/t0", "Clear Work item 1 now")
    assert ctx.refused == ["freeze_clear refused: focus tasks/t0 is operator ordered"]
    assert doc == before


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_shared_locked_titles_keep_addressed_release_scoped() -> None:
    doc = ledger(8)
    doc["tasks"][0]["title"] = "Shared work"
    doc["tasks"][1]["title"] = "Shared work"
    before = deepcopy(doc["freezes"])
    ctx = write(doc, "tasks/t0", "Clear shared   work now")
    assert ctx.refused == []
    assert doc["freezes"] == before[1:]


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_selector_focus_holds_the_merged_task_ancestry() -> None:
    doc = ledger(8)
    doc["tasks"][0]["merged_into"] = "t7"
    doc["tasks"][0]["lane"] = "ci"
    doc["freezes"] = [{"verb": "focus", "target": "lane:ci", "locked": True, "at": 1, "quote": ""}]
    before = deepcopy(doc)
    ctx = write(doc, "tasks/t7", "", verb="freeze")
    assert ctx.refused == ["freeze_set refused: focus lane:ci is operator ordered"]
    assert doc == before

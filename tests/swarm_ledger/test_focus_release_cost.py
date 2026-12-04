import gzip
import importlib.util
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path
from types import FrameType, ModuleType
from typing import Any

import pytest

from hooks.context import operator_words
from scripts.swarm_ledger import ledger_core, ledger_freezes

MASTER = "master@f2e3d4-0001"


def baseline(tmp_path: Path) -> tuple[str, ModuleType]:
    revision = subprocess.check_output(["git", "merge-base", "HEAD", "origin/dev"], text=True).strip()
    module = base_module(revision, "ledger_freezes", tmp_path)
    setattr(module, "ledger_enhancement", base_module(revision, "ledger_enhancement", tmp_path))
    return revision, module


def base_module(revision: str, name: str, tmp_path: Path) -> ModuleType:
    source = subprocess.check_output(["git", "show", f"{revision}:scripts/swarm_ledger/{name}.py"])
    path = tmp_path / f"baseline_{name}.py"
    path.write_bytes(source)
    spec = importlib.util.spec_from_file_location(f"focus_cost_baseline_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_focus_writes_on_a_deidentified_live_ledger_copy(tmp_path: Path) -> None:
    source = Path(__file__).with_name("focus_cost_corpus.json.gz")
    snapshot = json.loads(gzip.decompress(source.read_bytes()))
    target = next(row["target"] for row in snapshot["freezes"] if row.get("locked") and row["verb"] == "focus")
    implementations = [("head", ledger_freezes)]
    if os.environ.get("PROOF_REPORT_DIR"):
        revision, module = baseline(tmp_path)
        implementations.insert(0, (revision, module))
    report = []
    for revision, implementation in implementations:
        for verb in ("", "focus"):
            doc = deepcopy(snapshot)
            start = time.process_time()
            ctx = write(
                doc,
                target,
                f"Release {target} now after completing the ordered work",
                verb=verb,
                implementation=implementation,
            )
            report.append(
                {
                    "revision": revision,
                    "verb": verb or "clear",
                    "cpu_seconds": time.process_time() - start,
                    "refused": ctx.refused,
                }
            )
            assert ctx.refused == []
            assert len(ctx.events) == 1
    output = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path)))
    output.mkdir(parents=True, exist_ok=True)
    (output / "focus-write-timing.json").write_text(json.dumps(report))


class TaskRows(list[dict[str, Any]]):
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        super().__init__(rows)
        self.passes = 0

    def __iter__(self) -> Iterator[dict[str, Any]]:
        self.passes += 1
        return super().__iter__()


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_one_focus_write_bounds_task_collection_passes_across_locked_rows() -> None:
    assert focus_passes(5) == focus_passes(1)


def focus_passes(locked: int) -> int:
    doc = ledger(100, locked)
    tasks = TaskRows(doc["tasks"])
    doc["tasks"] = tasks
    ctx = write(doc, "tasks/t99", "Focus Work item 99 now", verb="focus", only=True)
    assert ctx.refused == []
    assert len(ctx.events) == 1
    return tasks.passes


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_one_freeze_write_bounds_task_collection_passes_across_selectors() -> None:
    assert freeze_passes(("lane:ci", "lane:plan", "kind:research", "kind:ops")) == freeze_passes(("lane:ci",))


def freeze_passes(selectors: tuple[str, ...]) -> int:
    doc = ledger(100)
    tasks = TaskRows(doc["tasks"])
    doc["tasks"] = tasks
    doc["freezes"] = [{"verb": "focus", "target": target, "locked": True, "at": 1, "quote": ""} for target in selectors]
    ctx = write(doc, "tasks/t99", "", verb="freeze")
    assert ctx.refused == []
    assert len(ctx.events) == 1
    return tasks.passes


def ledger(size: int, locked: int = 5) -> dict[str, Any]:
    return {
        "tasks": [
            {"id": f"t{i}", "title": f"Work item {i}", "lane": "eng", "kind": "code", "state": "open"}
            for i in range(size)
        ],
        "freezes": [
            {"verb": "focus", "target": f"tasks/t{i}", "locked": i < locked, "at": 1, "quote": ""} for i in range(size)
        ],
        "alerts": [],
    }


def write(
    doc: dict[str, Any],
    target: str,
    message: str,
    verb: str = "",
    only: bool = False,
    implementation: ModuleType = ledger_freezes,
) -> ledger_core.Context:
    operator_words.record(MASTER, message)
    ctx = ledger_core.Context(
        {"rev": 0, "stamps": {}, "members": {MASTER: {"role": "orchestrator"}}},
        int(time.time() * 1000),
        "focus-release-cost",
    )
    op: dict[str, Any] = {
        "op": "freeze_set" if verb else "freeze_clear",
        "id": "write",
        "by": MASTER,
        "target": target,
        "quote": message,
    }
    if verb:
        op["verb"] = verb
    if verb == "focus":
        op["position"] = "bottom"
    if only:
        op["only"] = True
    implementation.apply(doc, op, ctx)
    return ctx


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_large_ledger_clears_one_named_locked_focus_within_budget() -> None:
    write(ledger(8), "tasks/t0", "Clear Work item 0 now")
    doc = ledger(6000)
    before = deepcopy(doc["freezes"])
    start = time.process_time()
    ctx = write(doc, "tasks/t0", "Clear Work item 0 now")
    elapsed = time.process_time() - start
    assert ctx.refused == []
    assert doc["freezes"] == before[1:]
    assert elapsed < 1.0, f"one locked focus clear used {elapsed:.3f} CPU seconds"


@pytest.mark.feature("swarm-plan-task-focus-stored-on-planned-work")
def test_a_clear_outside_the_plan_lane_projects_the_ledger_once(monkeypatch: pytest.MonkeyPatch) -> None:
    projected: list[int] = []
    real = ledger_freezes.project

    def counted(doc: dict[str, Any]) -> tuple[dict[str, Any], set[Any]]:
        projected.append(len(doc["tasks"]))
        return real(doc)

    monkeypatch.setattr(ledger_freezes, "project", counted)
    ctx = write(ledger(8), "tasks/t0", "Clear Work item 0 now")
    assert ctx.refused == []
    assert projected == [8]


@pytest.mark.feature("swarm-plan-task-focus-stored-on-planned-work")
def test_a_clear_calls_the_same_writer_functions_whatever_the_freeze_row_count() -> None:
    assert writer_calls(8) == writer_calls(200)


def writer_calls(size: int) -> list[str]:
    calls: list[str] = []

    def profile(frame: FrameType, event: str, arg: object) -> None:
        if event == "call" and frame.f_code.co_filename == ledger_freezes.__file__:
            calls.append(frame.f_code.co_name)

    doc = ledger(size, locked=0)
    sys.setprofile(profile)
    try:
        ctx = write(doc, "tasks/t0", "Clear Work item 0 now")
    finally:
        sys.setprofile(None)
    assert ctx.refused == []
    return sorted(name for name in calls if not name.startswith("<"))


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_a_named_other_locked_title_keeps_the_requested_focus() -> None:
    doc = ledger(8)
    before = deepcopy(doc)
    ctx = write(doc, "tasks/t0", "Clear Work item 1 now")
    assert ctx.refused == ["freeze_clear refused: focus tasks/t0 is operator ordered"]
    assert doc == before


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_an_item_without_an_id_keeps_later_locked_titles_named() -> None:
    doc = ledger(8)
    doc["tasks"].insert(0, {"id": None, "title": "Draft without an id"})
    before = deepcopy(doc)
    ctx = write(doc, "tasks/t0", "Clear Work item 1 now")
    assert ctx.refused == ["freeze_clear refused: focus tasks/t0 is operator ordered"]
    assert doc == before


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_words_naming_an_unlocked_focus_keep_a_locked_focus() -> None:
    doc = ledger(8)
    before = deepcopy(doc)
    ctx = write(doc, "tasks/t0", "Clear Work item 6 now")
    assert ctx.refused == ["freeze_clear refused: focus tasks/t0 is operator ordered"]
    assert doc == before


class CopyCount(dict[str, Any]):
    def __init__(self, row: dict[str, Any], origin: "CopyCount | None" = None) -> None:
        super().__init__(row)
        self.origin = origin if origin is not None else self
        self.copies = 0

    def __deepcopy__(self, memo: dict[int, Any]) -> "CopyCount":
        self.origin.copies += 1
        return CopyCount(deepcopy(dict(self), memo), self.origin)


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_a_write_with_nothing_to_reconcile_never_copies_the_ledger() -> None:
    doc = ledger(8)
    probe = CopyCount(doc["tasks"][7])
    doc["tasks"][7] = probe
    ctx = write(doc, "tasks/t0", "Clear Work item 0 now")
    assert ctx.refused == []
    assert len(ctx.events) == 1
    assert probe.copies == 0


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_a_refused_thaw_undoes_planning_that_changed_rows_in_place(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_core, "apply_op", refused_planner)
    state = thawing()
    before = deepcopy(state)
    assert thaw(state).refused == ["planner refused"]
    assert state == before


@pytest.mark.feature("ledger-focus-release-write-cost")
def test_a_reconcile_changing_rows_twice_copies_the_ledger_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_core, "apply_op", refused_planner)
    probe = CopyCount({"id": "t3", "lane": "eng", "state": "open", "description": "Thin."})
    planner = {"id": "enhance-t3", "lane": "plan", "kind": "plan", "state": "claimed", "enhances": "t3"}
    state = thawing(probe, planner)
    before = deepcopy(state)
    probe.copies = 0
    assert thaw(state).refused == ["planner refused"]
    assert state == before
    assert probe.copies == 1


def refused_planner(doc: dict[str, Any], operation: dict[str, Any], ctx: Any) -> bool:
    if operation["op"] != "task_add":
        doc["tasks"][0]["phase"] = "moved"
        doc["phases"].append({"id": "moved"})
        return True
    ctx.refused.append("planner refused")
    return False


def thawing(*frozen: dict[str, Any]) -> dict[str, Any]:
    tasks = [{"id": "t1", "lane": "eng", "state": "open", "description": "Thin."}, *frozen]
    return {
        "tasks": tasks,
        "freezes": [
            {"id": f"f-{task['id']}", "verb": "freeze", "target": f"tasks/{task['id']}", "by": "operator", "at": 1}
            for task in tasks
            if not task.get("enhances")
        ],
        "phases": [],
        "plans": [],
        "slices": [],
        "alerts": [],
    }


def thaw(state: dict[str, Any]) -> ledger_core.Context:
    ctx = ledger_core.Context({"rev": 1, "stamps": {}}, int(time.time() * 1000), "focus-release-cost")
    assert ledger_freezes.apply(state, {"op": "freeze_clear", "id": "thaw", "target": "tasks/t1"}, ctx) is False
    return ctx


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

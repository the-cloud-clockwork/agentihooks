import gc
import itertools
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger.repository import rows, sqlite
from tests.swarm_ledger import test_writer_fragments_after_lock as subject
from tests.swarm_ledger.test_copy_before_lock import Held

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("ledger-writer-hold")]
FRESH = itertools.count()
KEYS = (
    "held_cpu_s",
    "fragments_cpu_s",
    "detach_s",
    "document_s",
    "mutation_apply_cpu_s",
    "hierarchy_sync_cpu_s",
    "row_diff_cpu_s",
    "outbox_write_cpu_s",
)
ARMS = (
    (True, True, False),
    (False, True, False),
    (True, False, False),
    (False, False, False),
    (True, True, True),
)


def older(path: Path) -> Any:
    repo, sizes = subject.STORE(path), subject.SIZES
    tasks = [{**subject.CONTENT["tasks"][0], "title": f"task {index}"} for index in range(sizes["tasks"])]
    assert repo.create("ledger", {**subject.CONTENT, "tasks": tasks}, "swarm")
    state = repo.get_document("ledger")
    member = {"role": "member", "joined_at": 1, "last_seen": 1, "claims": [], "handled_rev": 1}
    stamp = {"rev": 1, "at": 1, "by": "swarm"}
    state["_meta"]["members"] = {f"agent-{index}": dict(member) for index in range(sizes["members"])}
    state["_meta"]["join_history"] = {f"agent-{index}": [index + 1] for index in range(sizes["join_history"])}
    state["_meta"]["stamps"] = {f"tasks/old-{index}": dict(stamp) for index in range(sizes["stamps"])}
    repo.import_document("ledger", state, replace=True)
    repo.apply_ops("ledger", ops=[subject.JOIN], copy_state=False)
    return subject.STORE(path)


def spin() -> float:
    started, total = time.thread_time(), 0
    for value in range(2_000_000):
        total += value
    return time.thread_time() - started


def write(repo: Any, kind: str, traced: bool, collecting: bool, old_rows: bool) -> dict[str, Any]:
    name = f"zz-{next(FRESH)}"
    operation = {**subject.ADD, "id": name, "task": name} if kind == "add" else {**subject.JOIN, "id": name, "by": name}
    spent = 0.0
    runs: list[list[float]] = []
    with pytest.MonkeyPatch.context() as patch:
        if old_rows:
            current: Any = getattr(rows, "_changed_children")

            def equal_only(left: Any, right: Any, parts: Any) -> Any:
                return None if len(left) != len(right) else current(left, right, parts)

            patch.setattr(rows, "_changed_children", equal_only)
        repo._prepare("ledger")
        held = Held(patch, repo)
        parts = subject.measured(patch, held, repo)
        begun = 0.0

        def watch(phase: str, info: dict[str, int]) -> None:
            nonlocal begun, spent
            if held.holder != threading.get_ident():
                return
            if phase == "start":
                begun = time.thread_time()
                return
            took = time.thread_time() - begun
            spent += took
            runs.append([info["generation"], round(took, 3)])

        tracer = sys.gettrace()
        gc.callbacks.append(watch)
        if not traced:
            sys.settrace(None)
        if not collecting:
            gc.disable()
        try:
            _, rejected = repo.apply_ops("ledger", ops=[operation], copy_state=False)
        finally:
            gc.enable()
            sys.settrace(tracer)
            gc.callbacks.remove(watch)
        assert not rejected
    known = {key: round(parts[key], 3) for key in KEYS}
    counts = [sum(1 for run in runs if run[0] == generation) for generation in range(3)]
    old = [run[1] for run in runs if run[0] == 2]
    return {**known, "held_s": round(held.seconds, 3), "gc_cpu_s": round(spent, 3), "gc_counts": counts, "gc_full": old}


@pytest.mark.timeout(900)
def test_cause(tmp_path: Path) -> None:
    lines: list[dict[str, Any]] = [
        {"tracer": repr(sys.gettrace()), "objects": len(gc.get_objects()), "spin": round(spin(), 3)}
    ]
    seeds: dict[str, Any] = {"one-write": lambda path: subject.seeded(path, subject.SIZES), "two-step": older}
    for seed, make in seeds.items():
        (tmp_path / seed).mkdir()
        repo = make(tmp_path / seed / sqlite.DATABASE)
        first = write(repo, "add", True, True, False)
        lines.append({"seed": seed, "arm": "first", "objects": len(gc.get_objects()), **first})
        for turn in range(3):
            for kind in ("add", "join"):
                for traced, collecting, old in ARMS:
                    arm = {"seed": seed, "kind": kind, "turn": turn, "traced": traced, "gc": collecting, "old": old}
                    lines.append({**arm, **write(repo, kind, traced, collecting, old)})
        del repo
        gc.collect()
    pytest.fail("measured\n" + "\n".join("CAUSE " + json.dumps(line) for line in lines), pytrace=False)

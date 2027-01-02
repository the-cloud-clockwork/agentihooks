import cProfile
import io
import json
import pstats
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from fakeredis import FakeRedis

from scripts.swarm import fresh_proof, store
from scripts.swarm_ledger import new_ledger
from scripts.swarm_ledger.repository import legacy
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository


def build(folder: Path, count: int) -> SQLiteLedgerRepository:
    repository = SQLiteLedgerRepository(folder / f"ledger-{count}.db")
    row = {
        "id": "held",
        "title": "Held check",
        "phase": "",
        "kind": "research",
        "state": "open",
        "awaiting": "fresh",
        "fresh_check": "reopened-swarm-new-reader",
        "pr_url": "https://github.com/the-cloud-clockwork/agentihooks/commit/e7c8640428414b6e04fa5ecd47b3bc65a5e0648e",
        "proof": {"finding": "https://github.com/the-cloud-clockwork/agentihooks/issues/18251"},
    }
    seed = new_ledger.build_doc({"title": "Isolated profile"})
    seed["tasks"] = [row] + [
        {
            "id": f"closed-{number}",
            "title": "Closed task",
            "description": "x" * 1000,
            "state": "done",
            "done": True,
            "phase": "",
            "kind": "research",
        }
        for number in range(count - 1)
    ]
    doc, metadata, _ = legacy.fresh(seed)
    repository.create_document("merge-profile", doc, metadata)
    return repository


def measure(repository: SQLiteLedgerRepository, attempts: int, label: str) -> dict[str, Any]:
    profiler = cProfile.Profile()
    rejections: list[str] = []
    redis = FakeRedis(decode_responses=True)
    began, cpu = time.monotonic(), time.thread_time()
    with (
        patch.object(store, "connect", return_value=SimpleNamespace(redis=redis)),
        patch.object(fresh_proof, "served", return_value=frozenset()),
        fresh_proof.landings_kept({}),
    ):
        profiler.enable()
        for number in range(attempts):
            operation = {
                "op": "task_update",
                "id": f"{label}-{number}",
                "by": "swarm",
                "item": "tasks/held",
                "fields": {"state": "done"},
            }
            state, refused = repository.apply_ops("merge-profile", ops=[operation], copy_state=False)
            assert refused, "the isolated mutation must refuse the missing build check"
            reasons = state["_meta"].get("warnings") or []
            assert any(fresh_proof.UNBUILT in reason for reason in reasons), reasons
            rejections.append(next(reason for reason in reasons if fresh_proof.UNBUILT in reason))
        profiler.disable()
    elapsed, processor = time.monotonic() - began, time.thread_time() - cpu
    output = io.StringIO()
    stats = pstats.Stats(profiler, stream=output).strip_dirs()
    stats.sort_stats("cumulative").print_stats(30)
    stats.sort_stats("tottime").print_stats(20)
    return {
        "label": label,
        "attempts": attempts,
        "wall_s": elapsed,
        "own_cpu_s": processor,
        "rejections": rejections,
        "profile": output.getvalue(),
    }


def main() -> None:
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for count in (100, 17190):
        repository = build(folder, count)
        for attempts in (1, 7, 14):
            result = measure(repository, attempts, f"rows-{count}-attempts-{attempts}")
            results.append(result)
            Path(sys.argv[2]).write_text(json.dumps({"results": results}, indent=2) + "\n")
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()

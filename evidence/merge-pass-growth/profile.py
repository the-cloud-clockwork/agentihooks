import cProfile
import io
import json
import pstats
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from fakeredis import FakeRedis

from scripts.swarm import fresh_proof, ready, store


def _forbidden(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("external mutation or unexpected adapter")


class Reads:
    def __init__(self) -> None:
        self.seconds = 0.0
        self.paths: Counter[str] = Counter()

    def __call__(self, path: str) -> Any:
        if not path.startswith("repos/the-cloud-clockwork/agentihooks/"):
            raise AssertionError("unexpected GitHub repository")
        began = time.monotonic()
        try:
            output = subprocess.run(
                ["gh", "api", "--method", "GET", path], capture_output=True, text=True, timeout=30, check=False
            )
            if output.returncode:
                raise store.SwarmError(output.stderr)
            return json.loads(output.stdout)
        finally:
            self.seconds += time.monotonic() - began
            self.paths[path.split("?")[0]] += 1


class _Ledger:
    def __init__(self) -> None:
        self.closures: list[str] = []

    def update_task(
        self,
        slug: str,
        task_id: str,
        fields: dict[str, Any],
        if_state: Any = None,
        if_match: Any = None,
    ) -> dict[str, str]:
        self.closures.append(task_id)
        return {"state": "open"}


def measure(rows: dict[str, dict[str, Any]], reads: Reads, redis: Any, label: str) -> dict[str, Any]:
    backend = SimpleNamespace(redis=redis)
    ledger = _Ledger()
    run = ready.Pass(backend, "isolated-merge-profile", ledger, _forbidden, _forbidden, 0)
    before_s, before_n = reads.seconds, sum(reads.paths.values())
    profiler = cProfile.Profile()
    judgments: dict[str, str] = {}
    original = fresh_proof.require

    def require(client: Any, slug: str, row: dict[str, Any]) -> str:
        reason = original(client, slug, row)
        judgments[row["id"]] = reason
        return reason

    began, cpu = time.monotonic(), time.thread_time()
    with patch.object(store, "shared_client", return_value=redis), patch.object(fresh_proof, "require", require):
        actions = profiler.runcall(ready.merge_pass, run, rows)
    elapsed, processor = time.monotonic() - began, time.thread_time() - cpu
    assert actions == [], actions
    report = io.StringIO()
    stats = pstats.Stats(profiler, stream=report).strip_dirs()
    stats.sort_stats("cumulative").print_stats(30)
    stats.sort_stats("tottime").print_stats(20)
    return {
        "label": label,
        "rows": len(rows),
        "wall_s": elapsed,
        "own_cpu_s": processor,
        "github_api_s": reads.seconds - before_s,
        "github_api_calls": sum(reads.paths.values()) - before_n,
        "would_close": ledger.closures,
        "judgments": judgments,
        "profile": report.getvalue(),
    }


def main() -> None:
    samples = json.loads(Path(sys.argv[1]).read_text())
    rows = {row["id"]: row for row in samples}
    seven = dict(list(rows.items())[:7])
    repeated = {**seven, **{f"{task}:again": row for task, row in seven.items()}}
    reads = Reads()
    output: dict[str, Any] = {
        "source": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "known_checks": sorted(
            row[fresh_proof.FIELD] for row in rows.values() if row[fresh_proof.FIELD] in fresh_proof.CHECKS
        ),
        "limitations": "Isolated fake store, empty receipts, no hosted check names; real GitHub GETs. API timing excludes archive downloads and direct adapters. Not live controller latency.",
        "results": [],
    }
    with patch.object(fresh_proof, "_read", reads), patch.object(fresh_proof, "served", return_value=frozenset()):
        redis = FakeRedis(decode_responses=True)
        stages = [("cold", rows), ("repeat", rows), ("warm-seven", seven), ("warm-fourteen-repeat-seven", repeated)]
        for label, selected in stages:
            result = measure(selected, reads, redis, label)
            output["results"].append(result)
            output["github_paths"] = reads.paths
            Path(sys.argv[2]).write_text(json.dumps(output, indent=2) + "\n")
            print(json.dumps(result), flush=True)
        refused = output["results"][1]["judgments"]
        deferred = {task for task, reason in refused.items() if fresh_proof.UNBUILT in reason}
        eligible = {task: row for task, row in rows.items() if task not in deferred}
        result = measure(eligible, reads, redis, "simulation-defer-observed-unbuilt-refusals")
        output["results"].append(result)
        output["deferred"] = sorted(deferred)
    Path(sys.argv[2]).write_text(json.dumps(output, indent=2) + "\n")
    print(json.dumps(output, indent=2), flush=True)


if __name__ == "__main__":
    main()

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
                from scripts.swarm.errors import SwarmError

                raise SwarmError(output.stderr)
            return json.loads(output.stdout)
        finally:
            self.seconds += time.monotonic() - began
            self.paths[path.split("?")[0]] += 1


def measure(rows: dict[str, dict[str, Any]], reads: Reads, redis: Any, label: str) -> dict[str, Any]:
    backend = SimpleNamespace(redis=redis)
    run = ready.Pass(
        backend, "isolated-merge-profile", SimpleNamespace(update_task=_forbidden), _forbidden, _forbidden, 0
    )
    before_s, before_n = reads.seconds, sum(reads.paths.values())
    profiler = cProfile.Profile()
    began, cpu = time.monotonic(), time.thread_time()
    with patch.object(store, "shared_client", return_value=redis):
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
        "github_s": reads.seconds - before_s,
        "github_calls": sum(reads.paths.values()) - before_n,
        "profile": report.getvalue(),
    }


def main() -> None:
    samples = json.loads(Path(sys.argv[1]).read_text())
    rows = {row["id"]: row for row in samples}
    reads = Reads()
    with patch.object(fresh_proof, "_read", reads), patch.object(fresh_proof, "served", return_value=frozenset()):
        redis = FakeRedis(decode_responses=True)
        built = {task: row for task, row in rows.items() if row[fresh_proof.FIELD] in fresh_proof.CHECKS}
        results = [
            measure(rows, reads, redis, "cold"),
            measure(rows, reads, redis, "repeat"),
            measure(dict(list(rows.items())[:7]), reads, redis, "warm-seven"),
            measure(rows, reads, redis, "warm-fourteen"),
            measure(built, reads, redis, "simulation-defer-checks-absent-from-this-build"),
        ]
    output = {
        "source": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "known_checks": sorted(
            row[fresh_proof.FIELD] for row in rows.values() if row[fresh_proof.FIELD] in fresh_proof.CHECKS
        ),
        "limitations": "Isolated zero-latency fake store, empty receipts, no hosted check names; real GET-only GitHub. Not live controller latency.",
        "results": results,
        "github_paths": reads.paths,
    }
    Path(sys.argv[2]).write_text(json.dumps(output, indent=2) + "\n")
    print(json.dumps(output, indent=2), flush=True)


if __name__ == "__main__":
    main()

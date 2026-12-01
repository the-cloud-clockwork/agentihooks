"""Replay one queue shard's collection with and without the controller shard plan handoff, interleaved on one runner.

Each replay starts from empty repository bytecode caches, as a fresh merge group checkout does, and runs two workers
with the merge group's coverage, dependency recording and plugins on shard 7 of 23, deselecting every test after
collection. The order handoff, rebuild, rebuild, handoff, handoff, rebuild cancels a steady drift in runner speed.
"""

import json
import os
import resource
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

ORDER = ["handoff", "rebuild", "rebuild", "handoff", "handoff", "rebuild"]


def tree_cpu() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def clear_bytecode(root: Path) -> int:
    removed = 0
    for top in ("hooks", "scripts", "tests"):
        for cache in sorted((root / top).rglob("__pycache__"), reverse=True):
            shutil.rmtree(cache, ignore_errors=True)
            removed += 1
    return removed


def replay(root: Path, variant: str, folder: Path) -> dict:
    environment = dict(os.environ)
    environment.pop("PYTEST_ADDOPTS", None)
    environment.pop("PYTEST_CURRENT_TEST", None)
    environment.pop("PYTEST_XDIST_WORKER", None)
    environment.pop("PYTEST_XDIST_WORKER_COUNT", None)
    environment.update(
        COLLECT_AB_DIR=str(folder),
        COLLECT_AB_REBUILD="1" if variant == "rebuild" else "0",
        DEP_INPUTS_DIR=str(folder / "dep-inputs"),
        COVERAGE_FILE=str(folder / ".coverage"),
    )
    command = [
        sys.executable,
        "-m",
        "pytest",
        "tests/",
        "-v",
        "-n",
        "2",
        "--dist",
        "loadgroup",
        "--shard",
        "7/23",
        "-k",
        "collect_ab_replay_matches_nothing",
        "--cov=hooks",
        "--cov=scripts",
        "--cov-report=",
        "--cov-context=test",
        f"--cov-config={root}/.github/coverage/coverage.ini",
        "-p",
        "tests.browser_coverage",
        "-p",
        "tests.dep_inputs",
        "-p",
        "tests.collect_ab_probe",
        "-p",
        "tests.pass_record",
        "-p",
        "tests.flake_ledger",
        "-p",
        "tests.cpu_record",
        "-p",
        "no:anyio",
        "-p",
        "no:xdist.looponfail",
        "-p",
        "no:legacypath",
        "-p",
        "no:doctest",
        "-p",
        "no:pastebin",
        "-p",
        "no:junitxml",
    ]
    removed = clear_bytecode(root)
    before, started = tree_cpu(), time.monotonic()
    result = subprocess.run(command, cwd=root, env=environment, capture_output=True, text=True, timeout=600)
    wall, cpu = time.monotonic() - started, tree_cpu() - before
    (folder / "pytest.log").write_text(result.stdout + result.stderr)
    assert result.returncode == 5, result.stdout[-6000:] + result.stderr[-3000:]
    reports = {path.stem: json.loads(path.read_text()) for path in folder.glob("*.json")}
    assert {"controller", "gw0", "gw1"} <= reports.keys(), sorted(reports)
    workers = [reports["gw0"], reports["gw1"]]
    return {
        "variant": variant,
        "bytecode_caches_removed": removed,
        "run_wall": round(wall, 3),
        "run_tree_cpu": round(cpu, 3),
        "window_wall": round(reports["controller"]["window_wall"], 3),
        "window_container_cpu": round(reports["controller"].get("window_container_cpu", -1.0), 3),
        "window_container_cpu_per_worker": round(reports["controller"].get("window_container_cpu", -2.0) / 2, 3),
        "worker_cpu_at_collection_end": [round(w["phases"]["process_cpu_at_collection_end"], 3) for w in workers],
        "worker_shard_plan_cpu": [round(w["phases"].get("shard_plan", 0.0), 3) for w in workers],
    }


def test_collect_ab_replay() -> None:
    root = Path(__file__).resolve().parents[1]
    out = Path(os.environ["PROOF_REPORT_DIR"]) / "collect-ab"
    runs = [replay(root, variant, out / f"{index}-{variant}") for index, variant in enumerate(ORDER)]
    summary: dict = {"runs": runs}
    for variant in ("handoff", "rebuild"):
        chosen = [run for run in runs if run["variant"] == variant]
        summary[variant] = {
            key: round(statistics.fmean(run[key] for run in chosen), 3)
            for key in ("window_wall", "window_container_cpu", "window_container_cpu_per_worker", "run_tree_cpu")
        }
        summary[variant]["worker_cpu_at_collection_end"] = round(
            statistics.fmean(value for run in chosen for value in run["worker_cpu_at_collection_end"]), 3
        )
        summary[variant]["worker_shard_plan_cpu"] = round(
            statistics.fmean(value for run in chosen for value in run["worker_shard_plan_cpu"]), 3
        )
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    assert all(run["window_wall"] > 0 for run in runs)

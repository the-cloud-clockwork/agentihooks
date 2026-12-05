import ast
import cProfile
import functools
import hashlib
import importlib
import json
import os
import pstats
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from typing import Any
from unittest.mock import patch


def timed(function: Callable[..., Any], label: str, folder: Path) -> Callable[..., Any]:
    @functools.wraps(function)
    def invoke(*args: Any, **kwargs: Any) -> Any:
        started = monotonic()
        if label == "selection.collect_file_stats":
            instrument_cache(folder)
        profiler = (
            cProfile.Profile()
            if label in {"selection.collect_shard_stats", "runner.prepare_workspace"}
            and os.environ.get("MUTATION_PROFILE_CPU", "1") == "1"
            else None
        )
        try:
            return profiler.runcall(function, *args, **kwargs) if profiler else function(*args, **kwargs)
        finally:
            row = {"phase": label, "seconds": monotonic() - started, "pid": os.getpid(), "inclusive": True}
            with (folder / f"timings-{os.getpid()}.jsonl").open("a") as output:
                output.write(json.dumps(row) + "\n")
            if profiler:
                profiler.dump_stats(str(folder / f"cpu-{os.getpid()}.prof"))
                with (folder / f"cpu-{os.getpid()}.txt").open("w") as output:
                    pstats.Stats(profiler, stream=output).sort_stats("cumulative").print_stats(50)

    return invoke


def instrument_cache(folder: Path) -> None:
    import yaml

    phases = {
        "stats_cache": ["collect_cached_stats", "fresh_by_path", "per_test_stats", "loaded_inputs"],
        "stats_dependencies": ["measured_dependencies"],
    }
    for module_name, names in phases.items():
        module = importlib.import_module(f"scripts.ci_mutation.{module_name}")
        for name in names:
            setattr(module, name, timed(getattr(module, name), f"{module_name}.{name}", folder))
    cache = importlib.import_module("scripts.ci_mutation.stats_cache")
    for name in ("for_test", "matches", "discovery"):
        setattr(cache.StatsInputs, name, timed(getattr(cache.StatsInputs, name), f"StatsInputs.{name}", folder))
    yaml.load = timed(yaml.load, "yaml.load", folder)


def worker(arguments: list[str]) -> None:
    folder = Path(os.environ["MUTATION_STATS_PROFILE_DIR"])
    started = monotonic()
    from scripts.ci_mutation import selection

    for name in (
        "selected_mutants",
        "collect_test_ids",
        "split_files",
        "stats_shards",
        "collect_file_stats",
        "load_or_collect_stats",
        "run_stats_buckets",
        "collect_shard_stats",
        "run_stats_with_flake_ledger",
        "write_part",
    ):
        setattr(selection, name, timed(getattr(selection, name), f"selection.{name}", folder))
    (folder / "imports.json").write_text(json.dumps({"seconds": monotonic() - started}))
    timed(selection.run_selected, "selection.run_selected", folder)(
        Path(arguments[0]), (int(arguments[1]), int(arguments[2])), *arguments[3:]
    )


PAIRED = {"before", "after"}
MEASURED = (
    "scripts/ci_mutation/selection.py",
    "scripts/ci_mutation/stats_cache.py",
    "scripts/ci_mutation/stats_dependencies.py",
    "scripts/ci_lab/digests.py",
    "tests/dep_inputs.py",
    "tests/dep_child.py",
)
FEATURE_MAP_EDIT = (
    "and functional remaining values stay accepted.",
    "and functional remaining values remain accepted.",
)


def selected_tests(results: list[dict[str, Any]]) -> dict[str, list[str]]:
    found: dict[str, set[str]] = {}
    for result in results:
        for name, tests in result["tests"].items():
            found.setdefault(name, set()).update(tests)
    return {name: sorted(tests) for name, tests in sorted(found.items())}


def test_profile_recorded_mutation_statistics(tmp_path: Path) -> None:
    from scripts.ci_mutation import runner
    from scripts.ci_mutation.stats import SharedStats

    root = Path(__file__).resolve().parents[1]
    top = Path(os.environ["PROOF_REPORT_DIR"]) / "mutation-stats-profile"
    top.mkdir(parents=True)
    selection = json.loads((root / "tests/fixtures/mutation-stats-pair-selection.json").read_text())
    source = "scripts/ci_gate_queue.py"
    function = next(
        node
        for node in ast.parse((root / source).read_text()).body
        if isinstance(node, ast.FunctionDef) and node.name == "normalize"
    )
    (root / ".mutation-selection.json").write_text(json.dumps(selection))
    cache = tmp_path / "cold-cache"
    original = runner.run_process
    discover_fixtures = runner.fixture_files
    variant = os.environ.get("MUTATION_STATS_VARIANT", "profile")
    feature_map = root / "feature-map.json"
    unedited = feature_map.read_text()
    edited = unedited.replace(*FEATURE_MAP_EDIT, 1)
    assert edited != unedited

    def recorded_fixture_files(source_root: Path, work: Path, tests: list[str]) -> list[str]:
        values = discover_fixtures(source_root, work, tests)
        (top / "fixtures.json").write_text(json.dumps(values))
        return values

    def profiled_command(command: list[str], *args: Any, **kwargs: Any) -> Any:
        if command[1:3] == ["-m", "scripts.ci_mutation.selection"]:
            command = [command[0], "-m", "tests.mutation_stats_probe", *command[3:]]
        return original(command, *args, **kwargs)

    metadata = {
        "head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
        "python": sys.version,
        "affinity": sorted(os.sched_getaffinity(0)),
        "runner": os.environ.get("RUNNER_NAME"),
        "cache": "cold, then rerun after one feature map edit" if variant in PAIRED else "cold",
        "variant": variant,
        "setup_revision": os.environ.get("MUTATION_STATS_SETUP_REF"),
        "lock_sha256": hashlib.sha256((root / ".github/test-requirements.lock").read_bytes()).hexdigest(),
        "workload_sha256": hashlib.sha256((root / source).read_bytes()).hexdigest(),
        "setup_sha256": {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in MEASURED},
        "feature_map_edit": list(FEATURE_MAP_EDIT),
        "cpu_quota": Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
        "memory_limit": Path("/sys/fs/cgroup/memory.max").read_text().strip(),
        "parts": 1,
        "part": 0,
        "selection": selection,
    }
    (top / "inputs.json").write_text(json.dumps(metadata))
    runs: list[dict[str, Any]] = []
    for run in range(1, 3 if variant in PAIRED else 2):
        folder = top / f"run-{run}"
        folder.mkdir()
        gate = tmp_path / f"gate-{run}"
        feature_map.write_text(edited if run > 1 else unedited)
        try:
            with (
                patch.dict(
                    os.environ,
                    {
                        "MUTATION_STATS_PROFILE_DIR": str(folder),
                        "MUTATION_STATS_CACHE": str(cache),
                        "MUTATION_STATS_ROOT": str(root),
                        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                        "PYTHONDONTWRITEBYTECODE": "1",
                    },
                ),
                patch.object(runner, "fixture_files", recorded_fixture_files),
                patch.object(runner, "run_process", timed(profiled_command, "runner.run_process", folder)),
                patch.object(
                    runner, "prepare_workspace", timed(runner.prepare_workspace, "runner.prepare_workspace", folder)
                ),
            ):
                report = runner.run_gate(
                    root,
                    {source: {function.body[0].lineno}},
                    gate,
                    1080,
                    stats=SharedStats(folder, str(metadata["head"]), (0, 1)),
                )
        finally:
            feature_map.write_text(unedited)
        logs = sorted(gate.glob("*/run.log"))
        for log in logs:
            (folder / log.parent.name).mkdir()
            (folder / log.parent.name / "run.log").write_text(log.read_text())
        records = [
            json.loads(line) for path in folder.glob("timings-*.jsonl") for line in path.read_text().splitlines()
        ]
        totals: dict[str, float] = {}
        for row in records:
            totals[row["phase"]] = totals.get(row["phase"], 0) + row["seconds"]
        assert not report["failed"], report
        part = json.loads((folder / "group-0/part-0.json").read_text())
        assert any(result["tests"] for result in part["results"]), "The replay must exercise mutated functions"
        assert all(result["status"] == 0 and result["durations"] for result in part["results"])
        assert any(row["phase"] == "stats_cache.collect_cached_stats" for row in records)
        runs.append(
            {
                "run": run,
                "feature_map_sha256": hashlib.sha256((edited if run > 1 else unedited).encode()).hexdigest(),
                "lines": [
                    line
                    for log in logs
                    for line in log.read_text().splitlines()
                    if line.startswith(("Mutation stats cache:", "Mutation stats phase:"))
                ],
                "inclusive_phase_seconds": totals,
                "nodes": sum(len(result["durations"]) for result in part["results"]),
                "selection": selected_tests(part["results"]),
                "verdicts": {
                    row["name"]: row["status"] for graded in report.get("graded", []) for row in graded["rows"]
                },
            }
        )
    summary = {
        "variant": variant,
        "selection_unchanged": all(run["selection"] == runs[0]["selection"] for run in runs),
        "verdicts_unchanged": all(run["verdicts"] == runs[0]["verdicts"] for run in runs),
        "runs": runs,
    }
    (top / "pair.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps({"variant": variant, "lines": [run["lines"] for run in runs]}, indent=2))
    assert (top / "fixtures.json").is_file()
    assert summary["selection_unchanged"] and summary["verdicts_unchanged"], summary


if __name__ == "__main__":
    worker(sys.argv[1:])

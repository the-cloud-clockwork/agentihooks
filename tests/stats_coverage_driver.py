"""Run one mutation statistics collector part with named function CPU accounting.

Diffcheck probe for the browser stats coverage cost task. The orchestrator copies this file
out of the checkout and runs it inside a prepared mutation workspace, the way the runner runs
scripts.ci_mutation.selection, so coverage never measures this file. Mode cov wraps the
coverage, dependency and stats cache functions; cov-bare and nocov run unwrapped.
"""

import contextlib
import functools
import importlib
import inspect
import json
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path[0] = os.getcwd()

from scripts.ci_mutation import selection  # noqa: E402

TARGETS = (
    (
        "coverage.control",
        "Coverage",
        ("start", "stop", "save", "combine", "load", "switch_context", "_should_trace", "get_data", "_post_save_work"),
    ),
    ("coverage.control", "", ("combine_parallel_data",)),
    ("coverage.collector", "Collector", ("start", "stop", "switch_context", "flush_data")),
    (
        "coverage.sqldata",
        "CoverageData",
        ("add_lines", "set_context", "update", "read", "measured_files", "contexts_by_lineno", "touch_files"),
    ),
    ("coverage.sqldata", "", ("nums_to_numbits", "numbits_to_nums", "numbits_union")),
    ("coverage.inorout", "InOrOut", ("should_trace", "find_possibly_unexecuted_files")),
    ("pytest_cov.engine", "Central", ("start", "finish")),
    ("pytest_cov.plugin", "TestContextPlugin", ("switch_context",)),
)
CACHE_FUNCTIONS = (
    (
        "scripts.ci_mutation.stats_cache",
        (
            "collect_cached_stats",
            "per_test_stats",
            "fresh_by_path",
            "test_inputs",
            "loaded_inputs",
            "current_input",
            "runtime_digest",
            "discovery_inputs",
            "imported_names",
        ),
    ),
    ("scripts.ci_mutation.stats_dependencies", ("cap", "records_within", "digest")),
)
CACHE_CLASSES = (
    ("scripts.ci_mutation.stats_cache", "StatsInputs"),
    ("scripts.ci_mutation.stats_dependencies", "StoredStats"),
)
LOCK = threading.Lock()
LOCAL = threading.local()
CALLS: dict[str, list[float]] = {}
OUTER = {"cpu": 0.0}
PHASES: dict[str, float] = {}
RUN = selection.run_stats_with_flake_ledger
COLLECT = selection.collect_shard_stats
FILE_STATS = selection.collect_file_stats


def timed(name: str, function: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        depth = getattr(LOCAL, "depth", 0)
        LOCAL.depth = depth + 1
        cpu, wall = time.thread_time(), time.perf_counter()
        try:
            return function(*args, **kwargs)
        finally:
            spent, waited = time.thread_time() - cpu, time.perf_counter() - wall
            LOCAL.depth = depth
            with LOCK:
                row = CALLS.setdefault(name, [0, 0.0, 0.0])
                row[0] += 1
                row[1] += spent
                row[2] += waited
                if depth == 0:
                    OUTER["cpu"] += spent

    return wrapper


def wrap_attribute(holder: Any, name: str, label: str) -> bool:
    raw = inspect.getattr_static(holder, name, None)
    if raw is None:
        return False
    if isinstance(raw, staticmethod | classmethod):
        setattr(holder, name, type(raw)(timed(label, raw.__func__)))
    elif callable(raw):
        setattr(holder, name, timed(label, raw))
    else:
        return False
    return True


def instrument() -> list[str]:
    missing = []
    for module_name, owner, names in TARGETS:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            missing.append(module_name)
            continue
        holder = getattr(module, owner, None) if owner else module
        for name in names:
            label = f"{module_name}.{owner}.{name}" if owner else f"{module_name}.{name}"
            if holder is None or not wrap_attribute(holder, name, label):
                missing.append(label)
    return missing


def instrument_cache_layer() -> list[str]:
    missing = []
    for module_name, names in CACHE_FUNCTIONS:
        module = importlib.import_module(module_name)
        for name in names:
            if not wrap_attribute(module, name, f"{module_name}.{name}"):
                missing.append(f"{module_name}.{name}")
    for module_name, owner in CACHE_CLASSES:
        holder = getattr(importlib.import_module(module_name), owner)
        for name, raw in list(vars(holder).items()):
            if not name.startswith("__") and (inspect.isfunction(raw) or isinstance(raw, staticmethod | classmethod)):
                wrap_attribute(holder, name, f"{module_name}.{owner}.{name}")
    return missing


def snapshot() -> dict[str, Any]:
    with LOCK:
        return {
            "functions": {name: {"calls": int(row[0]), "cpu": row[1], "wall": row[2]} for name, row in CALLS.items()},
            "wrapped_outer_cpu": OUTER["cpu"],
            "wrapper_calls": int(sum(row[0] for row in CALLS.values())),
        }


def reset() -> None:
    with LOCK:
        CALLS.clear()
        OUTER["cpu"] = 0.0


def wrapper_cost(count: int = 20000) -> float:
    def nothing() -> None:
        return None

    probe = timed("wrapper cost probe", nothing)
    started = time.thread_time()
    for _ in range(count):
        probe()
    wrapped = time.thread_time() - started
    started = time.thread_time()
    for _ in range(count):
        nothing()
    bare = time.thread_time() - started
    with LOCK:
        CALLS.pop("wrapper cost probe", None)
    return max(wrapped - bare, 0.0) / count


def capture_dependencies(captured: dict[str, Any]) -> None:
    module = importlib.import_module("scripts.ci_mutation.stats_dependencies")
    original, source_path = module.measured_dependencies, module.source_path
    captured["source_path"] = source_path

    def measured_dependencies(
        coverage_file: Path, work: Path, root: Path, nodeids: list[str], tracked: set[str] | None = None
    ) -> dict[str, list[str]]:
        captured["args"] = (coverage_file, work, root, list(nodeids), tracked)
        captured["modules"] = list(sys.modules.values())
        process = time.process_time()
        result = original(coverage_file, work, root, nodeids, tracked)
        PHASES["dependencies_process_cpu"] = time.process_time() - process
        captured["result"] = result
        return result

    setattr(
        module,
        "measured_dependencies",
        timed("scripts.ci_mutation.stats_dependencies.measured_dependencies", measured_dependencies),
    )
    setattr(module, "source_path", timed("scripts.ci_mutation.stats_dependencies.source_path", source_path))


def run_stats_with_flake_ledger(test_runner: Any, tests: list[str], output: Path) -> int:
    process, thread = time.process_time(), time.thread_time()
    try:
        return RUN(test_runner, tests, output)
    finally:
        PHASES["test_run_process_cpu"] = time.process_time() - process
        PHASES["test_run_main_thread_cpu"] = time.thread_time() - thread


def sql_dependencies(
    coverage_file: Path,
    work: Path,
    root: Path,
    nodeids: list[str],
    tracked: set[str] | None,
    modules: list[Any],
    source_path: Callable[..., str | None],
) -> dict[str, list[str]]:
    mapped: dict[str, str | None] = {}

    def path_of(filename: str) -> str | None:
        if filename not in mapped:
            mapped[filename] = source_path(filename, work, root, tracked)
        return mapped[filename]

    shared: set[str] = set()
    for module in modules:
        filename = getattr(module, "__file__", None)
        if isinstance(filename, str) and (path := path_of(filename)):
            shared.add(path)
    rows: list[tuple[str, str]] = []
    if Path(coverage_file).is_file():
        uri = Path(coverage_file).resolve().as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as db:
            pairs = db.execute(
                "select file.path, context.context, line_bits.numbits from line_bits"
                " join file on file.id = line_bits.file_id join context on context.id = line_bits.context_id"
            ).fetchall()
            rows = [(filename, context) for filename, context, numbits in pairs if any(numbits)]
            rows += db.execute(
                "select distinct file.path, context.context from arc"
                " join file on file.id = arc.file_id join context on context.id = arc.context_id"
                " where arc.fromno > 0 or arc.tono > 0"
            ).fetchall()
    found: dict[str, set[str]] = {}
    for filename, context in set(rows):
        if not (path := path_of(filename)):
            continue
        if context == "":
            shared.add(path)
        elif context:
            found.setdefault(context.rpartition("|")[0], set()).add(path)
    if not any(node in found for node in nodeids):
        return {}
    test_modules = {
        path
        for path in shared
        if path.startswith("tests/") and Path(path).name.startswith("test_") and Path(path).suffix == ".py"
    }
    return {node: sorted(found.get(node, set()) | (shared - test_modules)) for node in nodeids}


def differences(left: dict[str, list[str]], right: dict[str, list[str]]) -> list[dict[str, Any]]:
    rows = []
    for node in sorted(set(left) | set(right)):
        before, after = set(left.get(node, [])), set(right.get(node, []))
        if before != after:
            rows.append({"test": node, "only_original": sorted(before - after), "only_other": sorted(after - before)})
    return rows[:10]


def check_dependencies(captured: dict[str, Any]) -> dict[str, Any]:
    coverage_file, work, root, nodeids, tracked = captured["args"]
    result = captured.get("result") or {}
    checks: dict[str, Any] = {
        "tests": len(nodeids),
        "tests_with_dependencies": len(result),
        "dependency_paths": sum(len(paths) for paths in result.values()),
    }
    with contextlib.closing(sqlite3.connect(Path(coverage_file).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for table in ("file", "context", "line_bits", "arc"):
            checks[f"rows_{table}"] = db.execute(f"select count(*) from {table}").fetchone()[0]
        checks["files_with_lines"] = db.execute(
            "select count(distinct file_id) from line_bits where length(numbits) > 0"
        ).fetchone()[0]
    started = time.thread_time()
    alternative = sql_dependencies(
        coverage_file, work, root, nodeids, tracked, captured["modules"], captured["source_path"]
    )
    checks["sql_cpu"] = time.thread_time() - started
    checks["sql_identical"] = alternative == result
    checks["sql_differences"] = differences(result, alternative)
    return checks


def collect_file_stats(runner: Any, test_runner: Any, files: list[str], workers: int, work: Path) -> list[dict]:
    mode = os.environ["PROBE_MODE"]
    folder = Path(os.environ["PROBE_OUT"])
    report: dict[str, Any] = {"mode": mode, "pid": os.getpid()}
    if mode == "cov":
        report["missing"] = instrument_cache_layer()
    (folder / "parent.pid").write_text(str(os.getpid()))
    process, thread, wall = time.process_time(), time.thread_time(), time.perf_counter()
    try:
        return FILE_STATS(runner, test_runner, files, workers, work)
    finally:
        report["parent_process_cpu"] = time.process_time() - process
        report["parent_main_thread_cpu"] = time.thread_time() - thread
        report["parent_wall"] = time.perf_counter() - wall
        report.update(snapshot())
        (folder / "parent.json").write_text(json.dumps(report, indent=1, sort_keys=True))


def collect_shard_stats(runner: Any, test_runner: Any, tests: list[str], output: Path, basetemp: str) -> None:
    mode = os.environ["PROBE_MODE"]
    folder = Path(os.environ["PROBE_OUT"])
    reset()
    report: dict[str, Any] = {"mode": mode, "kind": os.environ["PROBE_KIND"], "files": tests, "pid": os.getpid()}
    captured: dict[str, Any] = {}
    if mode == "cov":
        report["missing"] = instrument()
        capture_dependencies(captured)
    (folder / "child.pid").write_text(str(os.getpid()))
    process, thread, wall = time.process_time(), time.thread_time(), time.perf_counter()
    try:
        COLLECT(runner, test_runner, tests, output, basetemp)
    finally:
        report["child_process_cpu"] = time.process_time() - process
        report["child_main_thread_cpu"] = time.thread_time() - thread
        report["child_wall"] = time.perf_counter() - wall
        report["phases"] = dict(PHASES)
        report.update(snapshot())
        if mode == "cov":
            per_call = wrapper_cost()
            report["wrapper_cost_per_call"] = per_call
            report["wrapper_overhead_estimate"] = per_call * report["wrapper_calls"]
        if output.is_file():
            collected = json.loads(output.read_text())
            report["cpu"] = collected.get("cpu")
            report["status"] = collected.get("status")
        if "args" in captured:
            try:
                report["dependency_checks"] = check_dependencies(captured)
            except Exception as error:  # noqa: BLE001
                report["dependency_checks_error"] = repr(error)
        (folder / "probe.json").write_text(json.dumps(report, indent=1, sort_keys=True))


selection.run_stats_with_flake_ledger = run_stats_with_flake_ledger
selection.collect_shard_stats = collect_shard_stats
selection.collect_file_stats = collect_file_stats

if __name__ == "__main__":
    selection.run_selected(Path(sys.argv[1]), (int(sys.argv[2]), int(sys.argv[3])), *sys.argv[4:])

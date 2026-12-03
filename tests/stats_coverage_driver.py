"""Run one mutation statistics collector part with named function CPU accounting.

Diffcheck probe for the browser stats coverage cost task. The orchestrator copies this file
out of the checkout and runs it inside a prepared mutation workspace, the way the runner
runs scripts.ci_mutation.selection, so coverage never measures this file.
"""

import contextlib
import cProfile
import functools
import importlib
import inspect
import json
import os
import pstats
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
        (
            "start",
            "stop",
            "save",
            "combine",
            "load",
            "switch_context",
            "_should_trace",
            "_init_for_start",
            "get_data",
            "erase",
        ),
    ),
    ("coverage.control", "", ("combine_parallel_data",)),
    ("coverage.collector", "Collector", ("start", "stop", "pause", "resume", "switch_context", "flush_data")),
    (
        "coverage.sqldata",
        "CoverageData",
        (
            "add_lines",
            "add_arcs",
            "add_file_tracers",
            "set_context",
            "update",
            "read",
            "measured_files",
            "contexts_by_lineno",
            "_file_id",
            "_set_context_id",
            "touch_files",
        ),
    ),
    ("coverage.sqldata", "", ("nums_to_numbits", "numbits_to_nums", "numbits_union")),
    ("coverage.inorout", "InOrOut", ("should_trace", "check_include_omit_etc")),
    ("pytest_cov.engine", "Central", ("start", "finish")),
    ("pytest_cov.plugin", "TestContextPlugin", ("switch_context",)),
)
LOCK = threading.Lock()
LOCAL = threading.local()
CALLS: dict[str, list[float]] = {}
OUTER = {"cpu": 0.0}
PHASES: dict[str, float] = {}
RUN = selection.run_stats_with_flake_ledger
COLLECT = selection.collect_shard_stats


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
            raw = inspect.getattr_static(holder, name, None) if holder is not None else None
            if raw is None:
                missing.append(f"{module_name}:{owner}.{name}")
                continue
            label = f"{module_name}.{owner}.{name}" if owner else f"{module_name}.{name}"
            if isinstance(raw, staticmethod | classmethod):
                setattr(holder, name, type(raw)(timed(label, raw.__func__)))
            else:
                setattr(holder, name, timed(label, raw))
    return missing


def switch_contexts(mode: str) -> None:
    plugin = importlib.import_module("pytest_cov.plugin")
    switch = plugin.TestContextPlugin.switch_context
    if mode == "cov-onecontext":

        def once(self: Any, item: Any, when: str) -> None:
            if when == "setup":
                switch(self, item, "test")

        plugin.TestContextPlugin.switch_context = once
    elif mode == "cov-nocontext":

        def never(self: Any, item: Any, when: str) -> None:
            return None

        plugin.TestContextPlugin.switch_context = never


def capture_dependencies(captured: dict[str, Any]) -> Any:
    module = importlib.import_module("scripts.ci_mutation.stats_dependencies")
    original, source_path = module.measured_dependencies, module.source_path
    captured["original"], captured["source_path"], captured["module"] = original, source_path, module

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
    return module


def run_stats_with_flake_ledger(test_runner: Any, tests: list[str], output: Path) -> int:
    process, thread = time.process_time(), time.thread_time()
    try:
        return RUN(test_runner, tests, output)
    finally:
        PHASES["test_run_process_cpu"] = time.process_time() - process
        PHASES["test_run_main_thread_cpu"] = time.thread_time() - thread


def label(filename: str, line: int, name: str) -> str:
    for marker in ("site-packages/", "lib/python3.12/"):
        if marker in filename:
            filename = filename.split(marker, 1)[1]
            break
    else:
        with contextlib.suppress(ValueError):
            filename = str(Path(filename).relative_to(Path.cwd()))
    return f"{filename}:{line}({name})"


def top(stats: pstats.Stats, field: str, count: int) -> list[dict[str, Any]]:
    rows = [
        {"function": label(filename, line, name), "calls": calls, "self": own, "cumulative": total}
        for (filename, line, name), (_, calls, own, total, _) in stats.stats.items()  # type: ignore[attr-defined]
    ]
    return sorted(rows, key=lambda row: -row[field])[:count]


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
    with contextlib.closing(sqlite3.connect(f"file:{coverage_file}?mode=ro", uri=True)) as db:
        rows = db.execute(
            "select distinct file.path, context.context from line_bits"
            " join file on file.id = line_bits.file_id join context on context.id = line_bits.context_id"
            " where length(line_bits.numbits) > 0"
            " union select distinct file.path, context.context from arc"
            " join file on file.id = arc.file_id join context on context.id = arc.context_id"
            " where arc.fromno > 0 or arc.tono > 0"
        ).fetchall()
    found: dict[str, set[str]] = {}
    for filename, context in rows:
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


def check_dependencies(captured: dict[str, Any], folder: Path) -> dict[str, Any]:
    coverage_file, work, root, nodeids, tracked = captured["args"]
    original, source_path, module = captured["original"], captured["source_path"], captured["module"]
    module.source_path = source_path
    result = captured.get("result") or {}
    checks: dict[str, Any] = {
        "tests": len(nodeids),
        "tests_with_dependencies": len(result),
        "dependency_paths": sum(len(paths) for paths in result.values()),
        "coverage_file_bytes": Path(coverage_file).stat().st_size if Path(coverage_file).is_file() else None,
    }
    with contextlib.closing(sqlite3.connect(f"file:{coverage_file}?mode=ro", uri=True)) as db:
        for table in ("file", "context", "line_bits", "arc"):
            checks[f"rows_{table}"] = db.execute(f"select count(*) from {table}").fetchone()[0]
    profile = cProfile.Profile(time.thread_time)
    started = time.thread_time()
    profile.enable()
    again = original(coverage_file, work, root, nodeids, tracked)
    profile.disable()
    checks["profiled_rerun_cpu"] = time.thread_time() - started
    checks["rerun_identical"] = again == result
    stats = pstats.Stats(profile)
    checks["profile_top_cumulative"] = top(stats, "cumulative", 30)
    checks["profile_top_self"] = top(stats, "self", 20)
    stats.dump_stats(folder / "dependencies.pstats")
    started = time.thread_time()
    alternative = sql_dependencies(coverage_file, work, root, nodeids, tracked, captured["modules"], source_path)
    checks["sql_cpu"] = time.thread_time() - started
    checks["sql_identical"] = alternative == result
    checks["sql_differences"] = differences(result, alternative)
    return checks


def start_profiler(kind: str) -> Any:
    if kind != "yappi":
        return None
    yappi = importlib.import_module("yappi")
    yappi.set_clock_type("cpu")
    yappi.start(builtins=False, profile_threads=True)
    return yappi


def bookkeeping(function: str) -> bool:
    return any(part in function for part in ("coverage/", "pytest_cov/", "stats_dependencies", "sqlite3"))


def stop_profiler(profiler: Any, folder: Path) -> dict[str, Any] | None:
    if profiler is None:
        return None
    profiler.stop()
    stats = profiler.get_func_stats()
    rows = [
        {
            "function": label(entry.module, entry.lineno, entry.name),
            "calls": entry.ncall,
            "self": entry.tsub,
            "cumulative": entry.ttot,
        }
        for entry in stats
    ]
    with contextlib.suppress(Exception):
        stats.save(str(folder / "collector.yappi.pstats"), type="pstat")
    return {
        "top_cumulative": sorted(rows, key=lambda row: -row["cumulative"])[:60],
        "top_self": sorted(rows, key=lambda row: -row["self"])[:60],
        "bookkeeping": sorted(
            (row for row in rows if bookkeeping(row["function"])), key=lambda row: -row["cumulative"]
        )[:60],
        "self_by_function": {row["function"]: row["self"] for row in rows if row["self"] >= 0.002},
    }


def collect_shard_stats(runner: Any, test_runner: Any, tests: list[str], output: Path, basetemp: str) -> None:
    mode, kind = os.environ["PROBE_MODE"], os.environ["PROBE_KIND"]
    folder = Path(os.environ["PROBE_OUT"])
    report: dict[str, Any] = {"mode": mode, "kind": kind, "files": tests, "pid": os.getpid()}
    captured: dict[str, Any] = {}
    if mode != "nocov":
        report["missing"] = instrument()
        switch_contexts(mode)
        capture_dependencies(captured)
    (folder / "child.pid").write_text(str(os.getpid()))
    profiler = start_profiler(kind)
    process, thread, wall = time.process_time(), time.thread_time(), time.perf_counter()
    try:
        COLLECT(runner, test_runner, tests, output, basetemp)
    finally:
        report["child_process_cpu"] = time.process_time() - process
        report["child_main_thread_cpu"] = time.thread_time() - thread
        report["child_wall"] = time.perf_counter() - wall
        try:
            report["profile"] = stop_profiler(profiler, folder)
        except Exception as error:  # noqa: BLE001
            report["profile_error"] = repr(error)
        report["phases"] = dict(PHASES)
        with LOCK:
            report["functions"] = {
                name: {"calls": int(row[0]), "cpu": row[1], "wall": row[2]} for name, row in CALLS.items()
            }
            report["wrapped_outer_cpu"] = OUTER["cpu"]
        if output.is_file():
            collected = json.loads(output.read_text())
            report["cpu"] = collected.get("cpu")
            report["status"] = collected.get("status")
        if "args" in captured:
            try:
                report["dependency_checks"] = check_dependencies(captured, folder)
            except Exception as error:  # noqa: BLE001
                report["dependency_checks_error"] = repr(error)
        (folder / "probe.json").write_text(json.dumps(report, indent=1, sort_keys=True))


selection.run_stats_with_flake_ledger = run_stats_with_flake_ledger
selection.collect_shard_stats = collect_shard_stats

if __name__ == "__main__":
    selection.run_selected(Path(sys.argv[1]), (int(sys.argv[2]), int(sys.argv[3])), *sys.argv[4:])

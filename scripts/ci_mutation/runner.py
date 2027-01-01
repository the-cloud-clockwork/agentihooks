import ast
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import tomlkit

from scripts.ci_mutation import aside, kept, lost
from scripts.ci_mutation.clearances import load_clearances
from scripts.ci_mutation.killers import KillMemory
from scripts.ci_mutation.mutant_shards import function_name, holds, split_names, unit_cost
from scripts.ci_mutation.probe import mark_probe_results, probe_results
from scripts.ci_mutation.report import evaluate, survivor_text
from scripts.ci_mutation.scope import select_tests
from scripts.ci_mutation.selection import mutation_counts
from scripts.ci_mutation.stats import SharedStats, stats_key, write_shared
from scripts.ci_mutation.stats_cache import PHASE, phase

IDENTITY = "scripts/ci_mutation/identity.py"
WATCH_S = 0.1
COPIED = (
    "profiles",
    "docs",
    ".github",
    ".semgrep",
    ".semgrep-incidents",
    "feature-map.d",
    "evidence",
    "observability",
    "docker/swarm-node",
    ".agentihooks/conditions",
    "deploy/helm/agentihooks-swarm/ci",
    "deploy/helm/agentihooks-swarm/templates",
    "deploy/helm/agentihooks-swarm/values.yaml",
    "deploy/worker",
)


def run_process(command: list[str], cwd: Path, timeout: float, log: Path) -> int | None:
    return measure_process(command, cwd, timeout, log)[0]


def measure_process(
    command: list[str], cwd: Path, timeout: float, log: Path, watch: Callable[[int], None] | None = None
) -> tuple[int | None, int]:
    """Run command like run_process and also return the peak resident bytes of the largest process its tree reaped,
    as wait4 reports it for the child. A watch is called with the child's pid every WATCH_S until the child ends."""
    with log.open("w") as stream:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        reaped: list[tuple[int, int, Any]] = []
        reaper = threading.Thread(target=lambda: reaped.append(os.wait4(process.pid, 0)))
        reaper.start()
        try:
            if watch is None:
                reaper.join(timeout)
            else:
                deadline = time.monotonic() + timeout
                while reaper.is_alive() and (left := deadline - time.monotonic()) > 0:
                    watch(process.pid)
                    reaper.join(min(WATCH_S, left))
        finally:
            ended = not reaper.is_alive()
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            reaper.join()
        _, status, usage = reaped[0]
        process.returncode = os.waitstatus_to_exitcode(status)
        return (process.returncode if ended else None), usage.ru_maxrss * 1024


def failing_tests(log: Path) -> list[str]:
    if not log.is_file():
        return []
    named = {}
    for line in log.read_text(errors="replace").splitlines():
        kind, _, rest = line.partition(" ")
        test = rest.partition(" - ")[0]
        if kind in ("FAILED", "ERROR") and ".py" in test:
            named.setdefault(test, rest)
    return list(named.values())


def echo_cache_report(log: Path) -> None:
    for line in log.read_text(errors="replace").splitlines() if log.is_file() else []:
        if line.startswith(("Mutation stats cache:", PHASE)):
            print(line)


def path_parts(node: ast.AST, bindings: dict[str, ast.AST]) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.Name):
        if node.id == "__file__":
            return [""]
        if node.id not in bindings:
            return []
        return path_parts(bindings[node.id], {key: value for key, value in bindings.items() if key != node.id})
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [part for value in node.elts for part in path_parts(value, bindings)]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return [
            str(Path(left) / right)
            for left in path_parts(node.left, bindings)
            for right in (path_parts(node.right, bindings) or ["**/*"])
        ]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"Path", "str"} and node.args:
        return path_parts(node.args[0], bindings)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "resolve":
        return path_parts(node.func.value, bindings)
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        return path_parts(node.value, bindings)
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
        return path_parts(node.value.value, bindings)
    return []


def read_paths(call: ast.Call, bindings: dict[str, ast.AST]) -> list[str]:
    if isinstance(call.func, ast.Name) and call.func.id == "open" and call.args:
        return path_parts(call.args[0], bindings)
    if not isinstance(call.func, ast.Attribute):
        return []
    operation = call.func.attr
    if operation in {"run", "Popen", "call", "check_call", "check_output"}:
        return path_parts(call.args[0], bindings) if call.args else []
    if operation not in {"read_text", "read_bytes", "open", "glob", "rglob", "iterdir", "is_file", "is_dir", "exists"}:
        return []
    paths = path_parts(call.func.value, bindings)
    if operation in {"glob", "rglob", "iterdir"}:
        patterns = ["*"] if operation == "iterdir" else path_parts(call.args[0], bindings)
        prefix = "**/" if operation == "rglob" else ""
        return [str(Path(path) / (prefix + pattern)) for path in paths for pattern in patterns]
    return paths


def fixture_literals(node: ast.AST) -> list[str]:
    nodes = list(ast.walk(node))
    bindings = {
        target.id: assignment.value
        for assignment in nodes
        if isinstance(assignment, ast.Assign)
        for target in assignment.targets
        if isinstance(target, ast.Name)
        and target.id not in {part.id for part in ast.walk(assignment.value) if isinstance(part, ast.Name)}
    }
    functions = {function.name: function for function in nodes if isinstance(function, ast.FunctionDef)}
    calls = [part for part in nodes if isinstance(part, ast.Call)]
    parameters = {}
    for call in calls:
        if isinstance(call.func, ast.Name) and call.func.id in functions:
            for parameter, value in zip(functions[call.func.id].args.args, call.args):
                if parameter.arg not in {part.id for part in ast.walk(value) if isinstance(part, ast.Name)}:
                    parameters.setdefault(parameter.arg, []).append(value)
        if isinstance(call.func, ast.Attribute) and call.func.attr == "parametrize" and len(call.args) >= 2:
            names = path_parts(call.args[0], bindings)
            if len(names) == 1:
                bindings[names[0]] = call.args[1]
    bindings.update({name: ast.List(elts=values) for name, values in parameters.items()})
    return [path for call in calls for path in read_paths(call, bindings)]


def fixture_candidates(root: Path, work: Path, literal: str) -> list[Path]:
    relative = Path(literal)
    if not relative.parts or relative.is_absolute() or ".." in relative.parts:
        return []
    if any(len(part) > 255 for part in relative.parts) or relative == Path("pyproject.toml"):
        return []
    target = root / relative
    if any(part.is_symlink() for part in (target, *target.parents) if part != root):
        return []
    if target.is_dir():
        return list(target.rglob("*"))
    if (work / relative).is_file():
        return []
    return list(root.glob(literal))


def imported_test_modules(root: Path, source: Path) -> set[Path]:
    if not source.is_file():
        return set()
    modules = {
        name
        for node in ast.walk(ast.parse(source.read_text()))
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "tests"
        for name in (node.module, *(f"{node.module}.{alias.name}" for alias in node.names))
    }
    return {root / Path(*module.split(".")).with_suffix(".py") for module in modules}


def selected_sources(root: Path, tests: list[str]) -> set[Path]:
    sources = {root / test.split("::")[0] for test in tests}
    for source in tuple(sources):
        sources.update(imported_test_modules(root, source))
    for source in tuple(sources):
        sources.update(parent / "conftest.py" for parent in source.parents if parent.is_relative_to(root))
    return sources


def fixture_files(root: Path, work: Path, tests: list[str]) -> list[str]:
    sources = selected_sources(root, tests)
    tracked = (
        set(subprocess.check_output(["git", "ls-files", "-z"], cwd=root, text=True).split("\0"))
        if (root / ".git").exists()
        else None
    )
    files = set()
    checked: set[Path] = set()
    candidates: dict[str, list[Path]] = {}
    for source in sorted(sources):
        if not source.is_file():
            continue
        for literal in fixture_literals(ast.parse(source.read_text())):
            if literal not in candidates:
                candidates[literal] = fixture_candidates(root, work, literal)
            for candidate in candidates[literal]:
                if candidate in checked:
                    continue
                checked.add(candidate)
                name = candidate.relative_to(root)
                if tracked is not None and name.as_posix() not in tracked:
                    continue
                if name == Path("pyproject.toml") or any(
                    part in {".git", "__pycache__", work.name} for part in name.parts
                ):
                    continue
                if candidate.name.startswith(".env") and candidate.suffix not in {
                    ".example",
                    ".sample",
                    ".template",
                    ".dist",
                }:
                    continue
                if any(part.is_symlink() for part in (candidate, *candidate.parents) if part != root):
                    continue
                if candidate.is_file() and candidate.suffix != ".pyc" and not (work / name).exists():
                    files.add(name.as_posix())
    return sorted(files)


# mutmut copies the workspace into mutants/ before any test runs, so the workspace itself is only read.
def link_or_copy(source: str, target: str) -> None:
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def prepare_git_inputs(root: Path, work: Path) -> list[str]:
    from hooks.context.conditions import _remote_owner

    if not (root / ".git").exists():
        return []
    metadata, common = (
        Path(path)
        for path in subprocess.check_output(
            ["git", "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"],
            cwd=root,
            text=True,
        ).splitlines()
    )
    subprocess.run(["git", "init", "--quiet", "--template=", str(work)], check=True)
    target = work / ".git"
    (target / "objects/info/alternates").write_text(f"{common / 'objects'}\n")
    shutil.copy2(metadata / "HEAD", target / "HEAD")
    for source in (metadata / "index", common / "packed-refs"):
        if source.is_file():
            shutil.copy2(source, target / source.name)
    shutil.copytree(common / "refs", target / "refs", dirs_exist_ok=True)
    if (moves := metadata / "logs/HEAD").is_file():
        (target / "logs").mkdir(exist_ok=True)
        shutil.copy2(moves, target / "logs/HEAD")
    owner = _remote_owner(root)
    if owner != "":
        origin = f"https://github.com/{owner}/mutation-sandbox.git" if owner else "unresolved"
        subprocess.run(["git", "-C", str(work), "config", "remote.origin.url", origin], check=True)
    return [".git/"]


def prepare_workspace(root: Path, work: Path, paths: list[str], tests: list[str]) -> None:
    for name in ("hooks", "scripts", "tests", *COPIED):
        source = root / name
        if source.is_dir():
            shutil.copytree(
                source,
                work / name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", work.name),
                copy_function=link_or_copy,
                symlinks=True,
            )
        elif source.is_file():
            target = work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(source, target)
    root_files = sorted(
        path.name
        for path in root.iterdir()
        if path.is_file()
        and not path.is_symlink()
        and path.name != "pyproject.toml"
        and (path.name == ".test_durations" or not path.name.startswith("."))
    )
    for name in root_files:
        shutil.copy(root / name, work / name)
    extra_files = fixture_files(root, work, tests)
    for name in extra_files:
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(root / name, work / name)
    git_files = prepare_git_inputs(root, work)
    pytest_args = ["-q", "-x", "-o", "addopts=", "-p", "pytest_asyncio.plugin"]
    # pytest would load the plugin from its own mutated copy, whose hooks raise in mutmut's forced fail run.
    if IDENTITY not in paths:
        pytest_args += ["-p", "scripts.ci_mutation.identity", *(f"--mutated-path={path}" for path in paths)]
    project = tomlkit.parse((root / "pyproject.toml").read_text())
    project["tool"]["mutmut"] = {
        "source_paths": [
            "hooks/",
            "scripts/",
            *([".github/coverage/"] if any(path.startswith(".github/coverage/") for path in paths) else []),
            *(["tests/"] if any(path.startswith("tests/") for path in paths) else []),
        ],
        "only_mutate": paths,
        "also_copy": [
            *(name if (root / name).is_file() else f"{name}/" for name in COPIED),
            *root_files,
            *git_files,
            *(f"{name}/" for name in sorted({Path(path).parts[0] for path in extra_files})),
        ],
        "pytest_add_cli_args": pytest_args,
    }
    (work / "pyproject.toml").write_text(tomlkit.dumps(project))


def seed_measured_shard(stats: SharedStats, key: str, work: Path) -> str:
    plan_path = stats.folder.parent / "plan.json"
    if plan_path.is_file():
        plan = json.loads(plan_path.read_text())
        probe_results(plan)
        if plan["head"] != stats.head or key not in plan["keys"]:
            return "measured mutation plan stale for this commit or selection"
        shutil.copy(plan_path, work / "shard-plan.json")
    if (killers := stats.folder.parent / "killers").is_dir():
        shutil.copytree(killers, work / "killers")
    if plan_path.is_file() and plan.get("splits"):
        # Kept beside the killers, the slices reach the next run's plan through the cache.
        KillMemory(work / "killers").keep_splits(plan["splits"])
    return ""


def timed(
    work: Path, results: dict[str, list[dict[str, Any]]], index: int, begun: float
) -> dict[str, list[dict[str, Any]]]:
    """Note on each row the seconds this run measured for its mutant and the worker seconds the plan charged for it,
    with the head the early stage ran."""
    path = work / "shard-plan.json"
    plan: dict[str, Any] = json.loads(path.read_text()) if path.is_file() else {"assignments": {}}
    early = plan.get("probe", {}).get("results", {})
    spent = KillMemory(work / "killers").spent(begun)
    for row in (row for rows in results.values() for row in rows):
        name = row.get("name", "")
        if name in spent:
            row["seconds"] = spent[name]
        if name in plan["assignments"]:
            head = 1.25 * plan["splits"][function_name(name)].get("head_seconds", 0.0) if name in early else 0.0
            row["planned"] = unit_cost(plan, name, index) + head
    return results


def named_by_plan(stats: SharedStats | None) -> dict[str, str]:
    """Give each module the measured plan does not grade its reason: no room in this gate, statistics that were lost,
    or a selected test that fails."""
    path = stats.folder / "plan.json" if stats is not None and stats.part is None else None
    plan: dict[str, Any] = json.loads(path.read_text()) if path is not None and path.is_file() else {}
    failing: dict[str, list[str]] = plan.get("failing", {})
    missing: dict[str, list[int]] = plan.get("lost", {})
    return {
        **dict.fromkeys(plan.get("left", ()), kept.LEFT),
        **{module: lost.reason(parts) for module, parts in missing.items()},
        **{module: aside.reason(tests) for module, tests in failing.items()},
    }


def run_selection(command: list[str], work: Path, deadline: float, stats: SharedStats | None, gate: bool) -> int | None:
    """Run the selection step. A statistics part that dies without naming a failing test runs once more in the time
    left; one of several parts of a gate sets its failing tests aside."""
    log, died = work / "run.log", work / "run-died.log"
    part = None if stats is None else stats.part

    def attempt(without: list[str]) -> int | None:
        shutil.rmtree(work / "mutants", ignore_errors=True)
        return run_process([*command, *without], work, deadline - time.monotonic(), log)

    def run(without: list[str]) -> int | None:
        status = attempt(without)
        if not status or part is None or died.exists() or failing_tests(log) or time.monotonic() >= deadline:
            return status
        log.replace(died)
        last = (died.read_text(errors="replace").rstrip().splitlines() or ["no output"])[-1]
        told = f"Mutation statistics part {part[0]} ended with exit {status} and named no failing test"
        print(f"::warning title=Mutation statistics part run again::{told}; running it once more: {last}", flush=True)
        return attempt(without)

    if stats is None or part is None or part[1] == 1 or not gate:
        return run([])
    return aside.run_without_failing(run, lambda: failing_tests(log), aside.record(stats.folder, part[0]))


def mutate_files(
    root: Path,
    work: Path,
    selected: dict[str, tuple[set[int], list[str]]],
    deadline: float,
    shard: tuple[int, int],
    stats: SharedStats | None,
    first: tuple[str, ...] = (),
) -> tuple[dict[str, list[dict]], str]:
    from scripts.ci_mutation.continuation import REPORT_SECONDS, completed

    finished = completed(root)
    tests = sorted({test for _, chosen in selected.values() for test in chosen})
    started, begun = time.monotonic(), time.time()
    prepare_workspace(root, work, list(selected), tests)
    selection = work / "changed-lines.json"
    direct_path = root / ".mutation-direct.json"
    direct = json.loads(direct_path.read_text()) if direct_path.is_file() else {}
    selection.write_text(
        json.dumps(
            {
                path: {
                    "lines": sorted(lines),
                    "tests": chosen,
                    "direct": direct.get(path, []),
                    "first": list(first),
                    **(
                        {"kept": sorted(name for name in finished if name.rpartition(".")[0] == kept.module(path))}
                        if any(name.rpartition(".")[0] == kept.module(path) for name in finished)
                        else {}
                    ),
                }
                for path, (lines, chosen) in selected.items()
            }
        )
    )
    log = work / "run.log"
    shard_args = [str(part) for part in shard]
    stats_args = []
    if stats:
        key = stats_key(stats.head, selected)
        if stats.part:
            phase("workspace preparation", started)
            stats_args = ["collect", str(stats.folder / f"part-{stats.part[0]}.json"), key, *map(str, stats.part)]
        else:
            shared = work / "shared-stats.json"
            if reason := write_shared(stats.folder, key, shared, lost.planned(stats.folder.parent)):
                return {}, reason
            if reason := seed_measured_shard(stats, key, work):
                shared.unlink()
                return {}, reason
            stats_args = ["reuse", str(shared)]
    command = [sys.executable, "-m", "scripts.ci_mutation.selection", str(selection), *shard_args, *stats_args]
    reserve = min(REPORT_SECONDS, max(0.0, deadline - started - 10.0)) if not (stats and stats.part) else 0.0
    status = run_selection(command, work, deadline - reserve, stats, (root / kept.PLAN).is_file())
    reason = "over budget" if status is None else ""
    recover = not (stats and stats.part) and any((work / "mutants").rglob("*.py.meta"))
    if status is None and not recover:
        return {}, "over budget"
    if status is not None and status != 0:
        if failing := failing_tests(log):
            return {}, f"mutmut failed with exit {status}; failing tests: {'; '.join(failing)}; see {log}"
        reason = f"mutmut failed with exit {status}; see {log}"
        if not recover:
            return {}, reason
    if stats and stats.part:
        echo_cache_report(log)
        return {path: [] for path in selected}, ""
    result_path = work / "results.json"
    reporting = time.monotonic()
    status = run_process(
        [sys.executable, "-m", "scripts.ci_mutation.report", str(result_path), *shard_args, *selected],
        work,
        deadline - time.monotonic(),
        work / "report.log",
    )
    print(f"Mutation report seconds: {time.monotonic() - reporting:.3f}", flush=True)
    if status is None:
        return {}, "over budget"
    if status != 0:
        return {}, f"report failed with exit {status}; see {work / 'report.log'}"
    return timed(work, mark_probe_results(work, json.loads(result_path.read_text())), shard[0], begun), reason


def record_shard_measurement(
    report: dict[str, Any],
    output: Path,
    stats: SharedStats | None,
    started: float,
    budget: float,
    shard: tuple[int, int],
) -> None:
    """Record the shard's expected and graded mutant counts, owning names by the plan or by sorted slice per run."""
    if stats is None or stats.part is not None:
        return
    plan_path = stats.folder / "plan.json"
    plan = json.loads(plan_path.read_text()) if plan_path.is_file() else None
    runs: dict[str, dict[str, int | None]] = {}
    for path in output.glob("*/mutants/**/*.py.meta"):
        runs.setdefault(path.relative_to(output).parts[0], {}).update(json.loads(path.read_text())["exit_code_by_key"])
    if plan is None:
        owned = {name for codes in runs.values() for name in sorted(codes)[shard[0] :: shard[1]]}
    else:
        owned = {name for name, assignment in plan["assignments"].items() if holds(assignment, shard[0])}
    completed = {
        name for codes in runs.values() for name, status in codes.items() if status is not None and name in owned
    }
    graded = max(
        len(completed),
        sum(
            count
            for file in report["files"]
            if file["path"] not in report.get("kept", ())
            for status, count in file["counts"].items()
            if status != "not checked"
        )
        + sum(row["status"] != "not checked" for entry in report.get("units", []) for row in entry["rows"])
        + sum(
            row["name"] in owned and row["status"] != "not checked"
            for entry in report.get("partial", ())
            for row in entry["rows"]
        ),
    )
    exhausted = any(entry["reason"] == "over budget" for entry in report["not_mutated"])
    report["shard"] = {
        "index": shard[0],
        "total": shard[1],
        "budget_seconds": budget,
        "wall_seconds": time.monotonic() - started,
        "expected": len(owned),
        "graded": graded,
        "complete": graded == len(owned) and not report["not_mutated"],
        "budget_exhausted": exhausted,
        "estimated_worker_seconds": sum(unit_cost(plan, name, shard[0]) for name in owned) if plan else 0.0,
    }
    report.update(kept.planned(report, plan))
    print(json.dumps({"shard": report["shard"]}), flush=True)


def grade_shard_rows(
    report: dict[str, Any],
    path: str,
    rows: list[dict],
    lines: set[int],
    cleared: dict,
    split: set[str],
) -> dict[str, Any]:
    if units := [row for row in rows if row["name"] in split]:
        report.setdefault("units", []).append({"path": path, "lines": sorted(lines), "rows": units})
    graded = [row for row in rows if row["name"] not in split]
    report.setdefault("graded", []).append({"path": path, "lines": sorted(lines), "rows": graded})
    return evaluate(path, graded, lines, cleared)


def split_plan_names(stats: SharedStats | None) -> set[str]:
    if stats is None or not (stats.folder / "plan.json").is_file():
        return set()
    return split_names(json.loads((stats.folder / "plan.json").read_text()))


def holds_no_mutant(root: Path, path: str, lines: set[int], selection: dict[str, list[str]] | None) -> bool:
    """Tell whether a changed file holds no function, or was planned without a test and holds no mutant on its lines."""
    source = root / path
    if not source.is_file():
        return False
    text = source.read_text()
    if not kept.holds_functions(text):
        return True
    return selection is not None and not selection[path] and not mutation_counts(path, text, lines)[0]


def run_gate(
    root: Path,
    changes: dict[str, set[int]],
    output: Path,
    budget: float,
    shard: tuple[int, int] = (0, 1),
    stats: SharedStats | None = None,
    first: tuple[str, ...] = (),
) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    deadline = started + budget
    cleared = load_clearances(root)
    selection_path = root / ".mutation-selection.json"
    selection = json.loads(selection_path.read_text()) if selection_path.is_file() else None
    split = split_plan_names(stats)
    share = kept.take(root, changes, shard[0], stats)
    report: dict[str, Any] = {"files": [], "not_mutated": [], "failed": False, **share.record}
    rows, reasons, selected, failing = dict(share.rows), dict(share.reasons), {}, []
    for path, lines in share.todo.items():
        if holds_no_mutant(root, path, lines, selection):
            rows[path] = []
        elif time.monotonic() >= deadline:
            reasons[path] = "over budget"
        elif tests := (selection[path] if selection is not None else select_tests(root, Path(path))):
            selected[path] = (lines, tests)
        else:
            reasons[path] = "no matching or importing test modules"
    groups = [[path for path in selected if path != IDENTITY], [path for path in selected if path == IDENTITY]]
    for index, group in enumerate(group for group in groups if group):
        if time.monotonic() >= deadline:
            reasons.update(dict.fromkeys(group, "over budget"))
            continue
        work = Path(tempfile.mkdtemp(prefix=f"{index}-", dir=output))
        results, reason = mutate_files(
            root,
            work,
            {path: selected[path] for path in group},
            deadline,
            shard,
            stats and stats.group(index),
            first,
        )
        rows.update({path: [*rows.get(path, []), *found] for path, found in results.items()})
        if reason:
            reasons.update(dict.fromkeys(group, reason))
            failing += failing_tests(work / "run.log") if reason.startswith("mutmut failed") else []
    told = named_by_plan(stats)
    reasons.update(
        {path: told[name] for path in share.todo if path not in reasons and (name := kept.module(path)) in told}
    )
    report.update({"failing_tests": list(dict.fromkeys(failing))} if failing else {})
    for path, lines in share.changes.items():
        if path in reasons:
            report["not_mutated"].append({"path": path, "reason": reasons[path]})
            print(f"{path}: not mutated, {reasons[path]}", flush=True)
            report["failed"] = True
            if rows.get(path):
                report.setdefault("partial", []).append({"path": path, "lines": sorted(lines), "rows": rows[path]})
            continue
        result = grade_shard_rows(report, path, rows[path], lines, cleared, split)
        report["files"].append(result)
        print(json.dumps(result) if path in selected else f"{path}: {kept.note(report, path)}", flush=True)
        if result["failures"]:
            print(survivor_text(result))
            report["failed"] = True
    record_shard_measurement(report, output, stats, started, budget, shard)
    (output / "report.json").write_text(json.dumps(report) + "\n")
    return report

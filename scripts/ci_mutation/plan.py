import argparse
import ast
import json
import math
import os
import re
import subprocess
import time
import zipfile
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from difflib import SequenceMatcher
from functools import cache
from itertools import accumulate
from pathlib import Path
from typing import Any

import yaml

from scripts.ci_cpu_quota import worker_count as quota_workers
from scripts.ci_mutation import kept, scope
from scripts.ci_mutation.browser import needs_browser, needs_docker
from scripts.ci_mutation.scope import discover_changes, graded_green, module_facts, own_bases, select_tests, test_file
from scripts.ci_mutation.selection import estimated_seconds, file_seconds, mutation_counts, partition, stats_shards
from scripts.ci_test_helpers import helpers
from scripts.ci_test_plan import find_record
from scripts.collection_imports import loads_heavy, loads_sdk_when_run, ungrouped_sdk_tests
from scripts.dep_manifest import (
    GLOBAL_FILES,
    MEASURED,
    _git,
    _show,
    _spans,
    affected_units,
    line_units,
    node,
)
from scripts.dep_manifest import changes as recorded_changes

# Upper quartile of measured worker seconds per mutant; stored test timings did not predict the cost.
MUTANT_SECONDS = 5.6
WORKERS = 4
BATCH_RUNNERS = 12
MAX_RUNNER_WAVES = 4
MAX_SHARD_CEILING = BATCH_RUNNERS * MAX_RUNNER_WAVES
SHARD_SETUP_SECONDS = 180.0
SHARD_BUDGET = 1080.0
EARLY_STAGE_SECONDS = 360.0
STATS_BUCKET_SECONDS = 240.0
MAX_STATS_PARTS = 2 * BATCH_RUNNERS
SHARED_STATS_PARTS = 4
STATS_JOB_FIXED_SECONDS = 65.0
STATS_JOB_BUCKET_SECONDS = 160.0
STATS_PART_FIXED_SECONDS = 45.0
STATS_PART_FACTOR = 1.7
UNTIMED_SECONDS = 0.01
GATE_STATS_FILL = 0.9
GATE_SHARD_FILL = 0.9
RECORD_RETRY_SECONDS = 10
STATEMENT_BODIES = ("body", "orelse", "finalbody", "handlers", "cases")
TEST_WORKFLOW = ".github/workflows/test.yml"
COLLECTING_JOBS = {
    TEST_WORKFLOW: ("unit", "unit-selected"),
    ".github/workflows/proofs.yml": ("gate-mutation-stats",),
}
ROOT_CONFTEST = (Path("tests") / "conftest.py").as_posix()
SHARED_BY_EVERY_TEST = {ROOT_CONFTEST, (Path("tests") / "__init__.py").as_posix()}
SCHEDULING_KEYS = {"needs", "if", "timeout-minutes", "outputs"}
RECORD_ERRORS = (subprocess.SubprocessError, OSError, ValueError, KeyError, zipfile.BadZipFile)


def shard_workers() -> int:
    quota = os.environ.get("MUTATION_SHARD_CPU_QUOTA")
    return quota_workers(WORKERS, float(quota) if quota else None)


def shard_capacity(workers: int, budget: float) -> float:
    """Return the worker seconds a shard can spend on mutants once its setup and tail are paid from the budget."""
    return workers * (budget - SHARD_SETUP_SECONDS)


def estimate(
    root: Path,
    changes: dict[str, set[int]],
    selection: dict[str, list[str]] | None = None,
    manifest: dict | None = None,
    everything: bool = False,
    direct: dict[str, list[str]] | None = None,
    count: Callable[[Path, str, set[int]], int] | None = None,
) -> tuple[float, int, list[str]]:
    count = count or graded_mutants
    mutants, tests = 0, set()
    drift = record_drift(root, manifest) if manifest is not None else None
    if drift is not None:
        stale, drifted, paths = drift
        units, unrecorded = changed_recorded_units(root, manifest, changes)
        if "lines" in manifest:
            covering = line_covering_tests(root, manifest, changes, paths, direct)
        else:
            covering = covering_tests(manifest, units | drifted, paths)
        recorded = {}
        for test in manifest["tests"]:
            if not manifest["tests"][test]["units"] or "lines" in manifest and test not in manifest["lines"]:
                stale.add(test_file(test))
                continue
            path, _, name = node(test).partition("[")[0].partition("::")
            recorded.setdefault(path, set()).add(name)
    for path, lines in changes.items():
        chosen = every_test(root) if everything else select_tests(root, Path(path))
        if manifest is not None:
            chosen = sorted({*chosen, *recorded_tests(root, manifest, path, lines)})
        if drift is not None and path not in unrecorded:
            chosen = narrow(root, chosen, covering, recorded, stale)
        if selection is not None:
            selection[path] = chosen
        if not chosen:
            if refusal := scope.untested(root, path, chosen):
                raise SystemExit(refusal)
            continue
        tests.update(chosen)
        mutants += count(root, path, lines)
    return mutants * MUTANT_SECONDS, mutants, sorted(tests)


def graded_mutants(root: Path, path: str, lines: set[int]) -> int:
    """Count the mutants of a file's changed lines, and refuse a changed function that has none."""
    found, ungraded = mutation_counts(path, (root / path).read_text(), lines)
    if ungraded:
        raise SystemExit(f"{path}: not mutated, changed functions produce no mutants: {', '.join(ungraded)}")
    return found


def every_test(root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in (root / "tests").rglob("test_*.py") if path.is_file())


def touches_code(root: Path, base: str, head: str) -> bool:
    names = _git(
        root,
        "diff",
        "--name-only",
        "-z",
        f"{base}...{head}",
        "--",
        "hooks/",
        "scripts/",
        ".github/coverage/",
        *helpers(root),
    ).split("\0")
    return any(name.endswith(".py") for name in names)


def record_failure(error: Exception) -> str:
    detail = getattr(error, "stderr", None)
    if isinstance(detail, bytes):
        detail = detail.decode(errors="replace")
    return f"{type(error).__name__}: {(detail or '').strip() or error}"


def read_record(repository: str) -> tuple[tuple[dict, dict] | None, str]:
    before = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for attempt in (1, 2):
        try:
            return find_record(repository, before), ""
        except RECORD_ERRORS as error:
            reason = record_failure(error)
            print(f"Reading the recorded dev coverage failed on attempt {attempt}: {reason}")
        if attempt == 1:
            time.sleep(RECORD_RETRY_SECONDS)
    return None, reason


def recorded_tests(root: Path, manifest: dict, path: str, lines: set[int]) -> set[str]:
    by_line = line_units((root / path).read_text())
    changed = {f"{path}::{by_line[line]}" for line in lines if line in by_line}
    units = {index for index, unit in enumerate(manifest["units"]) if unit in changed}
    files = {test.partition("::")[0] for test, found in manifest["tests"].items() if units.intersection(found["units"])}
    return {name for name in files if Path(name).name.startswith("test_") and (root / name).is_file()}


def record_drift(root: Path, manifest: dict[str, Any]) -> tuple[set[str], set[int], set[str]] | None:
    """Return the test files, units and paths that changed since the record, or nothing when it cannot narrow.

    A record with the lines of each test narrows past a changed shared input; an older one does not.
    """
    if manifest.get("commit") is None:
        return None
    by_line = "lines" in manifest
    tests: set[str] = set()
    units: set[int] = set()
    paths: set[str] = set()
    for path, old, new in recorded_changes(root, manifest["commit"], "HEAD"):
        if path.startswith("tests/") and path.endswith(".py"):
            reached = helper_tests(root, path, by_line)
            if reached is None:
                return None
            tests.update(reached)
        elif path.endswith(".py") and path.startswith(MEASURED):
            units.update(affected_units(manifest["units"], [(path, old, new)]))
        elif by_line or not shared_input_changed(root, manifest, path):
            paths.add(path)
        else:
            return None
    return tests, units, paths


def shared_input_changed(root: Path, manifest: dict[str, Any], path: str) -> bool:
    """Tell whether a changed file can change what every recorded test reaches."""
    if path.startswith(".github/workflows/"):
        return workflow_changed(root, manifest, path)
    return path in GLOBAL_FILES or path.endswith(".py")


def workflow_changed(root: Path, manifest: dict, path: str) -> bool:
    if manifest.get("version") != 2 or path.endswith(".py"):
        return True
    return path in COLLECTING_JOBS and collection_changed(
        _show(root, manifest["commit"], path), _show(root, "HEAD", path), COLLECTING_JOBS[path]
    )


def collection_changed(old: str | None, new: str | None, jobs: tuple[str, ...]) -> bool:
    # Only the jobs that run the recorded tests, and the jobs whose outputs they read, decide what a test reaches.
    try:
        before, after = (yaml.safe_load(text) for text in (old, new))
        if not all(isinstance(workflow["jobs"][jobs[0]], dict) for workflow in (before, after)):
            return True
        if any(before.get(key) != after.get(key) for key in ("env", "defaults")):
            return True
        named = set(jobs)
        for workflow in (before, after):
            for name in jobs:
                needs = workflow["jobs"].get(name, {}).get("needs", [])
                named.update([needs] if isinstance(needs, str) else needs)
        for name in named:
            old_job, new_job = (
                {key: value for key, value in workflow["jobs"].get(name, {}).items() if key not in SCHEDULING_KEYS}
                for workflow in (before, after)
            )
            if old_job != new_job:
                return True
        return False
    except (TypeError, KeyError, AttributeError, yaml.YAMLError):
        return True


def helper_tests(root: Path, path: str, by_line: bool) -> set[str] | None:
    """Return the test files a changed file under tests reaches, or nothing when it reaches code outside tests.

    With by_line the walk stays inside tests and names only the direct test files of a helper every test loads.
    """
    importers = _importers(root)
    reached = [path]
    for current in reached:
        if by_line and (current in SHARED_BY_EVERY_TEST or not current.startswith("tests/")):
            continue
        module = current.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
        keys = {module, current}
        if Path(current).name in ("conftest.py", "__init__.py"):
            folder = f"{Path(current).parent.as_posix()}/"
            found = {name for name in importers["*"] if name.startswith(folder)}
        else:
            keys.update((Path(current).stem, Path(current).name))
            found = set()
        found.update(name for key in keys for name in importers.get(key, ()))
        if by_line and ROOT_CONFTEST in found:
            found = {name for name in found if Path(name).name.startswith("test_")}
        reached.extend(sorted(found.difference(reached)))
    if not by_line and any(not found.startswith("tests/") for found in reached):
        return None
    return {found for found in reached if Path(found).name.startswith("test_")}


@cache
def _importers(root: Path) -> dict[str, set[str]]:
    found = {"*": set()}
    for path in _git(root, "ls-files", "--", "hooks/*.py", "scripts/*.py", "tests/*.py").splitlines():
        found["*"].add(path)
        for key in _reach_keys(path, (root / path).read_text(errors="replace")):
            found.setdefault(key, set()).add(path)
    return found


def _reach_keys(path: str, source: str) -> set[str]:
    tokens = (token.rstrip(".") for token in re.split(r"[^\w./-]+", source))
    keys = {token for token in tokens if token.endswith(".py")}
    keys.update(Path(key).name for key in list(keys))
    names = [*re.findall(r"\b(?:tests|hooks|scripts)(?:\.\w+)+", source), *_imported(path, source)]
    for name in names:
        keys.update(accumulate(name.split("."), lambda prefix, part: f"{prefix}.{part}"))
    return keys


def _imported(path: str, source: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    package = path.removesuffix(".py").replace("/", ".").split(".")
    names = []
    for found in _import_statements(tree.body):
        if isinstance(found, ast.Import):
            names.extend(alias.name for alias in found.names)
        else:
            parent = package[: len(package) - found.level] if found.level else []
            base = ".".join([*parent, *filter(None, [found.module])])
            names.append(base)
            names.extend(f"{base}.{alias.name}" if base else alias.name for alias in found.names)
    return names


def _import_statements(statements: list) -> Iterator[ast.Import | ast.ImportFrom]:
    for statement in statements:
        if isinstance(statement, ast.Import | ast.ImportFrom):
            yield statement
        for field in STATEMENT_BODIES:
            yield from _import_statements(getattr(statement, field, ()))


def changed_recorded_units(root: Path, manifest: dict, changes: dict[str, set[int]]) -> tuple[set[int], set[str]]:
    index = {unit: number for number, unit in enumerate(manifest["units"])}
    units, unrecorded = set(), set()
    for path, lines in changes.items():
        tree = ast.parse((root / path).read_text())
        spans = _spans(tree)
        new = new_functions(_show(root, manifest["commit"], path), tree)
        for line in lines:
            if inside := [span for span in spans if span[0] <= line <= span[2]]:
                unit = f"{path}::{max(inside)[3]}"
                if unit in index:
                    units.add(index[unit])
                elif max(inside)[3].partition(".")[0] not in new:
                    unrecorded.add(path)
    return units, unrecorded


def new_functions(old: str | None, tree: ast.Module) -> set[str]:
    if old is None:
        return set()
    try:
        known = _known_names(ast.parse(old))
    except SyntaxError:
        return set()
    return {
        statement.name
        for statement in tree.body
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not statement.decorator_list
        and statement.name not in known
        and any(
            isinstance(found, ast.Name) and found.id == statement.name
            for other in tree.body
            if other is not statement
            for found in ast.walk(other)
        )
    }


def covering_tests(manifest: dict[str, Any], units: set[int], paths: set[str]) -> set[str]:
    # A child process loads the selection light bootstrap, whose trampoline hit records nothing, so a test reaching
    # code only there never enters mutmut's statistics and grades nothing.
    return {
        node(test).partition("[")[0]
        for test, found in manifest["tests"].items()
        if units.intersection(found["units"])
        or paths.intersection((*found.get("files", ()), *found.get("outside", ())))
    }


def _statement(node: ast.stmt) -> str | tuple:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return (node.name, *map(ast.dump, node.decorator_list))
    if isinstance(node, ast.ClassDef):
        heads = [*node.bases, *node.keywords, *node.decorator_list]
        return (node.name, *map(ast.dump, heads), *map(_statement, node.body))
    return ast.dump(node)


def _module_key(node: ast.stmt) -> str | tuple:
    if isinstance(node, ast.ClassDef):
        heads = [*node.bases, *node.keywords, *node.decorator_list]
        kept = (
            item
            for item in node.body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            or isinstance(item, (ast.Assign, ast.AnnAssign))
            and isinstance(item.value, ast.Dict)
        )
        return (node.name, *map(ast.dump, heads), *map(_module_key, kept))
    return _statement(node)


def _module_keys(source: str) -> list:
    try:
        return [_module_key(node) for node in ast.parse(source).body]
    except SyntaxError:
        return [source]


def binds_only_new_names(old: str, new: str) -> bool:
    try:
        before, after = ast.parse(old), ast.parse(new)
    except SyntaxError:
        return False
    pending, bound = list(before.body), set()
    for statement in after.body:
        match = next((kept for kept in pending[:1] if _statement(kept) == _statement(statement)), None)
        if match is None:
            match = _extended_table(pending[:1], statement)
        if match is None and isinstance(statement, ast.ImportFrom):
            match = _extended_import(pending, statement)
            present = {ast.dump(alias) for alias in match.names} if match else set()
            bound.update(_bound(alias) for alias in statement.names if ast.dump(alias) not in present)
        elif match is None and isinstance(statement, ast.Import):
            bound.update(_bound(alias) for alias in statement.names)
        elif (
            match is None
            and isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
            and not statement.decorator_list
        ):
            bound.add(statement.name)
        elif (
            match is None
            and isinstance(statement, ast.Assign)
            and all(isinstance(t, ast.Name) for t in statement.targets)
        ):
            bound.update(target.id for target in statement.targets)
        elif match is None:
            return False
        if match is not None:
            pending.remove(match)
    return not pending and "*" not in bound and not bound & _known_names(before)


def _extended_table(candidates: list[ast.stmt], statement: ast.stmt) -> ast.Assign | None:
    return next(
        (
            kept
            for kept in candidates
            if isinstance(kept, ast.Assign)
            and isinstance(statement, ast.Assign)
            and all(isinstance(target, ast.Name) for target in statement.targets)
            and list(map(ast.dump, kept.targets)) == list(map(ast.dump, statement.targets))
            and _adds_entries(kept.value, statement.value)
        ),
        None,
    )


def _adds_entries(old: ast.expr, new: ast.expr) -> bool:
    if type(old) is not type(new) or not isinstance(old, (ast.Dict, ast.List, ast.Tuple, ast.Set)):
        return False
    before, after = (
        list(zip(table.keys, table.values)) if isinstance(table, ast.Dict) else [(None, item) for item in table.elts]
        for table in (old, new)
    )
    kept = [_entry(entry) for entry in before]
    added, position = [], 0
    for entry in after:
        if kept[position : position + 1] == [_entry(entry)]:
            position += 1
        else:
            added.append(entry)
    if (
        position < len(kept)
        or not added
        or any(isinstance(node, ast.Call) for entry in added for node in ast.walk(entry[1]))
    ):
        return False
    if isinstance(old, ast.Dict):
        if not all(isinstance(key, ast.Constant) for key in [*old.keys, *(key for key, _ in added)]):
            return False
        keys = [key.value for key, _ in added]
        return len(set(keys)) == len(keys) and not set(keys) & {key.value for key in old.keys}
    return isinstance(old, ast.Set) or list(map(_entry, after[: len(kept)])) == kept


def _entry(entry: tuple[ast.expr | None, ast.expr]) -> tuple[str, ...]:
    return tuple(map(ast.dump, filter(None, entry)))


def _bound(alias: ast.alias) -> str:
    return (alias.asname or alias.name).partition(".")[0]


def _extended_import(pending: list[ast.stmt], statement: ast.ImportFrom) -> ast.ImportFrom | None:
    names = {ast.dump(alias) for alias in statement.names}
    return next(
        (
            kept
            for kept in pending[:1]
            if isinstance(kept, ast.ImportFrom)
            and (kept.module, kept.level) == (statement.module, statement.level)
            and {ast.dump(alias) for alias in kept.names} <= names
        ),
        None,
    )


def _known_names(tree: ast.Module) -> set[str]:
    known = set()
    for found in ast.walk(tree):
        if isinstance(found, ast.Name):
            known.add(found.id)
        elif isinstance(found, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            known.add(found.name)
        elif isinstance(found, (ast.Import, ast.ImportFrom)):
            known.update(_bound(alias) for alias in found.names)
    return known


def recorded_lines(
    root: Path, manifest: dict, changes: dict[str, set[int]]
) -> tuple[dict[str, set[int]], set[int], set[tuple[str, str]]]:
    lines = {path: set(found) for path, found in changes.items()}
    fallback, tables = set(), set()
    index = {unit: number for number, unit in enumerate(manifest["units"])}
    for path, old, new in recorded_changes(root, manifest["commit"], "HEAD"):
        if not path.endswith(".py") or not path.startswith(MEASURED):
            continue
        if old is None or new is None:
            fallback.update(number for unit, number in index.items() if unit.startswith(f"{path}::"))
            continue
        mapping, affected = {}, set()
        for kind, a, b, c, d in SequenceMatcher(None, old.splitlines(), new.splitlines(), autojunk=False).get_opcodes():
            if kind == "equal" or kind == "replace" and b - a == d - c:
                mapping.update(zip(range(c + 1, d + 1), range(a + 1, b + 1)))
                if kind == "replace":
                    affected.update(range(a + 1, b + 1))
            else:
                for source, start, end in ((old, a, b), (new, c, d)):
                    for first, _, last, name in _spans(ast.parse(source)):
                        if first <= end and start < last and (unit := f"{path}::{name}") in index:
                            fallback.add(index[unit])
        headers = {
            line: index[unit]
            for first, body, _, name in _spans(ast.parse(old))
            if (unit := f"{path}::{name}") in index
            for line in range(first, body)
        }
        fallback.update(headers[line] for line in affected if line in headers)
        if not binds_only_new_names(old, new) and _module_keys(old) != _module_keys(new):
            fallback.update(number for unit, number in index.items() if unit.startswith(f"{path}::"))
        extended = extended_tables(old, new)
        tables.update((path, name) for name in extended)
        lines[path] = (
            affected
            | {mapping[line] for line in changes.get(path, ()) if line in mapping}
            | table_reads(ast.parse(old), extended)
        )
    return lines, fallback, tables


def extended_tables(old: str, new: str) -> dict[str, bool]:
    before = list(ast.parse(old).body)
    return {
        target.id: isinstance(statement.value, ast.Dict)
        for statement in ast.parse(new).body
        if _extended_table(before, statement)
        for target in statement.targets
    }


def table_reads(tree: ast.Module, tables: dict[str, bool]) -> set[int]:
    # A lookup that raises on a missing key reaches a new entry only for a test that passes that new key.
    guarded = {
        id(node)
        for found in ast.walk(tree)
        if isinstance(found, ast.Try) and found.handlers
        for statement in found.body
        for node in ast.walk(statement)
    }
    keyed = {
        id(found.value) for found in ast.walk(tree) if isinstance(found, ast.Subscript) and id(found) not in guarded
    }
    return {
        found.lineno
        for found in ast.walk(tree)
        if isinstance(found, ast.Name)
        and found.id in tables
        and isinstance(found.ctx, ast.Load)
        and not (tables[found.id] and id(found) in keyed)
    }


def line_covering_tests(
    root: Path,
    manifest: dict[str, Any],
    changes: dict[str, set[int]],
    paths: set[str],
    direct: dict[str, list[str]] | None = None,
) -> set[str]:
    lines, fallback, tables = recorded_lines(root, manifest, changes)
    if direct is not None:
        direct.update(direct_tests(manifest, lines, changes))
    return {
        node(test).partition("[")[0]
        for test, found in manifest["tests"].items()
        if test not in manifest["lines"]
        or fallback.intersection(found["units"])
        or paths.intersection((*found.get("files", ()), *found.get("outside", ())))
        or any(changed.intersection(manifest["lines"][test].get(path, ())) for path, changed in lines.items())
        or any(
            path in manifest["lines"][test] and re.search(rf"\b{name}\b", file_text(root / test_file(test)))
            for path, name in tables
        )
    }


def direct_tests(manifest: dict, lines: dict[str, set[int]], changes: dict[str, set[int]]) -> dict[str, list[str]]:
    return {
        path: sorted(
            {
                node(test).partition("[")[0]
                for test, covered in manifest["lines"].items()
                if lines[path].intersection(covered.get(path, ()))
            }
        )
        for path in changes
    }


def recorded_direct(root: Path, manifest: dict[str, Any] | None, changes: dict[str, set[int]]) -> dict[str, list[str]]:
    if not manifest or "lines" not in manifest or not manifest.get("commit"):
        return {}
    return direct_tests(manifest, recorded_lines(root, manifest, changes)[0], changes)


def first_tests(
    root: Path, changes: dict[str, set[int]], direct: dict[str, list[str]], known: set[str] = frozenset()
) -> dict[str, list[str]]:
    """Name each changed file's direct tests, adding the test modules and cases the manifest never named.

    known holds the recorded test ids without parameters: a module none of them belongs to is added whole when it
    imports the file, and a module some belong to adds each case it defines whose id is not known, also when it
    reaches the file only through other test modules.
    """
    modules = {test_file(test) for test in known}
    found = {}
    for path in changes:
        recorded = direct.get(path)
        if not recorded:
            found[path] = scope.select_tests(root, Path(path), helpers=False)
            continue
        added = [test for test in scope.select_tests(root, Path(path), helpers=False) if test not in modules]
        for test in scope.select_tests(root, Path(path), helpers=True):
            if test in modules:
                added.extend({f"{test}::{name.replace('.', '::')}" for name in defined_tests(root / test)} - known)
        found[path] = sorted({*recorded, *added})
    return found


@cache
def file_text(path: Path) -> str:
    return path.read_text() if path.is_file() else ""


def defined_tests(path: Path) -> set[str]:
    return {name for name in module_facts(scope.held_text(path))[1] if name.rpartition(".")[2].startswith("test")}


def narrow(
    root: Path, chosen: list[str], covering: set[str], recorded: dict[str, set[str]], stale: set[str]
) -> list[str]:
    kept, by_file = set(), {}
    for test in covering:
        by_file.setdefault(test_file(test), set()).add(test)
    for path in chosen:
        defined = {name.replace(".", "::") for name in defined_tests(root / path)}
        if path in stale or not defined <= recorded.get(path, set()):
            kept.add(path)
        else:
            kept.update(by_file.get(path, ()))
    return sorted(kept) or chosen


def shard_count(seconds: float, mutants: int, target: float, limit: int, budget: float = 1080) -> int:
    wanted = min(limit, math.ceil(seconds / (shard_workers() * target)))
    needed = min(MAX_SHARD_CEILING, math.ceil(seconds / shard_capacity(shard_workers(), budget)))
    return max(1, min(mutants, max(wanted, needed)))


def slowest_bucket(root: Path, tests: list[str], parts: int, seconds: dict[str, float] | None = None) -> float:
    if seconds is None:
        seconds = file_seconds(root, tests)
    buckets = [
        bucket
        for chosen in partition(tests, seconds, parts)
        for bucket in stats_shards(root, chosen, shard_workers(), seconds)
    ]
    return max(sum(seconds[path] for path in bucket) for bucket in buckets)


def weighed_seconds(root: Path, tests: list[str]) -> dict[str, float]:
    """Return the stored seconds of each test case, with an entry no stored time matches at the mean of the others."""
    seconds: dict[str, float] = file_seconds(root, tests, split=True)
    untimed = {test for test in tests if seconds.get(test, math.inf) <= UNTIMED_SECONDS}
    timed = {test: taken for test, taken in seconds.items() if test not in untimed}
    return {**timed, **estimated_seconds(root, timed, sorted(untimed))}


def runner_bucket(parts: int, bucket: float) -> float:
    """Return the test seconds a worker of the runner holds: few parts run side by side on that of the plan job."""
    return bucket * parts if parts <= SHARED_STATS_PARTS else bucket


def stats_part_seconds(bucket: float) -> float:
    """Return the seconds a statistics part takes from its start to its saved times, by its slowest bucket."""
    return STATS_PART_FIXED_SECONDS + STATS_PART_FACTOR * bucket if bucket else 0.0


def stats_part_count(root: Path, tests: list[str], target: float, limit: int) -> tuple[int, float]:
    seconds = weighed_seconds(root, tests)
    tests = sorted(seconds)
    walls = [slowest_bucket(root, tests, parts, seconds) for parts in range(1, limit + 1)]
    for parts in range(limit + 1, MAX_STATS_PARTS + 1):
        if walls[-1] <= STATS_BUCKET_SECONDS:
            break
        walls.append(slowest_bucket(root, tests, parts, seconds))
    reachable = max(target, min(walls))
    enough = [parts for parts, wall in enumerate(walls, 1) if wall <= reachable]
    held = (n for n in enough if n > SHARED_STATS_PARTS or runner_bucket(n, walls[n - 1]) <= STATS_BUCKET_SECONDS)
    parts = next(held, enough[0])
    fewer = [n for n in range(SHARED_STATS_PARTS + 1, parts) if walls[n - 1] <= STATS_JOB_BUCKET_SECONDS]
    parts = min([parts, *fewer], key=lambda n: (n + 1) * (STATS_JOB_FIXED_SECONDS + walls[n - 1]))
    return parts, walls[parts - 1]


def validate_tests(root: Path, tests: list[str]) -> None:
    # A module a clean walk visited cannot reach the SDK, so later walks may skip it.
    clean = set()
    for test in sorted({test_file(entry) for entry in tests}):
        path = root / test
        if loads_heavy(root, test.removesuffix(".py").replace("/", "."), clean):
            raise SystemExit(f"{test}: loads the MCP SDK while collecting")
        source = scope.held_text(path)
        walked = set(clean)
        if not loads_sdk_when_run(root, source, walked):
            clean = walked
        elif outside := ungrouped_sdk_tests(root, source):
            raise SystemExit(f"{test}: loads the MCP SDK without the mcp-sdk worker group: {', '.join(outside)}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="origin/dev")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--target", type=float, default=120)
    parser.add_argument("--stats-target", type=float, default=60)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--repository")
    args = parser.parse_args()
    root = Path.cwd()
    with scope.held_tests(root):
        planned(args, root)
    print(f"Mutation plan CPU seconds: {time.process_time():.1f}")
    return 0


def lap(phase: str, since: float) -> float:
    """Print the seconds a phase of the plan took since the given clock reading and return the reading now."""
    now = time.monotonic()
    print(f"Mutation plan seconds, {phase}: {now - since:.1f}", flush=True)
    return now


def kept_price(rows: list[kept.Row]) -> float | None:
    """Return the mean worker seconds of the mutants of these kept rows, or None when no row holds a time. The
    measured plan charges a mutant without its own record more than its tests ran, so a price never falls under what
    the plan of that run charged."""
    found = [
        max(row.get("planned", 0.0), MUTANT_SECONDS + 1.25 * row.get("seconds", 0.0))
        for row in rows
        if row.keys() & set(kept.TIMES)
    ]
    return sum(found) / len(found) if found else None


def plan_rest(
    root: Path,
    repository: str,
    changes: dict[str, set[int]],
    selection: dict[str, list[str]],
    direct: dict[str, list[str]],
    counts: dict[str, int],
) -> tuple[float, int, list[str]]:
    """Empty the selection of every file an earlier gate graded or this one has no room for, and size the others."""
    from scripts.ci_mutation.measured import HEAD_SECONDS

    clock = time.monotonic()
    mutable = {
        path: lines
        for path, lines in changes.items()
        if selection[path] and kept.holds_functions((root / path).read_text())
    }
    wanted = kept.keys(root, mutable, selection)
    clock = lap("keys of the changed files", clock)
    earlier: dict[str, list[kept.Row]] = {}
    rows = kept.numbered(root, wanted, kept.load(repository, wanted, earlier))
    known = {path: price for path in wanted if (price := kept_price(earlier.get(path, []))) is not None}
    usual = kept_price([row for found in earlier.values() for row in found])
    clock = lap("kept results", clock)
    complete = {path for path, found in rows.items() if kept.settled(found)}
    unfinished = set(rows) - complete
    chosen = {path: selection[path] for path in wanted if path not in complete}
    seconds = file_seconds(root, sorted({test for tests in chosen.values() for test in tests}))
    clock = lap("stored test timings", clock)

    def price(path: str) -> float:
        counts[path] = graded_mutants(root, path, changes[path]) - sum(
            row["status"] in kept.SETTLED for row in rows.get(path, [])
        )
        if (each := known.get(path, usual)) is not None:
            return counts[path] * each
        spent = sum(seconds[test] for test in chosen[path])
        return counts[path] * (MUTANT_SECONDS + 1.25 * (min(spent, HEAD_SECONDS) if direct[path] else spent))

    costs = kept.Prices(chosen, price)
    held = MAX_SHARD_CEILING * shard_capacity(shard_workers(), SHARD_BUDGET - EARLY_STAGE_SECONDS)
    shard_room = GATE_SHARD_FILL * held
    stats_room = GATE_STATS_FILL * BATCH_RUNNERS * shard_workers() * STATS_BUCKET_SECONDS
    healthy = {path: tests for path, tests in chosen.items() if path not in unfinished}
    batch = (
        kept.fill(kept.Prices(healthy, lambda path: costs[path]), healthy, seconds, shard_room, stats_room)
        if healthy
        else []
    )
    if not batch and unfinished:
        batch = [min(unfinished, key=lambda path: (len(chosen[path]), path))]
    priced = sum(costs[path] for path in batch)
    lap(f"mutant counts of {len(counts)} files", clock)
    left = kept.write_plan(root, wanted, rows, batch)
    selection.update({path: [] for path in [*complete, *left]})
    mutants = sum(counts[path] for path in batch)
    print(f"Files of this gate: {len(batch)}, {mutants} mutants priced at {priced:.0f} seconds")
    print(f"Files of this gate priced from earlier results: {len(known.keys() & set(batch))}")
    return mutants * MUTANT_SECONDS, mutants, sorted({test for path in batch for test in chosen[path]})


def planned(args: argparse.Namespace, root: Path) -> None:
    """Size the mutation shards and stats parts for the change from base to head and write them to the outputs."""
    manifest, failure = None, ""
    clock = time.monotonic()
    with ThreadPoolExecutor() as pool:
        if args.repository and touches_code(root, args.base, args.head):
            record = pool.submit(read_record, args.repository)
        bases = own_bases(root, args.base, args.head, graded_green)
        print(f"Mutation bases: {' '.join(bases)}")
        changes = discover_changes(root, bases, args.head)
        if args.repository and not changes:
            print("No change remains to mutate, so the recorded dev coverage is not read.")
        elif args.repository:
            for path in changes:
                select_tests(root, Path(path))
            found, failure = record.result()
            if failure:
                print(
                    "::warning title=Mutation selection fallback::The recorded dev coverage could not be read, so"
                    f" every test module is selected for each changed file: {failure}"
                )
            elif found is None:
                print("No dev test dependency manifest found; tests are selected by import only.")
            else:
                run, manifest = found
                print(f"Recorded coverage from dev run {run['id']} adds the tests that executed a changed function.")
    selection: dict[str, list[str]] = {}
    direct: dict[str, list[str]] = {}
    counts: dict[str, int] = {}
    clock = lap("changes and recorded coverage", clock)
    keeps = bool(args.repository) and os.environ.get("MUTATION_KEPT") == "true"

    def counted(root: Path, path: str, lines: set[int]) -> int:
        if keeps:
            return 0
        counts[path] = graded_mutants(root, path, lines)
        return counts[path]

    seconds, mutants, tests = estimate(root, changes, selection, manifest, bool(failure), direct, counted)
    clock = lap("test selection" if keeps else "test selection and mutant counts", clock)
    known = {node(test).partition("[")[0] for test in manifest.get("tests", {})} if manifest else set()
    direct = first_tests(root, changes, direct or recorded_direct(root, manifest, changes), known)
    clock = lap("first tests", clock)
    if keeps:
        seconds, mutants, tests = plan_rest(root, args.repository, changes, selection, direct, counts)
        clock = time.monotonic()
    if idle := [path for path, found in counts.items() if not found]:
        print(f"Changed files without a mutant, for which no test is traced: {len(idle)}")
        selection.update({path: [] for path in idle})
        tests = sorted(set(tests).intersection(test for chosen in selection.values() for test in chosen))
    validate_tests(root, tests)
    files = sorted({test_file(test) for test in tests})
    browser = str(needs_browser(root, files)).lower()
    docker = str(needs_docker(root, files)).lower()
    (root / ".mutation-selection.json").write_text(json.dumps(selection) + "\n")
    (root / ".mutation-direct.json").write_text(json.dumps(direct) + "\n")
    count = shard_count(seconds, mutants, args.target, args.limit)
    parts, stats = stats_part_count(root, tests, args.stats_target, args.limit)
    lap("test checks and statistics parts", clock)
    (root / ".mutation-plan.json").write_text(json.dumps({"shards": count, "stats_parts": parts}) + "\n")
    print(
        f"Changed line mutants: {mutants}\nEstimated mutation seconds: {seconds:.0f}, slowest stats bucket: {stats:.0f}"
    )
    print(f"Estimated seconds of a statistics part: {stats_part_seconds(runner_bucket(parts, stats)):.0f}")
    print(f"Mutation shards: {count}\nStats parts: {parts}")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a") as stream:
            stream.write(f"shards={json.dumps(list(range(count)))}\n")
            stream.write(f"stats_parts={json.dumps(list(range(parts)))}\n")
            stream.write(f"bases={','.join(bases)}\n")
            stream.write(f"changed={len(changes)}\n")
            stream.write(f"browser={browser}\n")
            stream.write(f"docker={docker}\n")


if __name__ == "__main__":
    raise SystemExit(main())

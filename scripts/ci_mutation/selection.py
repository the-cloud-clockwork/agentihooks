from __future__ import annotations

import ast
import json
import multiprocessing
import os
import re
import sys
import tempfile
import traceback
from collections import Counter
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from time import monotonic, process_time
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from mutmut.utils.format_utils import get_mutant_name

from scripts.ci_cpu_quota import quota_cpus
from scripts.ci_cpu_quota import worker_count as quota_workers
from scripts.ci_mutation import STARTED as PROCESS_STARTED
from scripts.ci_mutation.killers import KillMemory
from scripts.ci_mutation.links import restore_links
from scripts.ci_mutation.memory import limit_process
from scripts.ci_mutation.mutant_shards import shard_names, shard_tests
from scripts.ci_mutation.probe import SHARD_PLAN, read_probe_results, reuse_kills
from scripts.ci_mutation.report import mutation_lines
from scripts.ci_mutation.scope import selects, test_file
from scripts.ci_mutation.stats import read_shared, split_key, write_part
from scripts.ci_mutation.stats_cache import PHASE, phase, report
from scripts.ci_mutation.stats_dependencies import records_within
from scripts.ci_mutation.timeouts import record_memory, retry_timeouts

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from libcst import Module
    from libcst.metadata import MetadataWrapper
    from mutmut.mutation.file_mutation import Mutation
    from mutmut.mutation.pragma_handling import IgnoredCode

GROUP = re.compile(r"xdist_group\(\s*(?:name\s*=\s*)?[\"']([^\"']+)[\"']")
TEST_FUNCTION = re.compile(r"^\s*(?:async )?def test_", re.MULTILINE)
SPLIT_SECONDS = 30.0
STARTED = monotonic()


def changed_mutations(
    filename: str, source: str, changed: set[int], patterns: Sequence[str] | None = None
) -> tuple[Module, list[Mutation]]:
    wrapper, mutations, _ = created_mutations(filename, source, patterns)
    return wrapper.module, on_changed_lines(wrapper, mutations, changed)


def on_changed_lines(wrapper: MetadataWrapper, mutations: list[Mutation], changed: set[int]) -> list[Mutation]:
    """Keep the mutations whose changed source lines meet changed, reusing the positions wrapper resolved before."""
    from libcst.metadata import WhitespaceInclusivePositionProvider

    module = wrapper.module
    positions = wrapper.resolve(WhitespaceInclusivePositionProvider)
    selected = []
    for mutation in mutations:
        position = positions[mutation.original_node]
        if not any(position.start.line <= line <= position.end.line for line in changed):
            continue
        lines = mutation_lines(
            module.code_for_node(mutation.original_node),
            module.code_for_node(mutation.mutated_node),
            position.start.line,
        )
        if changed.intersection(lines):
            selected.append(mutation)
    return selected


def ignored_by(filename: str, source: str, wrapper: MetadataWrapper, patterns: Sequence[str]) -> IgnoredCode:
    """Return the lines the file's pragmas and the given patterns keep from mutation, as mutmut's get_ignored_lines
    does with its config patterns, without loading that config."""
    from mutmut.mutation.pragma_handling import IgnoredCode, PragmaVisitor

    pragmas = PragmaVisitor(filename)
    wrapper.visit(pragmas)
    matched = {
        number
        for number, line in enumerate(source.splitlines(), 1)
        if any(re.search(pattern, line) for pattern in patterns)
    }
    return IgnoredCode(pragmas.no_mutate_lines, pragmas.ignore_node_lines, matched)


def created_mutations(
    filename: str, source: str, patterns: Sequence[str] | None = None
) -> tuple[MetadataWrapper, list[Mutation], list[Mutation]]:
    """Parse source once and return its metadata wrapper with the graded and the possible mutations on it. Lines
    matching patterns carry no mutation; None takes the patterns from mutmut's config, which mutmut loads from the
    working directory."""
    import libcst as cst
    from libcst.metadata import MetadataWrapper
    from mutmut.mutation.file_mutation import NEVER_MUTATE_FUNCTION_NAMES, MutationVisitor
    from mutmut.mutation.mutators import mutation_operators
    from mutmut.mutation.pragma_handling import get_ignored_lines

    class Visitor(MutationVisitor):
        def __init__(self, ignored: IgnoredCode, allowed: Callable[[cst.CSTNode], bool]) -> None:
            super().__init__(mutation_operators, ignored)
            self.allowed = allowed
            self.refused: list[cst.CSTNode] = []

        # mutmut 3.6.0 skips every decorated class, yet a dataclass keeps its methods, so their trampolines work.
        def _skip_node_and_children(self, node: cst.CSTNode) -> bool:
            skipped = super()._skip_node_and_children(node)
            if not skipped or not isinstance(node, cst.FunctionDef | cst.ClassDef) or not node.decorators:
                return skipped
            if not self.allowed(node):
                self.refused.append(node)
                return True
            return isinstance(node, cst.FunctionDef) and node.name.value in NEVER_MUTATE_FUNCTION_NAMES

    wrapper = MetadataWrapper(cst.parse_module(source), unsafe_skip_copy=True)
    ignored = (
        get_ignored_lines(filename, source, wrapper)
        if patterns is None
        else ignored_by(filename, source, wrapper, patterns)
    )
    graded = Visitor(
        ignored,
        lambda node: all(map(is_dataclass, node.decorators)) if isinstance(node, cst.ClassDef) else True,
    )
    wrapper.visit(graded)
    if not any(graded.refused):
        return wrapper, graded.mutations, graded.mutations
    possible = Visitor(ignored, lambda node: True)
    wrapper.visit(possible)
    return wrapper, graded.mutations, possible.mutations


def is_dataclass(decorator) -> bool:
    import libcst as cst

    target = decorator.decorator.func if isinstance(decorator.decorator, cst.Call) else decorator.decorator
    name = target.attr if isinstance(target, cst.Attribute) else target
    return isinstance(name, cst.Name) and name.value == "dataclass"


def binding_decorators(node) -> list:
    import libcst.matchers as m

    return [
        decorator
        for decorator in node.decorators
        if m.matches(decorator.decorator, m.Name("staticmethod") | m.Name("classmethod"))
    ]


def plain_copies(code: str) -> str:
    import libcst as cst
    import libcst.matchers as m

    # Wrappers belong on the trampoline once; copied implementations retain only method binding.
    def plain(node):
        if isinstance(node, cst.FunctionDef) and "__mutmut_" in node.name.value:
            return node.with_changes(decorators=binding_decorators(node))
        if (
            isinstance(node, cst.FunctionDef)
            and node.decorators
            and m.matches(node.decorators[-1].decorator, m.Call(func=m.Name("_mutmut_mutated"), args=[m.DoNotCare()]))
            and any(m.matches(decorator.decorator, m.Name("classmethod")) for decorator in node.decorators)
        ):
            # mutmut flags a class method trampoline only when classmethod is its sole decorator.
            *outer, trampoline = node.decorators
            flag = cst.Arg(cst.Name("True"), keyword=cst.Name("is_classmethod"))
            call = trampoline.decorator.with_changes(args=[*trampoline.decorator.args, flag])
            return node.with_changes(decorators=[*outer, trampoline.with_changes(decorator=call)])
        return node

    module = cst.parse_module(code)
    body = [
        statement.with_changes(body=statement.body.with_changes(body=[plain(node) for node in statement.body.body]))
        if isinstance(statement, cst.ClassDef)
        else plain(statement)
        for statement in module.body
    ]
    return module.with_changes(body=body).code


def bootstrapped(code: str, bootstrap: str) -> str:
    """Return code with bootstrap after its docstring and future imports, which have to stay first."""
    index = 0
    for statement in ast.parse(code).body:
        future = isinstance(statement, ast.ImportFrom) and statement.module == "__future__"
        words = isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)
        if not future and not (words and isinstance(statement.value.value, str)):
            break
        index = statement.end_lineno or index
    lines = code.splitlines(keepends=True)
    return "".join(lines[:index]) + bootstrap + "".join(lines[index:])


def source_identity(code: str, filename: str) -> str:
    import libcst as cst
    import libcst.matchers as m

    def named(node: cst.BaseStatement) -> cst.BaseStatement:
        if not isinstance(node, cst.FunctionDef):
            return node
        if not (
            "__mutmut_" in node.name.value
            or node.name.value.endswith("_orig")
            or any(
                m.matches(decorator.decorator, m.Call(func=m.Name("_mutmut_mutated"))) for decorator in node.decorators
            )
        ):
            return node
        return node.with_changes(decorators=[*node.decorators, cst.Decorator(cst.Name("_mutmut_source_identity"))])

    module = cst.parse_module(code)
    body = [
        statement.with_changes(body=statement.body.with_changes(body=[named(node) for node in statement.body.body]))
        if isinstance(statement, cst.ClassDef)
        else named(statement)
        for statement in module.body
    ]
    index = next(index for index, statement in enumerate(body) if isinstance(statement, cst.FunctionDef | cst.ClassDef))
    identity = get_mutant_name(Path(filename), "").rstrip(".")
    helper = cst.parse_module(
        "def _mutmut_source_identity(function: object) -> object:\n"
        f"    setattr(function, '__module__', {identity!r})\n"
        "    return function\n"
    )
    body[index:index] = helper.body
    return module.with_changes(body=body).code


def mutation_counts(filename: str, source: str, changed: set[int]) -> tuple[int, list[str]]:
    """Count the graded mutants on changed lines and name the changed functions only ungraded mutants reach."""
    from libcst import FunctionDef
    from libcst.metadata import PositionProvider

    wrapper, graded, possible = created_mutations(filename, source)
    positions = wrapper.resolve(PositionProvider)
    found = [
        mutation.contained_by_top_level_function
        for mutation in on_changed_lines(wrapper, graded, changed)
        if isinstance(mutation.contained_by_top_level_function, FunctionDef)
    ]
    reached = set(found)
    outside = [
        mutation
        for mutation in possible
        if isinstance(mutation.contained_by_top_level_function, FunctionDef)
        and mutation.contained_by_top_level_function not in reached
        and positions[mutation.original_node].start.line
        >= positions[mutation.contained_by_top_level_function.body.body[0]].start.line
    ]
    in_body = {mutation.contained_by_top_level_function for mutation in on_changed_lines(wrapper, outside, changed)}
    ungraded = sorted(in_body, key=lambda function: positions[function].start.line)
    return len(found), [function.name.value for function in ungraded]


def selected_mutants(
    filename: str, source: str, changed: set[int], patterns: Sequence[str] | None = None, single: bool = False
) -> tuple[str, list[str]]:
    """Return the mutated source and its mutant names, with ``single`` one mutant for each function: enough to record
    which test reaches it, while a full copy per mutant fills every process that loads the module."""
    from mutmut.mutation.file_mutation import combine_mutations_to_source

    module, selected = changed_mutations(filename, source, changed, patterns)
    if single:
        selected = list({mutation.contained_by_top_level_function: mutation for mutation in selected}.values())
    code, names = combine_mutations_to_source(module, selected)
    if any(getattr(mutation.contained_by_top_level_function, "decorators", None) for mutation in selected):
        code = plain_copies(code)
    if names and filename.startswith(".github/coverage/"):
        code = source_identity(code, filename)
    return code, list(names)


def selected_mutant_names(filename: str, source: str, changed: set[int]) -> list[str]:
    import libcst as cst
    from mutmut.mutation.file_mutation import group_by_top_level_node
    from mutmut.mutation.trampoline_templates import mangle_function_name

    module, selected = changed_mutations(filename, source, changed)
    grouped = group_by_top_level_node(selected)
    names = []
    for statement in module.body:
        if isinstance(statement, cst.FunctionDef):
            functions = [(statement, None)]
        elif isinstance(statement, cst.ClassDef) and isinstance(statement.body, cst.IndentedBlock):
            functions = [
                (method, statement.name.value) for method in statement.body.body if isinstance(method, cst.FunctionDef)
            ]
        else:
            continue
        for function, class_name in functions:
            name = mangle_function_name(name=function.name.value, class_name=class_name)
            names.extend(f"{name}__mutmut_{index + 1}" for index in range(len(grouped.get(function, ()))))
    return names


def keep_selected_tests(stats: dict[str, set[str]], tests_by_prefix: dict[str, set[str]]) -> set[str]:
    kept = set()
    for function, tests in stats.items():
        allowed = tests_by_prefix.get(function.rpartition(".")[0] + ".", set())
        stats[function] = {test for test in tests if any(selects(entry, test) for entry in allowed)}
        kept |= stats[function]
    return kept


def unit_records(root: Path) -> list[dict[str, float]]:
    path = root / ".test_durations"
    return [json.loads(path.read_text())] if path.exists() else []


def traced_records(root: Path) -> list[dict[str, float]]:
    folder = Path(os.environ.get("MUTATION_STATS_CACHE", root / ".mutation-stats-cache"))
    records = (json.loads(path.read_text()) for path in records_within(folder)[0])
    return [record["durations"] for record in records if record["status"] == 0]


def recorded_seconds(records: list[dict[str, float]]) -> dict[str, float]:
    durations = {}
    for record in records:
        for nodeid, seconds in record.items():
            nodeid = re.sub(r"@[^\[\]]*$", "", nodeid)
            durations[nodeid] = max(durations.get(nodeid, 0), seconds)
    return durations


def file_seconds(root: Path, files: list[str], *, split: bool = False) -> dict[str, float]:
    durations = recorded_seconds([*unit_records(root), *traced_records(root)])
    return entry_seconds(durations, files, split=True) if split else estimated_seconds(root, durations, files)


def entry_seconds(durations: dict[str, float], files: list[str], *, split: bool = False) -> dict[str, float]:
    seconds = {} if split else dict.fromkeys(files, 0.01)
    by_file = {}
    for entry in files:
        by_file.setdefault(test_file(entry), []).append(entry)
    matched = set()
    for nodeid, duration in durations.items():
        for entry in by_file.get(test_file(nodeid), ()):
            if selects(entry, nodeid):
                key = nodeid if split else entry
                seconds[key] = seconds.get(key, 0.01) + duration
                matched.add(entry)
    for entry in files:
        if entry not in matched:
            seconds.setdefault(entry, 0.01)
    return seconds


def collect_test_ids(test_runner: Any, files: list[str], workers: int = 1) -> list[str]:
    """Return every test id the entries select, sorted, collecting whole test files on up to ``workers`` processes."""
    names = sorted({test_file(entry) for entry in files})
    context = multiprocessing.get_context("fork")

    def collect(chosen: list[str], output: Path) -> None:
        import pytest

        def finish(session: pytest.Session) -> None:
            output.write_text(json.dumps([item.nodeid for item in session.items]))

        os.environ["MUTANT_UNDER_TEST"] = "stats"
        try:
            status = pytest.main(
                [*test_runner._pytest_add_cli_args, "--collect-only", "-q", "-m", "not wall_clock", *chosen],
                plugins=[SimpleNamespace(pytest_collection_finish=finish)],
            )
            code = int(status not in (0, 5))
        except BaseException:
            traceback.print_exc()
            code = 1
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)

    with tempfile.TemporaryDirectory() as folder:
        processes = []
        for index in range(min(workers, len(names))):
            owned = set(names[index::workers])
            chosen = [entry for entry in files if test_file(entry) in owned]
            output = Path(folder) / f"{index}.json"
            process = context.Process(target=partial(collect, chosen, output))
            process.start()
            processes.append((process, output))
        for process, _ in processes:
            process.join()
        if failed := [process.exitcode for process, _ in processes if process.exitcode != 0]:
            raise SystemExit(failed[0])
        return sorted({test for _, output in processes for test in json.loads(output.read_text())})


def split_files(root: Path, files: list[str], total: int) -> list[list[str]]:
    # Every part must split identically, and each restores its own traced cache.
    return partition(files, estimated_seconds(root, recorded_seconds(unit_records(root)), files), total)


def estimated_seconds(root: Path, durations: dict[str, float], files: list[str]) -> dict[str, float]:
    """Return entry_seconds, weighing a test id or a whole file without a recorded time at the recorded mean per test."""
    seconds = entry_seconds(durations, files)
    recorded = {test_file(node) for node in durations}
    functions = {node.partition("[")[0] for node in durations}
    total = sum(durations.values())
    for path in files:
        if "::" in path:
            if path not in durations and path not in functions:
                seconds[path] = max(seconds[path], total / max(1, len(durations)))
        elif path not in recorded and (root / path).is_file():
            count = len(TEST_FUNCTION.findall((root / path).read_text()))
            seconds[path] = max(seconds[path], count * total / max(1, len(functions)))
    return seconds


def split_entries(root: Path, test_runner: Any, files: list[str], workers: int) -> list[str]:
    """Return what the parts divide: each light test file whole, and the collected test ids of the heavy ones, since
    collecting every id costs each part minutes."""
    seconds = estimated_seconds(root, recorded_seconds(unit_records(root)), files)
    light = {path for path in files if "::" not in path and seconds[path] <= SPLIT_SECONDS}
    heavy = [entry for entry in files if test_file(entry) not in light]
    return sorted([*light, *(collect_test_ids(test_runner, heavy, workers) if heavy else [])])


def partition(files: list[str], seconds: dict[str, float], total: int) -> list[list[str]]:
    # Each part runs on its own runner, so an xdist group may span parts; stats_shards keeps it whole within one.
    parts = [[] for _ in range(total)]
    loads = Counter()
    for path in sorted(files, key=lambda path: (-seconds[path], path)):
        chosen = min(range(total), key=loads.__getitem__)
        parts[chosen].append(path)
        loads[chosen] += seconds[path]
    return [sorted(part) for part in parts]


def stats_shards(root: Path, files: list[str], count: int, seconds: dict[str, float] | None = None) -> list[list[str]]:
    if seconds is None:
        seconds = file_seconds(root, files)
    # Files that share an xdist group never run concurrently in CI, so they share a shard here.
    units, owners, groups = {}, {}, {}
    for number, path in enumerate(files):
        name = test_file(path)
        if name not in groups:
            groups[name] = set(GROUP.findall((root / name).read_text()))
        keys = {f"group {group}" for group in groups[name]} or {name}
        members = [path]
        for unit in sorted({owners[key] for key in keys if key in owners}):
            joined, before = units.pop(unit)
            keys |= joined
            members = before + members
        units[number] = (keys, members)
        owners.update(dict.fromkeys(keys, number))
    shards = [[] for _ in range(max(1, min(count, len(units))))]
    loads = Counter()
    for _, members in sorted(units.values(), key=lambda unit: (-sum(seconds[path] for path in unit[1]), unit[1])):
        chosen = min(range(len(shards)), key=loads.__getitem__)
        shards[chosen].extend(members)
        loads[chosen] += sum(seconds[path] for path in members)
    # pytest drops a package conftest for files given after a file from another folder.
    return [sorted(shard) for shard in shards]


def loaded_files(bases: list[Path], modules: dict[str, ModuleType] = sys.modules) -> list[str]:
    found = set()
    for module in list(modules.values()):
        if origin := getattr(module, "__file__", None):
            path = Path(origin).resolve()
            base = next((base for base in bases if path.is_relative_to(base)), None)
            if base is not None:
                found.add(path.relative_to(base).as_posix())
    return sorted(found)


def run_stats_with_flake_ledger(
    test_runner: Any, tests: list[str], output: Path, *, memory_limit: int | None = None
) -> int:
    if memory_limit is not None:
        limit_process(memory_limit)
    os.environ["MUTANT_UNDER_TEST"] = "stats"
    flakes = output.with_suffix(".flakes.jsonl")
    flakes.unlink(missing_ok=True)
    test_runner._pytest_add_cli_args.extend(["-p", "xdist", "-p", "tests.flake_ledger"])
    previous = os.environ.get("CI_FLAKES")
    os.environ["CI_FLAKES"] = str(flakes)
    try:
        return test_runner.run_stats(tests=tests)
    finally:
        if previous is None:
            os.environ.pop("CI_FLAKES", None)
        else:
            os.environ["CI_FLAKES"] = previous


def collect_shard_stats(runner: Any, test_runner: Any, tests: list[str], output: Path, basetemp: str) -> None:
    from scripts.ci_mutation.timeouts import process_memory

    os.environ["PY_IGNORE_IMPORTMISMATCH"] = "1"
    test_runner._pytest_add_cli_args = [
        *test_runner._pytest_add_cli_args,
        "-p",
        "pytest_rerunfailures",
        "--reruns",
        "1",
        "-m",
        "not wall_clock",
        "--maxfail=0",
        f"--basetemp={basetemp}",
    ]
    measured = bool(os.environ.get("MUTATION_STATS_CACHE"))
    coverage_file = output.with_suffix(".coverage")
    if measured:
        os.environ.pop("COVERAGE_FILE", None)
        config = output.with_suffix(".coveragerc")
        config.write_text(f"[run]\ndata_file = {coverage_file.resolve()}\n")
        test_runner._pytest_add_cli_args.extend(
            [
                "-p",
                "pytest_cov.plugin",
                "--cov=.",
                "--cov-context=test",
                "--cov-report=",
                f"--cov-config={config}",
                "-p",
                "tests.dep_inputs",
            ]
        )
    work = Path.cwd().resolve()
    bases = [
        work / "mutants",
        work,
        *(Path(root).resolve() for root in [os.environ.get("MUTATION_STATS_ROOT")] if root),
    ]
    start = process_time()
    dependencies = {}
    audit = (
        tempfile.TemporaryDirectory(prefix=f"{output.stem}-inputs-", dir=output.parent)
        if measured
        else nullcontext(None)
    )
    with audit as folder:
        previous = {name: os.environ.get(name) for name in ("DEP_INPUTS_DIR", "DEP_INPUTS_ROOT")}
        if folder is not None:
            os.environ["DEP_INPUTS_DIR"] = folder
            os.environ["DEP_INPUTS_ROOT"] = os.environ["MUTATION_STATS_ROOT"]
        try:
            status = run_stats_with_flake_ledger(test_runner, tests, output)
            status = 0 if status == pytest.ExitCode.NO_TESTS_COLLECTED else status
            if folder is not None:
                from subprocess import check_output

                from scripts.ci_mutation.stats_dependencies import measured_dependencies, measured_resource_reads

                root = Path(os.environ["MUTATION_STATS_ROOT"])
                tracked = set(check_output(["git", "ls-files", "-z"], cwd=root, text=True).split("\0"))
                nodes = list(runner.mutmut.duration_by_test)
                dependencies["dependencies"] = measured_dependencies(
                    coverage_file, work / "mutants", root, nodes, tracked
                )
                reads, observed = measured_resource_reads(Path(folder), nodes, tracked)
                dependencies["reads"] = reads
                for node, paths in dependencies["dependencies"].items():
                    if reads.get(node) is None:
                        dependencies["dependencies"][node] = sorted(set(paths) | set(observed.get(node, [])))
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    tests_by_function = {name: sorted(names) for name, names in runner.mutmut.tests_by_mangled_function_name.items()}
    output.write_text(
        json.dumps(
            {
                **dependencies,
                "status": status,
                "cpu": process_time() - start,
                "memory": process_memory(),
                "tests": tests_by_function,
                "durations": runner.mutmut.duration_by_test,
                "files": tests,
                "modules": loaded_files(bases),
            }
        )
    )


def collect_and_exit(runner, test_runner, tests: list[str], output: Path, basetemp: str) -> None:
    try:
        collect_shard_stats(runner, test_runner, tests, output, basetemp)
    except BaseException:
        traceback.print_exc()
        code = 1
    else:
        code = 0
    sys.stdout.flush()
    sys.stderr.flush()
    # A normal child exit joins every thread and child process a test left running, which can wait forever.
    os._exit(code)


def wait_resident_stats(processes: list[tuple[Any, Path]], watch: Any) -> set[int]:
    limited: set[int] = set()
    pending = list(processes)
    while pending:
        watch.sample()
        for process, output in list(pending):
            process.join(timeout=0)
            if process.exitcode is not None:
                assert process.pid is not None
                if watch.finish(process.pid):
                    limited.add(process.pid)
                pending.remove((process, output))
        if pending:
            watch.pause()
    return limited


def resident_stats_result(process: Any, output: Path, watch: Any, limited: set[int]) -> dict[str, Any]:
    from scripts.ci_mutation.memory import MEMORY_EXIT

    code = MEMORY_EXIT if process.pid in limited else process.exitcode
    result: dict[str, Any] = json.loads(output.read_text()) if code == 0 else {"status": code}
    if watch is not None:
        assert process.pid is not None
        if (peak := watch.peaks.pop(process.pid, 0)) > 0:
            result["memory"] = {**result.get("memory", {}), "resident_tree_bytes": peak}
    return result


def run_stats_buckets(
    runner: Any,
    test_runner: Any,
    shards: list[list[str]],
    work: Path,
    *,
    resident_limit: int | None = None,
    observe_resident: bool = True,
) -> list[dict[str, Any]]:
    from scripts.ci_mutation.memory import RESIDENT_BYTES, ResidentWatch

    allowance = RESIDENT_BYTES if resident_limit is None else resident_limit
    watch = ResidentWatch(allowance) if observe_resident or allowance is not None else None
    context = multiprocessing.get_context("fork")
    processes = []
    for index, tests in enumerate(shards):
        output = work / f"stats-{index}.json"
        basetemp = tempfile.mkdtemp(prefix="mutation-stats-")
        process = context.Process(target=collect_and_exit, args=(runner, test_runner, tests, output, basetemp))
        process.start()
        processes.append((process, output))
        if watch is not None:
            assert process.pid is not None
            watch.add(process.pid)
    limited = wait_resident_stats(processes, watch) if watch is not None else set()
    results = []
    for process, output in processes:
        process.join()
        results.append(resident_stats_result(process, output, watch, limited))
    if limited:
        print("memory limit in clean statistics", flush=True)
    if failed := [result["status"] for result in results if result["status"] != 0]:
        print(f"failed to collect stats. runner returned {failed}", flush=True)
        raise SystemExit(1)
    return results


def apply_stats(runner: Any, results: Iterable[dict]) -> None:
    cpu = []
    for result in results:
        for function, tests in result["tests"].items():
            runner.mutmut.tests_by_mangled_function_name[function].update(tests)
        runner.mutmut.duration_by_test.update(result["durations"])
        cpu.append(result["cpu"])
    if not any(runner.mutmut.tests_by_mangled_function_name.values()):
        print("failed to collect stats: no selected test reaches a mutated function", flush=True)
        raise SystemExit(1)
    runner.mutmut.stats_time = sum(cpu)
    runner.save_stats()


def collect_parallel_stats(runner, test_runner, shards: list[list[str]], work: Path) -> None:
    apply_stats(runner, run_stats_buckets(runner, test_runner, shards, work))


def worker_count(requested: int) -> int:
    return quota_workers(requested, quota_cpus()) if os.environ.get("CI") else min(requested, 2)


def shard_collector(collect: Any, shard: tuple[int, int], finished: set[str] | None = None) -> Any:
    def collect_shard_mutants(*, mutant_names: Any) -> tuple[list[Any], Any]:
        mutants, by_path = collect(mutant_names=mutant_names)
        owned = shard_names([key for _, key, _ in mutants], shard) - (finished or set())
        return [mutant for mutant in mutants if mutant[1] in owned], by_path

    return collect_shard_mutants


def collect_file_stats(runner: Any, test_runner: Any, files: list[str], workers: int, work: Path) -> list[dict]:
    def collect(chosen):
        buckets = stats_shards(work, chosen, workers) if chosen else []
        return run_stats_buckets(runner, test_runner, buckets, work)

    if folder := os.environ.get("MUTATION_STATS_CACHE"):
        from scripts.ci_mutation.stats_cache import collect_cached_stats

        changes = json.loads((work / "changed-lines.json").read_text())
        scope = {path: sorted(change["lines"]) for path, change in changes.items()}
        return collect_cached_stats(
            Path(os.environ["MUTATION_STATS_ROOT"]),
            Path(folder),
            scope,
            files,
            test_runner._pytest_add_cli_args,
            collect,
        )
    started = monotonic()
    results: list[dict[str, Any]] = collect(files)
    phase("test run", started)
    return results


def collect_stats_with_flake_ledger(
    runner: Any, test_runner: Any, files: list[str], workers: int, work: Path, output: Path, index: int
) -> list[dict[str, Any]]:
    for flakes in work.glob("stats-*.flakes.jsonl"):
        flakes.unlink()
    try:
        return collect_file_stats(runner, test_runner, files, workers, work)
    finally:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.with_name(f"flakes-{index}.jsonl").write_text(
            "".join(flakes.read_text() for flakes in sorted(work.glob("stats-*.flakes.jsonl")))
        )


def load_or_collect_stats(runner: Any, test_runner: Any, paths: list[str], mode: str, stats: tuple[str, ...]) -> None:
    if mode not in ("", "collect", "reuse"):
        raise ValueError(f"unknown mutation stats mode {mode!r}")
    if mode == "collect":
        report(f"{PHASE} collector startup {STARTED - PROCESS_STARTED:.2f} s")
    for path in paths:
        data = runner.SourceFileMutationData(path=Path(path))
        data.load()
        if data.exit_code_by_key:
            break
    else:
        if mode == "collect":
            output = Path(stats[0])
            write_part(output, stats[1], (int(stats[2]), int(stats[3])), [], divided=[[]] * int(stats[3]))
            output.with_name(f"flakes-{int(stats[2])}.jsonl").write_text("")
        raise SystemExit(0)
    if mode == "reuse":
        apply_stats(runner, read_shared(Path(stats[0])))
        return
    # mutmut resolves source paths against the working directory on every hit; tests may change it.
    config = runner.Config.get()
    relative = config.source_paths
    config.source_paths = [(Path("mutants") / path).resolve() for path in relative]
    workers = worker_count(len(os.sched_getaffinity(0)))
    try:
        if mode == "collect":
            phase("mutant generation", STARTED)
            output, key, index, total = Path(stats[0]), stats[1], int(stats[2]), int(stats[3])
            files = config.pytest_add_cli_args_test_selection
            if total > 1:
                started = monotonic()
                files = split_entries(Path.cwd(), test_runner, files, workers)
                phase("test collection", started)
            split = split_files(Path.cwd(), files, total)
            if deselected := [f"--deselect={test}" for test in stats[4:]]:
                test_runner._pytest_add_cli_args = [*test_runner._pytest_add_cli_args, *deselected]
            results = collect_stats_with_flake_ledger(
                runner, test_runner, split[index], workers, Path.cwd(), output, index
            )
            write_part(output, key, (index, total), results, split_key(split), split)
            raise SystemExit(0)
        shards = stats_shards(Path.cwd(), config.pytest_add_cli_args_test_selection, workers)
        collect_parallel_stats(runner, test_runner, shards, Path.cwd())
    finally:
        config.source_paths = relative


# Text, not a module: a mutated copy of a stand-in module is itself trampolined and cannot serve the trampoline.
LIGHT_MAIN = (
    "_mutmut_light = True\n"
    + """import importlib
import sys


class MutmutProgrammaticFailException(Exception):
    pass


def mangled_name_from_mutant_name(mutant_name):
    assert "__mutmut_" in mutant_name, mutant_name
    return mutant_name.partition("__mutmut_")[0]


def record_trampoline_hit(name):
    pass


def __getattr__(name):
    if name.startswith("__"):
        raise AttributeError(name)
    if getattr(sys.modules.get("mutmut.__main__"), "__getattr__", None) is __getattr__:
        del sys.modules["mutmut.__main__"]
    return getattr(importlib.import_module("mutmut.__main__"), name)
"""
)


LIGHT_BOOTSTRAP = (
    "import sys as _mutmut_sys\n"
    # A process the mutation run did not start would import mutmut's whole engine for three trampoline names.
    "_mutmut_entry = getattr(getattr(_mutmut_sys.modules.get('__main__'), '__spec__', None), 'name', '')\n"
    # The runner, mutated itself inside a nested gate test, still needs the real module for its stats.
    "if 'mutmut.__main__' not in _mutmut_sys.modules and _mutmut_entry != 'scripts.ci_mutation.selection':\n"
    "    import types as _mutmut_types\n"
    "    _mutmut_sys.modules['mutmut.__main__'] = _mutmut_types.ModuleType('mutmut.__main__')\n"
    f"    exec({LIGHT_MAIN!r}, _mutmut_sys.modules['mutmut.__main__'].__dict__)\n"
    "    import mutmut as _mutmut_package\n"
    "    _mutmut_package.__main__ = _mutmut_sys.modules['mutmut.__main__']\n"
)


def run_unit(
    run_tests: Callable[..., int],
    runner: Any,
    mutant_name: str | None,
    tests: list[str],
    chosen: list[str],
    memory: KillMemory,
    engine: Any,
) -> int:
    if tests and not chosen:
        return 0
    peaks = memory.folder.parent / "mutation-memory.jsonl"
    try:
        return run_tests(runner, mutant_name=mutant_name, tests=memory.prepare(mutant_name, chosen))
    except engine.BadTestExecutionCommandsException:
        return 1
    finally:
        record_memory(mutant_name, peaks)


class ForkedChildren(ModuleType):
    def __init__(
        self,
        retry: Callable[[int, int], int | None] | None,
        memory_limit: int | None,
        resident_limit: int | None,
        observe_resident: bool,
    ) -> None:
        from scripts.ci_mutation.memory import RESIDENT_BYTES, ResidentWatch, signal_process

        super().__init__(os.__name__)
        allowance = RESIDENT_BYTES if resident_limit is None else resident_limit
        self.watch = ResidentWatch(allowance) if observe_resident or allowance is not None else None
        self.resident_peaks: dict[int, int] = self.watch.peaks if self.watch is not None else {}
        self.retry = retry
        self.memory_limit = memory_limit
        self.signal_process = signal_process
        self.pids: set[int] = set()
        self.retries: dict[int, int] = {}

    def __getattr__(self, name: str) -> object:
        return getattr(os, name)

    def fork(self) -> int:
        pid = os.fork()
        if pid:
            self.pids.add(pid)
            if self.watch is not None:
                self.watch.add(pid)
        else:
            if self.watch is not None:
                self.watch.close()
            if self.memory_limit is not None:
                limit_process(self.memory_limit)
        return pid

    def wait(self) -> tuple[int, int]:
        from scripts.ci_mutation.memory import MEMORY_EXIT

        while True:
            if self.watch is None:
                pid, status = os.wait()
            else:
                self.watch.sample()
                pid, status = os.waitpid(-1, os.WNOHANG)
                if not pid:
                    self.watch.pause()
                    continue
                if self.watch.finish(pid):
                    status = MEMORY_EXIT << 8
            if pid in self.retries:
                self.pids.discard(pid)
                original = self.retries.pop(pid)
                self.resident_peaks[original] = max(
                    self.resident_peaks.get(original, 0), self.resident_peaks.pop(pid, 0)
                )
                return original, status
            if pid in self.pids:
                self.pids.discard(pid)
                replacement = self.retry(pid, status) if self.retry is not None else None
                if replacement is None:
                    return pid, status
                self.retries[replacement] = pid

    def kill(self, pid: int, sig: int) -> None:
        targets = dict(zip(self.retries.values(), self.retries, strict=True))
        target = targets.get(pid, pid)
        if self.watch is None:
            self.signal_process(target, sig)
        else:
            self.watch.kill(target, sig)


def forked_children(
    retry: Callable[[int, int], int | None] | None = None,
    *,
    memory_limit: int | None = None,
    resident_limit: int | None = None,
    observe_resident: bool = True,
) -> ModuleType:
    return ForkedChildren(retry, memory_limit, resident_limit, observe_resident)


def keep_node_ids() -> None:
    # mutmut's stats plugin reads Item._nodeid, which pytest 9.2 removed in favour of nodeid.
    if pytest.version_tuple >= (9, 2, 0) and not hasattr(pytest.Item, "_nodeid"):
        pytest.Item._nodeid = property(lambda item: item.nodeid)


def run_selected(selection: Path, shard: tuple[int, int], mode: str = "", *stats: str) -> None:
    from textwrap import indent
    from typing import TextIO

    from mutmut import __main__ as runner

    keep_node_ids()
    if not os.environ.get("CI"):
        print("Local mutation worker cap: 2 (mutation and stats)")
    changes = json.loads(selection.read_text())
    config = runner.Config.get()
    config.pytest_add_cli_args_test_selection = config.pytest_add_cli_args_test_selection or sorted(
        {test for change in changes.values() for test in change["tests"]}
    )
    tests_by_prefix = {get_mutant_name(Path(path), ""): set(change["tests"]) for path, change in changes.items()}
    related = set()
    early, _ = read_probe_results(Path(SHARD_PLAN))

    def write_selected(*, out: TextIO, source: str, filename: Path) -> list[str]:
        lines = set(changes[str(filename)]["lines"])
        code, names = selected_mutants(str(filename), source, lines, single=mode == "collect")
        bootstrap = (
            "import os as _mutmut_os\n"
            "import sys as _mutmut_sys\n"
            "from pathlib import Path as _mutmut_Path\n"
            + LIGHT_BOOTSTRAP
            + f"_mutmut_root = _mutmut_Path(__file__).resolve().parents[{len(Path(filename).parts) - 1}]\n"
            "_mutmut_cwd = _mutmut_os.getcwd()\n"
            "if not vars(_mutmut_sys.modules.get('mutmut.__main__', _mutmut_sys)).get('_mutmut_light', False):\n"
            + indent(
                "try:\n"
                "    from mutmut.configuration import Config as _mutmut_Config\n"
                "    try:\n"
                "        _mutmut_os.chdir(_mutmut_root)\n"
                "        _mutmut_config = _mutmut_Config.get()\n"
                "    except FileNotFoundError:\n"
                f"        _mutmut_root = _mutmut_Path({str((Path.cwd() / 'mutants').resolve())!r})\n"
                "        _mutmut_os.chdir(_mutmut_root)\n"
                "        _mutmut_config = _mutmut_Config.get()\n"
                "    if _mutmut_root.name == 'mutants':\n"
                "        _mutmut_config.source_paths = [(_mutmut_root / path).resolve() for path in _mutmut_config.source_paths]\n"
                "finally:\n"
                "    _mutmut_os.chdir(_mutmut_cwd)\n",
                "    ",
            )
        )
        out.write(bootstrapped(code, bootstrap))
        return names

    def collect_selected_stats(test_runner: Any) -> None:
        restore_links()
        load_or_collect_stats(runner, test_runner, list(changes), mode, stats)
        related.update(keep_selected_tests(runner.mutmut.tests_by_mangled_function_name, tests_by_prefix))

    run_tests = runner.PytestRunner.run_tests

    def run_related_tests(self, *, mutant_name, tests):
        if mutant_name is None and not tests and related:
            # The stats shards already passed every selected test, which is all mutmut's clean run repeats.
            if not os.environ.get("MUTANT_UNDER_TEST"):
                return 0
            tests = sorted(related, key=lambda test: runner.mutmut.duration_by_test[test])
            try:
                return run_tests(self, mutant_name=None, tests=tests)
            except runner.BadTestExecutionCommandsException:
                # The stats shards proved these node ids collect, so a usage error here is the forced failure at import.
                return 1
        tests = list(tests)
        return run_unit(run_tests, self, mutant_name, tests, shard_tests(tests, mutant_name, shard[0]), memory, runner)

    memory = KillMemory(
        Path.cwd() / "killers",
        {get_mutant_name(Path(path), ""): change.get("direct", ()) for path, change in changes.items()},
        {test for change in changes.values() for test in change.get("first", ())},
    )

    runner.collect_or_load_stats = collect_selected_stats
    # Every shard generates the same mutants, so names and clearance keys match an unsharded run; each runs its share.
    runner.collect_source_file_mutation_data = shard_collector(
        runner.collect_source_file_mutation_data,
        shard,
        {name for change in changes.values() for name in change.get("kept", [])} if mode != "collect" else set(),
    )
    # The forced fail control passes no tests and would otherwise rerun every selected module.
    runner.PytestRunner.run_tests = reuse_kills(run_related_tests, early)
    # A function's mutants usually die on one test, so later ones run the recorded killer first.
    runner.PytestRunner.execute_pytest = memory.wrap(runner.PytestRunner.execute_pytest)
    # mutmut 3.6.0 writes one copy of a whole function per selected mutant.
    runner.write_all_mutants_to_file = write_selected
    with retry_timeouts(runner, memory, shard[0], run_tests, run_unit) as retry:
        runner.os = forked_children(retry)
        for name in [name for name in sys.modules if name == "scripts" or name.startswith("scripts.")]:
            sys.modules.pop(name)
        runner.cli(["run", "--max-children", str(worker_count(os.cpu_count()))])


if __name__ == "__main__":
    run_selected(Path(sys.argv[1]), (int(sys.argv[2]), int(sys.argv[3])), *sys.argv[4:])

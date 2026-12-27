import ast
import fnmatch
import functools
import hashlib
import itertools
import json
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from scripts.ci_mutation.scope import module_name, resolve_imports, selected_name, selects, test_file

if TYPE_CHECKING:
    from scripts.ci_mutation.stats_dependencies import StoredStats

SCHEMA = 5
CONTEXT_FIELDS = ("schema", "sources", "options", "runtime")
KEY_FIELDS = ("path", "tests")
DYNAMIC_IMPORTS = ("import_module", "__import__", "spec_from_file_location", "module_from_spec")
LOCKFILE = ".github/test-requirements.lock"
EXCLUDES = ".github/test-excludes.txt"
CONSTRAINTS = ".github/test-constraints.txt"
CONFIGURATION = {"pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini", LOCKFILE, ".coveragerc", EXCLUDES, CONSTRAINTS}
# CI rewrites the durations from dev each run; they only order and split tests, and records keep their own durations.
UNKEYED = {".test_durations"}
TRACKED = ("git", "ls-files", "-z")
PHASE = "Mutation stats phase:"
SAVE_SECONDS = 90.0
report = functools.partial(print, flush=True)
encode = functools.partial(json.dumps, sort_keys=True)
Collect = Callable[[list[str]], list[dict[str, Any]]]


def phase_took(name: str, seconds: float) -> None:
    report(f"{PHASE} {name} {seconds:.2f} s")


def phase(name: str, started: float) -> None:
    phase_took(name, time.monotonic() - started)


def loader_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def plugin_names(nodes: list[ast.AST]) -> set[str]:
    return {
        part.value
        for node in nodes
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "pytest_plugins" for target in node.targets)
        for part in ast.walk(node.value)
        if isinstance(part, ast.Constant) and isinstance(part.value, str)
    }


@functools.cache
def file_name(path: str) -> str:
    return Path(path).name


class Scan(NamedTuple):
    """A call that lists files: what it calls, the folders its text constants may name, whether it scans the path of a
    package and the pattern it keeps to."""

    kind: str
    folders: tuple[str, ...]
    packaged: bool
    pattern: str | None


class Facts(NamedTuple):
    """What the walk reads from one source file, whatever tree holds it: the names it imports, those it loads by a
    constant name, its text constants, its scans and whether it loads a module under a computed name."""

    names: tuple[str, ...]
    loaded: tuple[str, ...]
    texts: tuple[str, ...]
    scans: tuple[Scan, ...]
    computed: bool


Matches = dict[tuple[Scan, frozenset[str]], set[str]]


def scan_calls(nodes: list[ast.AST]) -> list[Scan]:
    """Return each different scan among the nodes."""
    scanners = {
        name: name
        for name in ("glob", "rglob", "iterdir", "listdir", "scandir", "walk", "iter_modules", "walk_packages")
    }
    scanners.update(
        (alias.asname or alias.name, alias.name)
        for node in nodes
        if isinstance(node, ast.ImportFrom) and node.module in ("glob", "os", "pkgutil")
        for alias in node.names
        if alias.name in scanners
    )
    scans: dict[Scan, None] = {}
    for node in nodes:
        if not isinstance(node, ast.Call) or (kind := scanners.get(loader_name(node.func) or "")) is None:
            continue
        expressions = [*node.args, *(keyword.value for keyword in node.keywords)]
        if isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id == "ast":
                continue
            expressions.append(node.func.value)
        parts = [part for expression in expressions for part in ast.walk(expression)]
        texts = {part.value for part in parts if isinstance(part, ast.Constant) and isinstance(part.value, str)}
        packaged = any(isinstance(part, ast.Attribute) and part.attr == "__path__" for part in parts)
        first = node.args[0] if node.args and kind in ("glob", "rglob") else None
        pattern = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else None
        scans[Scan(kind, tuple(sorted({text.rstrip("/") + "/" for text in texts})), packaged, pattern)] = None
    return list(scans)


def matched(scan: Scan, names: frozenset[str], resources: dict[str, set[str]]) -> set[str]:
    """Return the files of the tree a scan may find, any of them when it names no folder the tree has."""
    folders = [*scan.folders, *(name.replace(".", "/") + "/" for name in names)]
    scoped = {path for folder in folders for path in resources.get(folder, ())}
    candidates = scoped or {path for paths in resources.values() for path in paths}
    if scan.kind in ("iter_modules", "walk_packages"):
        return {path for path in candidates if Path(path).suffix == ".py"}
    if scan.pattern is None:
        return candidates
    return {
        path
        for path in candidates
        if fnmatch.fnmatchcase(path, scan.pattern) or fnmatch.fnmatchcase(file_name(path), scan.pattern)
    }


def scanned(scans: Iterable[Scan], names: Iterable[str], resources: dict[str, set[str]], matches: Matches) -> set[str]:
    """Return the files the scans of a source file that imports names may find, matching a scan of matches once."""
    found: list[set[str]] = []
    for scan in scans:
        key = (scan, frozenset(names if scan.packaged else ()))
        if key not in matches:
            matches[key] = matched(*key, resources)
        found.append(matches[key])
    return found[0] if len(found) == 1 else set[str]().union(*found)


def discovery_inputs(nodes: list[ast.AST], names: set[str], resources: dict[str, set[str]]) -> set[str]:
    return scanned(scan_calls(nodes), names, resources, {})


@functools.cache
def conftest_candidates(start: str) -> tuple[str, ...]:
    return tuple(str(parent / "conftest.py") for parent in Path(start).parents)


def parsed_source(text: str, package: tuple[str, ...]) -> tuple[list[ast.AST], set[str]]:
    nodes = list(ast.walk(ast.parse(text)))
    imports = (
        (None, None, tuple(alias.name for alias in node.names))
        if isinstance(node, ast.Import)
        else (node.level, node.module, tuple(alias.name for alias in node.names))
        for node in nodes
        if isinstance(node, ast.Import | ast.ImportFrom)
    )
    return nodes, set(resolve_imports(imports, package))


def source_facts(text: str, package: tuple[str, ...]) -> Facts:
    """Read the facts of a source file of the package."""
    nodes, imported = parsed_source(text, package)
    loaders = {name: name for name in DYNAMIC_IMPORTS} | {
        alias.asname or alias.name: alias.name
        for node in nodes
        if isinstance(node, ast.ImportFrom) and node.module in ("importlib", "importlib.util", "builtins")
        for alias in node.names
        if alias.name in DYNAMIC_IMPORTS
    }
    dynamic = [node for node in nodes if isinstance(node, ast.Call) and loader_name(node.func) in loaders]
    called = {id(node.func) for node in dynamic}
    computed = any(id(node) not in called and loader_name(node) in loaders for node in nodes)
    loaded: set[str] = set()
    for node in dynamic:
        first = node.args[0] if node.args else None
        if (
            isinstance(first, ast.Constant)
            and isinstance(first.value, str)
            and not first.value.startswith(".")
            and loaders[loader_name(node.func) or ""] != "spec_from_file_location"
        ):
            loaded.add(first.value)
        else:
            computed = True
    texts = {node.value for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    names = imported | plugin_names(nodes)
    return Facts(
        tuple(sorted(names)),
        tuple(sorted(loaded)),
        tuple(sorted(text for text in texts if text and not text.endswith("/"))),
        tuple(scan_calls(nodes)),
        computed,
    )


def named_files(facts: Facts, modules: dict[str, str], resources: dict[str, set[str]]) -> set[str]:
    """Return the files of the tree a source file names: the modules it imports, with the packages that hold them, and
    the files its text constants spell."""
    names = (name.split(".") for name in (*facts.names, *facts.loaded))
    prefixes = {".".join(parts[: index + 1]) for parts in names for index in range(len(parts))}
    found = {modules[prefix] for prefix in prefixes if prefix in modules}
    return found.union(*(resources[text] for text in facts.texts if text in resources))


def test_inputs(
    root: Path,
    path: str | list[str],
    modules: dict[str, str],
    records: dict[str, tuple[str, set[str], list[ast.AST]]],
    resources: dict[str, set[str]],
    dynamic_imports: bool | Callable[[], dict[str, str]] = True,
    discovered: dict[str, set[str]] | None = None,
) -> dict[str, str]:
    """Return the sha256 of every file the starts reach. A file that loads a module under a computed name reaches every
    module when dynamic_imports is set; given as a function, it answers the closure of every module, merged once."""
    dynamic_modules = modules.values() if dynamic_imports else ()
    starts = [path] if isinstance(path, str) else path
    known = set(modules.values())
    pending = set(starts) | {
        conftest for start in starts for conftest in conftest_candidates(start) if conftest in known
    }
    inputs: dict[str, str] = {}
    matches: Matches = {}
    while pending:
        current = pending.pop()
        if current not in records:
            content = (root / current).read_bytes()
            dependencies: set[str] = set()
            unresolved: list[ast.AST] = []
            if Path(current).suffix == ".py":
                facts = source_facts(content.decode(), Path(current).parent.parts)
                if discovered is not None:
                    discovered[current] = scanned(facts.scans, facts.names, resources, matches)
                dependencies = named_files(facts, modules, resources)
                if facts.computed:
                    dependencies.update(dynamic_modules)
                    unresolved.append(ast.Pass())
            records[current] = (hashlib.sha256(content).hexdigest(), dependencies, unresolved)
        digest, dependencies, unresolved = records[current]
        inputs[current] = digest
        if unresolved and callable(dynamic_imports):
            inputs.update(dynamic_imports())
            pending -= inputs.keys()
            dynamic_imports = True
        pending.update(dependencies - inputs.keys())
    return inputs


def current_input(root: Path, changes: dict, digests: dict[str, str | None], name: str) -> list:
    if name not in digests:
        file = root / name
        digests[name] = hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else None
    return [digests[name], changes.get(name)]


def runtime_digest(root: Path, name: str = LOCKFILE) -> str | None:
    """Return the sha256 of the named install input of root, by default the dependency lockfile a stats record's
    runtime is keyed on, or None without one."""
    file = root / name
    return hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else None


def loaded_inputs(
    root: Path,
    static: dict[str, str],
    path: str,
    fresh: list[dict],
    graph: tuple[dict, dict, dict, dict[str, set[str]]],
    check: Callable[[str], list],
) -> dict[str, list]:
    modules, records, resources, discovered = graph
    chosen = [result for result in fresh if path in result.get("files", ())] or fresh
    names = set(modules.values())
    if all("modules" in result for result in chosen):
        collected = {test_file(item) for result in chosen for item in result.get("files", ())} - static.keys()
        names &= {name for result in chosen for name in result["modules"]} - collected
    closure = test_inputs(root, sorted(names), modules, records, resources, False, discovered) if names else {}
    return {name: check(name) for name in closure}


@dataclass
class StatsInputs:
    root: Path
    modules: dict[str, str]
    resources: dict[str, set[str]]
    changes: dict
    records: dict[bool, dict[str, tuple[str, set[str], list[ast.AST]]]] = field(
        default_factory=lambda: {True: {}, False: {}}
    )
    traced: dict[tuple[str, bool], dict[str, str]] = field(default_factory=dict)
    discovered: dict[str, set[str]] = field(default_factory=dict)
    closures: dict[frozenset[str], dict[str, str]] = field(default_factory=dict)
    digests: dict[frozenset[str], str] = field(default_factory=dict)
    listed: dict[str, list[str]] = field(default_factory=dict)
    modules_closure: dict[str, str] | None = None

    def every_module(self) -> dict[str, str]:
        """Return the unmeasured closure of every module, walked once."""
        if self.modules_closure is None:
            self.modules_closure = test_inputs(
                self.root,
                list(self.modules.values()),
                self.modules,
                self.records[False],
                self.resources,
                True,
                self.discovered,
            )
        return self.modules_closure

    def for_test(
        self,
        path: str,
        covered: list[str] | None,
        fresh: list[dict[str, Any]] | None = None,
        reads: list[str] | None = None,
    ) -> dict[str, str]:
        measured = covered is not None
        if covered is not None and reads is not None:
            covered = sorted(set(covered) | {source for source in reads if Path(source).suffix == ".py"})
        name = test_file(path)
        group = (name, measured)
        if group not in self.traced:
            self.traced[group] = test_inputs(
                self.root,
                name,
                self.modules,
                self.records[measured],
                self.resources,
                False if measured else self.every_module,
                self.discovered,
            )
        inputs = dict(self.traced[group])
        if covered == [] and fresh is not None and any(self.records[measured][name][2] for name in inputs):
            check = functools.partial(current_input, self.root, self.changes, {})
            loaded = loaded_inputs(
                self.root,
                inputs,
                path,
                fresh,
                (self.modules, self.records[measured], self.resources, self.discovered),
                check,
            )
            inputs.update({name: value[0] for name, value in loaded.items()})
        if covered:
            key = frozenset(covered)
            if key not in self.closures:
                self.closures[key] = test_inputs(
                    self.root, covered, self.modules, self.records[measured], self.resources, False, self.discovered
                )
            inputs.update(self.closures[key])
        if not any(not name.startswith("tests/") for name in inputs) and (
            changed := sorted(self.changes.keys() & self.resources)
        ):
            inputs.update(
                test_inputs(
                    self.root,
                    changed,
                    self.modules,
                    self.records[measured],
                    self.resources,
                    not measured,
                    self.discovered,
                )
            )
        if measured and reads is not None:
            observed = {source for source in reads if source in self.resources.get(source, ())}
            inputs = {
                source: value for source, value in inputs.items() if Path(source).suffix == ".py" or source in observed
            }
            if extra := sorted(observed - inputs.keys()):
                found = test_inputs(self.root, extra, self.modules, self.records[measured], self.resources, False)
                inputs.update({source: value for source, value in found.items() if source in observed})
        return inputs

    def matches(self, path: str, inputs: dict, measured: bool, discovery: str, reads: list[str] | None = None) -> bool:
        return (
            self.for_test(path, list(inputs) if measured else None, reads=reads) == inputs
            and self.discovery(inputs, reads if measured else None) == discovery
        )

    def discovery(self, inputs: dict, reads: list[str] | None = None) -> str:
        """Return the digest of the names inside each folder the reads of a test file hold, or without its reads of
        every file the listing calls in its inputs may find."""
        if reads is not None:
            folders = {folder: self.names(folder) for folder in reads if folder.endswith("/")}
            return hashlib.sha256(encode(folders).encode()).hexdigest()
        key = frozenset(inputs)
        if key in self.digests:
            return self.digests[key]
        paths = set()
        for source in inputs:
            if Path(source).suffix != ".py":
                continue
            if source not in self.discovered:
                text = (self.root / source).read_text()
                nodes, names = parsed_source(text, Path(source).parent.parts)
                names.update(plugin_names(nodes))
                self.discovered[source] = discovery_inputs(nodes, names, self.resources)
            paths.update(self.discovered[source])
        digest = hashlib.sha256(encode(sorted(paths)).encode()).hexdigest()
        self.digests[key] = digest
        return digest

    def names(self, folder: str) -> list[str]:
        """Return the names git tracks directly inside a folder, worked out once."""
        if folder not in self.listed:
            below = (path.removeprefix(folder) for path in self.resources.get(folder, ()))
            self.listed[folder] = sorted({path.partition("/")[0] for path in below})
        return self.listed[folder]


def per_test_stats(
    path: str, fresh: list[dict[str, Any]], count: int, functions: set[str]
) -> tuple[dict[str, Any] | None, list[str] | None]:
    durations = {
        test: seconds for result in fresh for test, seconds in result["durations"].items() if selects(path, test)
    }
    dependencies = {
        test: paths for result in fresh for test, paths in result.get("dependencies", {}).items() if test in durations
    }
    measured = bool(durations) and all(dependencies.get(test) for test in durations)
    if any("dependencies" in result for result in fresh) and not measured:
        return None, None
    tests = {
        function: sorted({test for result in fresh for test in result["tests"].get(function, []) if test in durations})
        for function in functions
    }
    result = {
        "status": 0,
        "tests": tests,
        "durations": durations,
        "cpu": sum(result["cpu"] for result in fresh) / count,
    }
    if measured:
        result["dependencies"] = dependencies
    if any("reads" in item for item in fresh):
        result["reads"] = {
            test: paths for item in fresh for test, paths in item.get("reads", {}).items() if test in durations
        }
    covered = sorted({source for paths in dependencies.values() for source in paths}) if measured else None
    if not measured and any("modules" in result for result in fresh):
        covered = []
    return result, covered


def fresh_by_path(paths: list[str], fresh: list[dict]) -> dict[str, list[dict]]:
    entries = set(paths)
    owners = {test: selecting_entries(entries, test) for result in fresh for test, _ in result["durations"].items()}
    sliced: dict[str, list[dict]] = {path: [] for path in paths}
    for result in fresh:
        for path, part in result_by_path(result, paths, owners).items():
            sliced[path].append(part)
    return sliced


def selecting_entries(entries: set[str], test: str) -> list[str]:
    name = selected_name(test)
    cuts = {name[:index] for index in range(len(name)) if name.startswith(("::", "["), index)} | {name}
    return [entry for entry in cuts if entry in entries and selects(entry, test)]


def result_by_path(result: dict, paths: list[str], owners: dict[str, list[str]]) -> dict[str, dict]:
    kept = {key: result[key] for key in ("cpu", "modules") if key in result}
    names = [name for name in ("durations", "dependencies", "reads") if name in result]
    parts = {path: {**kept, "tests": {}, **{name: {} for name in names}} for path in paths}
    for name in names:
        for test, value in result[name].items():
            for path in owners.get(test, ()):
                parts[path][name][test] = value
    for function, tests in result["tests"].items():
        for test in tests:
            for path in owners.get(test, ()):
                parts[path]["tests"].setdefault(function, []).append(test)
    return parts


def save_stats(
    inputs: StatsInputs, stored: "StoredStats", paths: list[str], fresh: list[dict[str, Any]], limit: float
) -> int:
    """Store the record of each path until limit seconds are over and return how many paths it got to."""
    from scripts.ci_mutation.stats_dependencies import resource_reads

    started = time.monotonic()
    functions = {function for result in fresh for function in result["tests"]}
    sliced = fresh_by_path(paths, fresh)
    for index, path in enumerate(paths):
        if time.monotonic() - started > limit:
            return index
        result, covered = per_test_stats(path, sliced[path], len(paths), functions)
        if result is not None:
            reads = resource_reads(result)
            dependencies = inputs.for_test(path, covered, fresh, reads)
            measured = covered is not None
            discovery = inputs.discovery(dependencies, reads if measured else None)
            stored.save(path, result, dependencies, measured, discovery)
    return len(paths)


def failed(results: list[dict[str, Any]]) -> bool:
    return any(result["status"] != 0 for result in results)


def in_turn(collect: Collect, batches: list[list[str]]) -> Iterator[tuple[int, list[dict[str, Any]]]]:
    """Collect each batch after the one before and give its index and results, up to the first red one."""
    for index, paths in enumerate(batches):
        results = collect(paths)
        yield index, results
        if failed(results):
            return


@dataclass(frozen=True)
class Batches:
    """How missing files are collected: all in one batch without a size, and by run, which gives the index and the
    results of each batch when it ends, in any order, and starts none after a red one. The saves of all batches
    together keep to seconds, or to SAVE_SECONDS without it. graph builds the inputs the records are keyed on."""

    size: int | None = None
    run: Callable[[Collect, list[list[str]]], Iterator[tuple[int, list[dict[str, Any]]]]] = in_turn
    seconds: float | None = None
    graph: Callable[..., StatsInputs] = StatsInputs


def collect_batches(
    inputs: StatsInputs, stored: "StoredStats", missing: list[str], collect: Collect, batches: Batches
) -> list[dict[str, Any]]:
    """Collect the missing files batch by batch, store each batch that ended green, also beside a red one, and return
    the results in file order."""
    from scripts.ci_mutation.stats_dependencies import cap

    limit = SAVE_SECONDS if batches.seconds is None else batches.seconds
    chosen = [list(paths) for paths in itertools.batched(missing, batches.size or max(len(missing), 1))]
    fresh: dict[int, list[dict[str, Any]]] = {}
    saving = 0.0
    saved = 0
    late = red = False
    begun = time.monotonic()
    for index, results in batches.run(collect, chosen):
        fresh[index] = results
        if failed(results):
            red = True
            continue
        started = time.monotonic()
        if not late:
            count = save_stats(inputs, stored, chosen[index], results, limit - saving)
            saved += count
            late = count < len(chosen[index])
        saving += time.monotonic() - started
    phase_took("test run", time.monotonic() - begun - saving)
    if red:
        raise SystemExit(1)
    if saved < len(missing):
        report(f"Mutation stats cache: save stopped at {limit:.0f} s after {saved} of {len(missing)} entries")
    cap(stored.folder)
    phase_took("cache save", saving)
    return [result for index in sorted(fresh) for result in fresh[index]]


def collect_cached_stats(
    root: Path,
    folder: Path,
    changes: dict,
    files: list[str],
    options: list[str],
    collect: Collect,
    batches: Batches = Batches(),
) -> list[dict]:
    from scripts.ci_mutation.stats_dependencies import StoredStats

    started = time.monotonic()
    tracked = subprocess.check_output(TRACKED, cwd=root, text=True).split("\0")
    sources = {
        path: hashlib.sha256((root / path).read_bytes()).hexdigest()
        for path in tracked
        if path and (path in CONFIGURATION or path.startswith("scripts/ci_mutation/")) and (root / path).is_file()
    }
    context = dict(zip(CONTEXT_FIELDS, (SCHEMA, sources, options, runtime_digest(root))))
    context["inventory"] = sorted(filter(None, tracked))
    modules = {module_name(Path(path)): path for path in tracked if Path(path).suffix == ".py"}
    folder.mkdir(parents=True, exist_ok=True)
    resources = {}
    for path in tracked:
        if path and path not in UNKEYED and (root / path).is_file():
            parts = Path(path).parts
            for index in range(len(parts)):
                resources.setdefault("/".join(parts[index:]), set()).add(path)
            for parent in Path(path).parents:
                resources.setdefault(str(parent) + "/", set()).add(path)
    inputs = batches.graph(root, modules, resources, changes)
    stored = StoredStats(root, folder, context, changes)
    stored.prune()
    digests: dict[str, str | None] = {}
    compatible = {
        path: record
        for path in files
        if (record := stored.load(path, functools.partial(inputs.matches, path), digests)) is not None
    }
    reused = list(compatible.values())
    missing = [path for path in files if path not in compatible]
    report(f"Mutation stats cache: reused {len(reused)} test files; collect {len(missing)}")
    if stored.misses:
        report(f"Mutation stats cache: misses {encode(stored.misses)}; changed inputs {stored.changed.most_common(5)}")
    phase("cache graph", started)
    fresh = collect_batches(inputs, stored, missing, collect, batches)
    return reused + [
        {name: value for name, value in result.items() if name not in ("files", "modules")} for result in fresh
    ]

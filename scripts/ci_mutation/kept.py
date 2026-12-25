"""Keeps the raw rows of every completely graded file between release gates, each under a key of all that decides them.

A key covers the file and its changed lines, its selected tests with their helpers and conftests, the modules that
grade it and the tools it runs on. Other product code is outside the key.
"""

import ast
import hashlib
import io
import json
import platform
import subprocess
import zipfile
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast

from scripts.ci_mutation import scope
from scripts.ci_mutation.stats import SharedStats

ARTIFACT = "mutation-kept"
GATE = ".github/workflows/test.yml"
BESIDE = ".github/workflows/proofs.yml"
PLAN = ".mutation-kept.json"
RECORD = "kept.json"
LEFT = "left for the next gate"
RECORDS_READ = 5
CANDIDATES = 20
SETTLED = frozenset({"killed", "survived", "no tests"})
GRADERS = tuple(f"scripts/ci_mutation/{name}.py" for name in ("runner", "selection", "report", "identity"))
INPUTS = (
    "pyproject.toml",
    "uv.lock",
    ".github/test-requirements.lock",
    ".github/test-excludes.txt",
    ".github/test-constraints.txt",
)
UNREADABLE = (
    subprocess.SubprocessError,
    OSError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    zipfile.BadZipFile,
)

Row = dict[str, Any]
Report = dict[str, Any]


@dataclass(frozen=True)
class Share:
    """What one shard or statistics part does with the changed files: report, grade, or repeat a kept result."""

    changes: dict[str, set[int]]
    todo: dict[str, set[int]]
    rows: dict[str, list[Row]]
    reasons: dict[str, str]
    record: Report


class Tree:
    """The files of one checkout, each read and parsed once."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.digests: dict[str, str] = {}
        self.links: dict[str, set[str]] = {}

    def digest(self, name: str) -> str:
        if name not in self.digests:
            path = self.root / name
            self.digests[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "absent"
        return self.digests[name]

    def held(self, module: str) -> Iterator[str]:
        """Name the files an import of a dotted module loads, its packages included."""
        parts = module.split(".")
        for end in range(1, len(parts) + 1):
            base = "/".join(parts[:end])
            yield from (name for name in (f"{base}.py", f"{base}/__init__.py") if (self.root / name).is_file())

    def imports(self, name: str) -> set[str]:
        """Name the files a test module can import anywhere in its text, or a grading module while it loads."""
        if name not in self.links:
            text = (self.root / name).read_text()
            loading = text if name.startswith("tests/") else at_load(text)
            modules = scope.imported_names(loading, Path(name).parent.parts)
            self.links[name] = {found for module in modules if module for found in self.held(module)}
        return self.links[name]

    def conftests(self, name: str) -> set[str]:
        folders = (folder.as_posix() for folder in Path(name).parents)
        found = ("conftest.py" if folder == "." else f"{folder}/conftest.py" for folder in folders)
        return {path for path in found if (self.root / path).is_file()}

    def reached(self, names: Iterable[str], folders: tuple[str, ...]) -> list[str]:
        """Name the given files with every file below the folders they reach by import, and their conftests."""
        seen = {name for name in names if (self.root / name).is_file()}
        pending = list(seen)
        while pending:
            name = pending.pop()
            linked = self.imports(name) | self.conftests(name)
            found = {path for path in linked - seen if path.startswith(folders)}
            seen |= found
            pending.extend(found)
        return sorted(seen)


def at_load(text: str) -> str:
    """Keep only the statements that import while a module loads, conditional ones included."""
    pending: list[ast.AST] = [*ast.parse(text).body]
    found: list[ast.stmt] = []
    while pending:
        statement = pending.pop()
        if isinstance(statement, ast.Import | ast.ImportFrom):
            found.append(statement)
        elif isinstance(statement, ast.If | ast.Try | ast.ExceptHandler):
            pending.extend(ast.iter_child_nodes(statement))
    return ast.unparse(ast.Module(found, []))


def holds_functions(text: str) -> bool:
    return any(isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) for node in ast.walk(ast.parse(text)))


def digest(parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def keys(root: Path, changes: Mapping[str, set[int]], selection: Mapping[str, list[str]]) -> dict[str, str]:
    """Return the key of each changed file; any difference in what a key covers grades the file again."""
    tree = Tree(root)
    graders = tree.reached(GRADERS, ("scripts/", "hooks/"))
    tools = [platform.python_version(), version("mutmut"), {name: tree.digest(name) for name in (*INPUTS, *graders)}]
    shared = digest(tools)

    def key(path: str, lines: set[int]) -> str:
        entries = sorted(selection[path])
        reached = tree.reached({scope.test_file(entry) for entry in entries}, ("tests/", "conftest.py"))
        sources = {name: tree.digest(name) for name in (path, *reached)}
        return digest([shared, path, sorted(lines), entries, sources])

    return {path: key(path, lines) for path, lines in changes.items()}


def valid(entry: Any) -> bool:
    """Tell whether a stored entry holds nothing but settled rows in the form the grader reads."""
    return all(
        isinstance(row["name"], str)
        and isinstance(row["fingerprint"], str)
        and row["status"] in SETTLED
        and all(type(line) is int for line in row["lines"])
        for row in entry["rows"]
    )


def handed_on(run: dict[str, Any], repository: str) -> bool:
    """Whether a run may hand its rows on: a finished gate on dev, or the mutation run a gate started beside it."""
    from scripts.ci_test_plan import _recorded  # pyright: ignore[reportPrivateUsage]

    beside = run["event"] == "workflow_dispatch" and run["path"] == BESIDE
    return _recorded({**run, "path": GATE} if beside else run, repository)


def records(repository: str) -> Iterator[bytes]:
    """Yield the newest kept records of finished gates on dev, never one of a pull request or a fork."""
    from scripts.ci_test_plan import _api  # pyright: ignore[reportPrivateUsage]

    actions = f"repos/{repository}/actions"
    listed = json.loads(_api(f"{actions}/artifacts?name={ARTIFACT}&per_page=100"))["artifacts"]
    live = sorted((item for item in listed if not item["expired"]), key=lambda item: item["created_at"], reverse=True)
    read = 0
    for item in live[:CANDIDATES]:
        if read < RECORDS_READ and handed_on(
            json.loads(_api(f"{actions}/runs/{item['workflow_run']['id']}")), repository
        ):
            read += 1
            yield _api(f"{actions}/artifacts/{item['id']}/zip")


def load(repository: str, wanted: Mapping[str, str]) -> dict[str, list[Row]]:
    """Return the kept rows of each file whose key a record of an earlier gate holds. A record that cannot be read
    keeps nothing, and neither does a store that cannot be reached."""
    store: dict[str, list[Row]] = {}
    try:
        for data in records(repository):
            merge_record(store, data)
    except UNREADABLE as error:
        print(f"::warning title=Kept mutation results::The store cannot be read: {type(error).__name__}: {error}")
        return {}
    return {path: store[key] for path, key in wanted.items() if key in store}


def merge_record(store: dict[str, list[Row]], data: bytes) -> None:
    """Add the entries of one record under keys the store does not hold yet, or none of them when one is malformed."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            found = cast("dict[str, Any]", json.loads(archive.read(RECORD)))
        if not all(valid(entry) for entry in found.values()):
            raise ValueError("a kept row is not settled")
    except UNREADABLE as error:
        print(f"::warning title=Kept mutation results::One record cannot be read: {type(error).__name__}: {error}")
        return
    for key, entry in found.items():
        store.setdefault(key, entry["rows"])


class Prices(Mapping[str, float]):
    """The price of each named file, worked out when it is first read."""

    def __init__(self, paths: Iterable[str], price: Callable[[str], float]) -> None:
        self.paths = tuple(paths)
        self.price = price
        self.known: dict[str, float] = {}

    def __getitem__(self, path: str) -> float:
        if path not in self.known:
            self.known[path] = self.price(path)
        return self.known[path]

    def __iter__(self) -> Iterator[str]:
        return iter(self.paths)

    def __len__(self) -> int:
        return len(self.paths)


def fill(
    costs: Mapping[str, float],
    selection: Mapping[str, list[str]],
    seconds: Mapping[str, float],
    shard_room: float,
    stats_room: float,
) -> list[str]:
    """Choose files, those with the fewest selected tests first, and stop at the first the shards or the statistics
    parts have no room for. A file no gate has room for goes last and alone, so it holds up no other. No file after
    the first with no room is priced."""
    chosen: list[str] = []
    oversized: list[str] = []
    tests: set[str] = set()
    cost = spent = 0.0
    for path in sorted(costs, key=lambda path: (len(selection[path]), path)):
        if sum(seconds[test] for test in selection[path]) > stats_room or costs[path] > shard_room:
            oversized.append(path)
            continue
        added = sum(seconds[test] for test in set(selection[path]) - tests)
        if chosen and (cost + costs[path] > shard_room or spent + added > stats_room):
            break
        chosen.append(path)
        tests.update(selection[path])
        cost += costs[path]
        spent += added
    return chosen or oversized[:1]


def write_plan(root: Path, wanted: Mapping[str, str], rows: Mapping[str, list[Row]], batch: list[str]) -> list[str]:
    """Write the plan each shard reads and return the files left for the next gate."""
    left = sorted(wanted.keys() - rows.keys() - set(batch))
    held = {path: key for path, key in wanted.items() if path not in left}
    (root / PLAN).write_text(json.dumps({"keys": held, "rows": rows, "left": left}) + "\n")
    print(summary(len(rows), len(batch), len(left)))
    return left


def summary(kept: int, graded: int, left: int) -> str:
    return f"Mutation files kept from earlier gates: {kept}; graded by this gate: {graded}; {LEFT}: {left}"


def take(root: Path, changes: dict[str, set[int]], shard: int, stats: SharedStats | None) -> Share:
    """Divide the changed files by the kept plan: shard 0 repeats the kept rows, every shard names the files left, and
    a statistics part sees neither."""
    path = root / PLAN
    if not path.is_file():
        return Share(changes, changes, {}, {}, {})
    plan = json.loads(path.read_text())
    rows: dict[str, list[Row]] = {path: found for path, found in plan["rows"].items() if path in changes}
    reasons = {path: LEFT for path in plan["left"] if path in changes}
    todo = {path: lines for path, lines in changes.items() if path not in rows and path not in reasons}
    if stats is not None and stats.part is not None:
        return Share(todo, todo, {}, {}, {})
    record = {
        "keys": plan["keys"],
        "kept": sorted(rows),
        "planned": {path: len(found) for path, found in rows.items()},
    }
    return Share(changes, todo, {path: [] if shard else found for path, found in rows.items()}, reasons, record)


def note(report: Report, path: str) -> str:
    return "kept from an earlier gate" if path in report.get("kept", ()) else "no mutable functions"


def module(path: str) -> str:
    return path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")


def planned(report: Report, plan: Mapping[str, Any] | None) -> Report:
    """Count the rows all shards together owe for each file, so a merge can tell a file a lost shard left short."""
    if plan is None or "keys" not in report:
        return {}
    owed = Counter[str]()
    for name, shards in plan["assignments"].items():
        owed[name.rpartition(".")[0]] += len(cast("list[int]", shards)) if isinstance(shards, list) else 1
    return {"planned": {**{path: owed[module(path)] for path in report["keys"]}, **report["planned"]}}


def settled(rows: Collection[Row]) -> bool:
    return all(row["status"] in SETTLED for row in rows)


def save(target: Path, reports: list[Report], whole: Mapping[str, list[Row]]) -> None:
    """Write the rows of every completely graded file for the next gate, when the gate planned with kept results."""
    wanted = {path: key for report in reports for path, key in report.get("keys", {}).items()}
    if not any("keys" in report for report in reports):
        return
    done = {path: rows for path, rows in whole.items() if path in wanted and settled(rows)}
    held = {path for report in reports for path in report.get("kept", ())} & done.keys()
    left = {entry["path"] for report in reports for entry in report["not_mutated"] if entry["reason"] == LEFT}
    target.write_text(json.dumps({wanted[path]: {"path": path, "rows": rows} for path, rows in done.items()}) + "\n")
    print(summary(len(held), len(done) - len(held), len(left)))
    print(f"Mutation files planned but not completely graded: {len(wanted) - len(done)}")

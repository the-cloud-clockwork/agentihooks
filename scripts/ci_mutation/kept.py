"""Keeps the raw rows of every completely graded file between release gates, each under a key of all that decides them.

A key covers the file and its changed lines, its selected tests with their helpers and conftests, the modules that
grade it and the tools it runs on. Other product code is outside the key, and so are blank lines, comments and the
order of imports.
"""

import ast
import hashlib
import io
import json
import math
import platform
import subprocess
import tokenize
import zipfile
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from importlib.metadata import version
from itertools import accumulate, groupby
from pathlib import Path
from typing import Any, NamedTuple

from scripts.ci_mutation import scope
from scripts.ci_mutation.stats import SharedStats

ARTIFACT = "mutation-kept"
GATE = ".github/workflows/test.yml"
BESIDE = ".github/workflows/proofs.yml"
PLAN = ".mutation-kept.json"
RECORD = "kept.json"
LEFT = "left for the next gate"
EXACT = "exact-"
RECORDS_READ = 5
CANDIDATES = 20
SETTLED = frozenset({"killed", "survived", "no tests"})
TIMES = ("seconds", "planned")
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
        """Return the digest of a file, for a Python one that of its code without layout."""
        if name not in self.digests:
            path = self.root / name
            if not path.is_file():
                self.digests[name] = "absent"
            elif path.suffix == ".py":
                self.digests[name] = digest(code_of(path.read_text()).parts)
            else:
                self.digests[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        return self.digests[name]

    def held(self, module: str) -> Iterator[str]:
        """Name the files an import of a dotted module loads, its packages included."""
        for base in accumulate(module.split("."), "{}/{}".format):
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
        seen = [name for name in names if (self.root / name).is_file()]
        for name in seen:
            linked = self.imports(name) | self.conftests(name)
            seen.extend(path for path in linked - set(seen) if path.startswith(folders))
        return sorted(seen)


class Code(NamedTuple):
    """A Python text without blank lines, comments and import order, and the numbers of its lines outside imports."""

    parts: list[Any]
    lines: list[int]


def stripped(text: str) -> dict[int, str]:
    """Return the numbered lines of a text that hold code or a pragma, or belong to a string, without comments."""
    lines = dict(enumerate(text.split("\n"), 1))
    quoted: set[int] = set()
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        row, column = token.start
        if token.type == tokenize.COMMENT and "pragma" not in token.string:
            lines[row] = lines[row][:column].rstrip()
        elif token.type in (tokenize.STRING, tokenize.FSTRING_MIDDLE):
            quoted.update(range(row, token.end[0]))
    return {number: line for number, line in lines.items() if number in quoted or line.strip()}


def bound(statement: ast.Import | ast.ImportFrom) -> Iterator[tuple[str, str, str]]:
    """Yield each name an import binds, what the name points to and the import of that name alone."""
    for alias in statement.names:
        if isinstance(statement, ast.ImportFrom):
            origin = f"{'.' * statement.level}{statement.module or ''}:{alias.name}"
            alone = ast.ImportFrom(statement.module, [alias], statement.level)
            yield alias.asname or alias.name, origin, ast.unparse(alone)
        else:
            package = alias.name.partition(".")[0]
            origin = alias.name if alias.asname else package
            yield alias.asname or package, origin, ast.unparse(ast.Import([alias]))


def import_runs(text: str, lines: Mapping[int, str]) -> Iterator[list[ast.Import | ast.ImportFrom]]:
    """Yield the consecutive imports whose order binds the same names, none of them beside another statement."""

    def alone(statement: ast.stmt) -> bool:
        before = lines[statement.lineno].encode()[: statement.col_offset]
        after = lines[statement.end_lineno or statement.lineno].encode()[statement.end_col_offset :]
        return isinstance(statement, ast.Import | ast.ImportFrom) and not before.strip() and not after.strip()

    for node in ast.walk(ast.parse(text)):
        for field in ("body", "orelse", "finalbody"):
            block: list[ast.stmt] | ast.expr | None = getattr(node, field, None)
            for imports, group in groupby(block if isinstance(block, list) else [], alone):
                run = [statement for statement in group if isinstance(statement, ast.Import | ast.ImportFrom)]
                if imports:
                    points = {(name, origin) for statement in run for name, origin, _ in bound(statement)}
                    names = {name for name, _ in points}
                    if "*" not in names and len(names) == len(points):
                        yield run


@cache
def code_of(text: str) -> Code:
    lines = stripped(text)
    parts: dict[int, Any] = dict(lines)
    code = set(lines)
    for run in import_runs(text, lines):
        for statement in run:
            for number in range(statement.lineno, (statement.end_lineno or statement.lineno) + 1):
                parts.pop(number, None)
                code.discard(number)
        parts[run[0].lineno] = [run[0].col_offset, sorted(alone for item in run for _, _, alone in bound(item))]
    return Code([parts[number] for number in sorted(parts)], sorted(code))


def replaceable(text: str) -> set[int]:
    """Name the lines of every expression, simple statement and match, which a mutant can replace as one."""
    found: set[int] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import | ast.ImportFrom) or hasattr(node, "body") and isinstance(node, ast.stmt):
            continue
        if isinstance(node, ast.stmt | ast.expr):
            found.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return found


def at_load(text: str) -> str:
    """Keep only the statements that import while a module loads, conditional ones included."""
    nodes: list[ast.AST] = [*ast.parse(text).body]
    found: list[ast.stmt] = []
    for statement in nodes:
        if isinstance(statement, ast.Import | ast.ImportFrom):
            found.append(statement)
        elif isinstance(statement, ast.If | ast.Try | ast.ExceptHandler):
            nodes.extend(ast.iter_child_nodes(statement))
    return ast.unparse(ast.Module(found, []))


def holds_functions(text: str) -> bool:
    return any(isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) for node in ast.walk(ast.parse(text)))


def digest(parts: object) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def keys(root: Path, changes: Mapping[str, set[int]], selection: Mapping[str, list[str]]) -> dict[str, str]:
    """Return the key of each changed file; any difference in what a key covers grades the file again.

    The changed lines count by their place among the lines of code. A changed line without code that a mutant can
    replace with its statement makes the key exact: it then covers the text and the changed lines as they are."""
    tree = Tree(root)
    graders = tree.reached(GRADERS, ("scripts/", "hooks/"))
    tools = [platform.python_version(), version("mutmut"), {name: tree.digest(name) for name in (*INPUTS, *graders)}]
    shared = digest(tools)

    def key(path: str, lines: set[int]) -> str:
        entries = sorted(selection[path])
        reached = tree.reached({scope.test_file(entry) for entry in entries}, ("tests/", "conftest.py"))
        sources = {name: tree.digest(name) for name in (path, *reached)}
        text = (root / path).read_text()
        code = code_of(text).lines
        if (lines - set(code)) & replaceable(text):
            return EXACT + digest([shared, path, sorted(lines), entries, sources, text])
        changed = [bisect_left(code, number) for number in sorted(lines & set(code))]
        return digest([shared, path, changed, entries, sources])

    return {path: key(path, lines) for path, lines in changes.items()}


def placed(root: Path, path: str, key: str, rows: list[Row]) -> list[Row]:
    """Return the rows of a graded file with each line number as its place among the lines of code, a line without
    code as that of the next one."""
    if key.startswith(EXACT):
        return rows
    code = code_of((root / path).read_text()).lines
    return [{**row, "lines": sorted({bisect_left(code, line) for line in row["lines"]})} for row in rows]


def numbered(root: Path, wanted: Mapping[str, str], rows: Mapping[str, list[Row]]) -> dict[str, list[Row]]:
    """Return the kept rows with each place among the lines of code as its line number in the current file."""
    found: dict[str, list[Row]] = {}
    for path, kept in rows.items():
        if wanted[path].startswith(EXACT):
            found[path] = kept
        else:
            code = code_of((root / path).read_text()).lines
            found[path] = [{**row, "lines": [code[place] for place in row["lines"]]} for row in kept]
    return found


def valid(entry: Any) -> bool:
    """Tell whether a stored entry holds nothing but settled rows in the form the grader reads."""
    return isinstance(entry["path"], str) and all(
        isinstance(row["name"], str)
        and isinstance(row["fingerprint"], str)
        and (
            row["status"] in SETTLED
            or entry.get("partial") is True
            and row.get("pending") is True
            and row["status"] == "not checked"
        )
        and all(type(line) is int for line in row["lines"])
        and all(type(row[name]) in (int, float) and 0 <= row[name] < math.inf for name in TIMES if name in row)
        for row in entry["rows"]
    )


def handed_on(run: dict[str, Any], repository: str) -> bool:
    """Whether a run may hand its rows on: a finished gate on dev, or the mutation run a gate started beside it."""
    from scripts.ci_test_plan import _recorded  # pyright: ignore[reportPrivateUsage]

    beside = run["event"] == "workflow_dispatch" and run["path"] == BESIDE
    return _recorded({**run, "path": GATE} if beside else run, repository)


def records(repository: str) -> Iterator[bytes]:
    """Yield the newest kept records of finished gates on dev, never one of a pull request or a fork. A record whose
    run or download cannot be read is named, passed over and counted as one of those read."""
    from scripts.ci_test_plan import _api  # pyright: ignore[reportPrivateUsage]

    actions = f"repos/{repository}/actions"
    listed = json.loads(_api(f"{actions}/artifacts?name={ARTIFACT}&per_page=100"))["artifacts"]
    live = sorted((item for item in listed if not item["expired"]), key=lambda item: item["created_at"], reverse=True)
    read = 0
    for item in live[:CANDIDATES]:
        if read >= RECORDS_READ:
            return
        record, origin = item["id"], item["workflow_run"]["id"]
        try:
            if not handed_on(json.loads(_api(f"{actions}/runs/{origin}")), repository):
                continue
            data = _api(f"{actions}/artifacts/{record}/zip")
        except UNREADABLE as error:
            said = f"Record {record} of run {origin} is lost, the others still count: {type(error).__name__}: {error}"
            print(f"::warning title=Kept mutation results::{said}")
            data = None
        read += 1
        if data is not None:
            yield data


def load(
    repository: str, wanted: Mapping[str, str], earlier: dict[str, list[Row]] | None = None
) -> dict[str, list[Row]]:
    """Return the kept rows of each file whose key a record of an earlier gate holds, and add to earlier the newest
    rows of every path under any key. A record that cannot be read keeps nothing, and neither does a store that cannot
    be reached."""
    store: dict[str, list[Row]] = {}
    found: dict[str, list[Row]] = {}
    try:
        for data in records(repository):
            merge_record(store, data, found)
    except UNREADABLE as error:
        print(f"::warning title=Kept mutation results::The store cannot be read: {type(error).__name__}: {error}")
        return {}
    if earlier is not None:
        earlier.update(found)
    return {path: store[key] for path, key in wanted.items() if key in store}


def merge_record(store: dict[str, list[Row]], data: bytes, earlier: dict[str, list[Row]] | None = None) -> None:
    """Add the entries of one record under keys the store does not hold yet, and under paths earlier does not, or none
    of them when one is malformed."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            found: dict[str, Any] = json.loads(archive.read(RECORD))
        if not all(valid(entry) for entry in found.values()):
            raise ValueError("a kept row is not settled")
    except UNREADABLE as error:
        print(f"::warning title=Kept mutation results::One record cannot be read: {type(error).__name__}: {error}")
        return
    from scripts.ci_mutation.continuation import joined

    for key, entry in found.items():
        if entry.get("partial") or any(row.get("pending") for row in store.get(key, [])):
            store[key] = joined(store.get(key, []), entry["rows"])
        else:
            store.setdefault(key, entry["rows"])
        if earlier is not None:
            earlier.setdefault(entry["path"], entry["rows"])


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
    complete = {path for path, found in rows.items() if settled(found)}
    left = sorted(wanted.keys() - complete - set(batch))
    held = {path: key for path, key in wanted.items() if path not in left or path in rows}
    (root / PLAN).write_text(json.dumps({"keys": held, "rows": rows, "left": left}) + "\n")
    print(summary(len(complete), len(batch), len(left)))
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
    complete = {path for path, found in rows.items() if settled(found)}
    reasons = {path: LEFT for path in plan["left"] if path in changes}
    todo = {path: lines for path, lines in changes.items() if path not in complete and path not in reasons}
    if stats is not None and stats.part is not None:
        return Share(todo, todo, {}, {}, {})
    record = {
        "keys": plan["keys"],
        "kept": sorted(complete),
        "planned": {path: len(found) for path, found in rows.items()},
        "expected": {row["name"]: {"path": path, "units": 1} for path, found in rows.items() for row in found},
    }
    return Share(
        changes,
        todo,
        {path: [] if shard else [row for row in found if row["status"] in SETTLED] for path, found in rows.items()},
        reasons,
        record,
    )


def note(report: Report, path: str) -> str:
    return "kept from an earlier gate" if path in report.get("kept", ()) else "no mutable functions"


def module(path: str) -> str:
    return path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")


def planned(report: Report, plan: Mapping[str, Any] | None) -> Report:
    from typing import cast

    if plan is None or "keys" not in report:
        return {}
    if "expected" not in report:
        owed = Counter[str]()
        for name, owner in plan["assignments"].items():
            owed[name.rpartition(".")[0]] += len(cast("list[int]", owner)) if isinstance(owner, list) else 1
        return {"planned": {**{path: owed[module(path)] for path in report["keys"]}, **report["planned"]}}
    paths = {module(path): path for path in report["keys"]}
    expected = dict(report.get("expected", {}))
    for name, owner in plan["assignments"].items():
        if (path := paths.get(name.rpartition(".")[0])) is not None:
            expected[name] = {"path": path, "units": len(cast("list[int]", owner)) if isinstance(owner, list) else 1}
    owed = Counter[str]()
    for entry in expected.values():
        owed[entry["path"]] += entry["units"]
    return {"planned": {path: owed[path] for path in report["keys"]}, "expected": expected}


def settled(rows: Collection[Row]) -> bool:
    return all(row["status"] in SETTLED for row in rows)


def save(root: Path, target: Path, reports: list[Report], whole: Mapping[str, list[Row]]) -> None:
    """Write the rows of every completely graded file for the next gate, when the gate planned with kept results."""
    wanted = {path: key for report in reports for path, key in report.get("keys", {}).items()}
    if not any("keys" in report for report in reports):
        return
    from scripts.ci_mutation.continuation import retained

    available = retained(reports, whole)
    done = {path: rows for path, rows in available.items() if path in wanted and settled(rows)}
    held = {path for report in reports for path in report.get("kept", ())} & done.keys()
    left = {entry["path"] for report in reports for entry in report["not_mutated"] if entry["reason"] == LEFT}
    entries = {
        wanted[path]: {
            "path": path,
            "rows": placed(root, path, wanted[path], rows),
            **({"partial": True} if not settled(rows) else {}),
        }
        for path, rows in available.items()
        if path in wanted
    }
    target.write_text(json.dumps(entries) + "\n")
    print(summary(len(held), len(done) - len(held), len(left)))
    print(f"Mutation files planned but not completely graded: {len(wanted) - len(done)}")

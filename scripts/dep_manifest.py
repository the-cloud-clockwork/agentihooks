"""Per test dependency manifests from coverage contexts, and the tests a change invalidates.

A test depends on every function whose body it executed, on the module level code of every measured file it
touched, on its own test module and conftest chain, and on every repository file it opened. A test that started
a process the tracer cannot follow also depends on every file under the measured source trees.
"""

import argparse
import ast
import builtins
import contextlib
import hashlib
import importlib
import io
import json
import posixpath
import re
import statistics
import subprocess
import sys
import tokenize
from collections.abc import Callable, Iterable, Iterator
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any, cast

import yaml

MODULE = "<module>"
SPECIAL = {"__future__", "__hello__", "__phello__", "antigravity", "this"}
ANY_READ = {"globals", "locals", "vars", "dir", "eval", "exec"}
MEASURED = ("hooks/", "scripts/")
RECORDERS = {"tests/dep_inputs.py", "tests/dep_child.py"}
GLOBAL_FILES = {
    "pyproject.toml",
    ".github/test-requirements.lock",
    ".github/test-excludes.txt",
    ".github/test-constraints.txt",
}
GLOBAL_PREFIXES = (".github/", ".test_durations")
WORKFLOWS = ".github/workflows/"
TESTS = f"{WORKFLOWS}test.yml"
SESSION = ".github/coverage/coverage.ini"
EXAMPLES = (".semgrep/", ".semgrep-guards/", ".semgrep-incidents/")
UNIT_JOBS = ("unit", "unit-rerun", "unit-selected", "split", "collect")
NAMED = re.compile(r"\.github/[\w.-][\w./-]*")
WHOLE = re.compile(r'(?<!== ")\.github/?(?![\w./-])')
SHELL = re.compile(r"(?<![\w./-])(?:\./)?(\w[\w./-]*\.sh)\b")
SELF = r"(?:GITHUB_ACTION_PATH|action_path|dirname|BASH_SOURCE|__file__|\$0)"
BESIDE = re.compile(SELF)
COMPUTED = re.compile(rf"{SELF}[^\n]*/[\"']?[$*?{{\[]")
CLIMBS = re.compile(rf"{SELF}[^\n]*(?:\.\.|parent)")

Change = tuple[str, str | None, str | None]


class Changes(list[Change]):
    """The changed files of a diff, with the files under .github the unit test jobs use, None when unread."""

    def __init__(self, items: Iterable[Change] = (), executed: frozenset[str] | None = None) -> None:
        super().__init__(items)
        self.executed = executed


def _spans(tree: ast.AST) -> list[tuple[int, int, int, str]]:
    spans: list[tuple[int, int, int, str]] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + child.name
                spans.append((child.lineno, child.body[0].lineno, cast(int, child.end_lineno), name))
                visit(child, name + ".")
            else:
                visit(child, prefix)

    visit(tree, "")
    return spans


def line_units(source: str) -> dict[int, str]:
    units: dict[int, str] = {}
    for _, body, end, name in sorted(_spans(ast.parse(source)), key=lambda span: span[0]):
        for line in range(body, end + 1):
            units[line] = name
    return units


def _code_lines(source: str) -> set[int]:
    lines: set[int] = set()
    skipped = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type not in skipped:
            lines.update(range(token.start[0], token.end[0] + 1))
    return lines


def unit_hashes(source: str) -> dict[str, str]:
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = source.split("\n")
    try:
        tree = ast.parse(source)
        spans = _spans(tree)
    except SyntaxError:
        return {MODULE: hashlib.sha256(source.encode()).hexdigest()}
    classes = {node.lineno for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}
    scopes = line_units(source)
    parts: dict[str, list[str]] = {}
    inside: set[int] = set()
    for start, body, end, name in spans:
        text = "\n".join(
            lines[number - 1]
            for number in range(start, end + 1)
            if start not in classes or number < body or scopes.get(number) == name
        )
        parts.setdefault(name, []).append(text)
        inside.update(range(body, end + 1))
    code = _code_lines(source)
    parts[MODULE] = ["\n".join(line for number, line in enumerate(lines, 1) if number in code - inside)]
    return {name: hashlib.sha256("\0".join(texts).encode()).hexdigest() for name, texts in parts.items()}


def changed_units(old: str | None, new: str | None) -> set[str]:
    before = unit_hashes(old) if old is not None else {}
    after = unit_hashes(new) if new is not None else {}
    return {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}


def unit_dependencies(unit: str) -> set[str]:
    parts = unit.split(".")
    return {".".join(parts[:end]) for end in range(1, len(parts) + 1)}


def ambient_units(source: str | None) -> set[str]:
    try:
        tree = ast.parse(source or "")
    except SyntaxError:
        return {MODULE}
    starts = {node.lineno for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}
    return {MODULE} | {name for start, _, _, name in _spans(tree) if start in starts}


def _spoken(nodes: Iterable[ast.AST]) -> set[str]:
    """Return the names the nodes read or bind, those of a text that is an expression included, docstrings left out."""
    found: set[str] = set()
    for part in (part for node in nodes for part in _walk(node)):
        if isinstance(part, ast.Name):
            found.add(part.id)
        elif isinstance(part, ast.Constant) and isinstance(part.value, str):
            with contextlib.suppress(SyntaxError, ValueError):
                found.update(
                    name.id for name in ast.walk(ast.parse(part.value, mode="eval")) if isinstance(name, ast.Name)
                )
        elif isinstance(part, ast.alias):
            found.add((part.asname or part.name).split(".")[0])
        elif isinstance(name := getattr(part, "name", None), str):
            found.add(name)
    return found


def _walk(node: ast.AST) -> Iterator[ast.AST]:
    pending = [node]
    while pending:
        part = pending.pop()
        if not (isinstance(part, ast.Expr) and isinstance(part.value, ast.Constant)):
            yield part
            pending.extend(ast.iter_child_nodes(part))


def _loaded_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """Yield the parts of a statement that run while its module loads, so no function body."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        yield ast.Name(node.name)
        yield from (*node.decorator_list, node.args, *([node.returns] if node.returns else []))
    elif isinstance(node, (ast.stmt, ast.ExceptHandler, ast.match_case)) and hasattr(node, "body"):
        if name := getattr(node, "name", None):
            yield ast.Name(name)
        for child in ast.iter_child_nodes(node):
            yield from _loaded_nodes(child)
    else:
        yield node


@cache
def _resolves(module: str, name: str) -> bool:
    try:
        if hasattr(importlib.import_module(module), name or "__name__"):
            return True
        importlib.import_module(f"{module}.{name}")
    except Exception:
        return False
    return True


def _standard(node: ast.stmt, own: frozenset[str]) -> set[tuple[str, str, str]]:
    """Return the names an import statement binds with their origin, none unless all come from the standard library."""
    if isinstance(node, ast.Import):
        found = {((part.asname or part.name).split(".")[0], part.name, part.asname or "") for part in node.names}
        asked = {(part.name, "") for part in node.names}
    elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
        found = {(part.asname or part.name, node.module, part.name) for part in node.names}
        asked = {(node.module, part.name) for part in node.names}
    else:
        return set()
    roots = {module.split(".")[0] for module, _ in asked}
    if not roots <= sys.stdlib_module_names - SPECIAL - own or any(part.name == "*" for part in node.names):
        return set()
    return found if all(_resolves(module, name) for module, name in asked) else set()


def _split_imports(source: str, own: frozenset[str]) -> tuple[list[tuple[str, str, str]], str, set[str]]:
    """Return the names the plain standard library imports of a source bind, the hash of its other module level code
    and the names that code uses."""
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    bound: list[tuple[str, str, str]] = []
    others: list[ast.AST] = []
    for node in ast.parse(source).body:
        first, last = node.lineno - 1, node.end_lineno or node.lineno
        after = lines[last - 1].encode()[node.end_col_offset or 0 :].decode().split("#")[0].strip()
        found = set[tuple[str, str, str]]() if node.col_offset or after else _standard(node, own)
        if found:
            bound.extend(found)
            lines[first:last] = [""] * (last - first)
        else:
            others.extend(_loaded_nodes(node))
    return bound, unit_hashes("\n".join(lines))[MODULE], _spoken(others)


def moved_imports(old: str | None, new: str | None, paths: Iterable[str]) -> frozenset[str] | None:
    """Return the names whose standard library import is all that differs in the module level code of two sources, or
    None when more differs, one of the paths can answer the import, or load time code can see the change."""
    if old is None or new is None:
        return None
    own = frozenset(part.removesuffix(".py") for path in paths for part in path.split("/"))
    try:
        (one, rest, used), (other, after, reads) = _split_imports(old, own), _split_imports(new, own)
    except SyntaxError:
        return None
    if rest != after or any(len({name for name, *_ in bound}) < len(bound) for bound in (one, other)):
        return None
    names = frozenset(name for name, *_ in set(one) ^ set(other))
    seen = used | reads
    return None if names & (seen | set(dir(builtins))) or seen & (ANY_READ | {"*"}) else names


def functions_using(source: str, names: frozenset[str]) -> set[str]:
    """Return the functions of a source that use one of the names."""
    tree = ast.parse(source)
    called = {start: name for start, _, _, name in _spans(tree)}
    return {
        called[node.lineno]
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _spoken([node]) & (names | ANY_READ)
    }


def affected_units(
    units: list[str], changed: list[tuple[str, str | None, str | None]], followed: bool = False
) -> set[int]:
    """Return the recorded units a change reaches. A module level change reaches every unit of its file, but for a moved
    standard library import when the caller also follows the changed names to their readers."""
    recorded: dict[str, list[tuple[int, str]]] = {}
    for index, unit in enumerate(units):
        path, _, name = unit.partition("::")
        recorded.setdefault(path, []).append((index, name))
    paths = {*recorded, *(path for path, _, _ in changed)}
    affected: set[int] = set()
    for path, old, new in changed:
        if path not in recorded or not path.endswith(".py"):
            continue
        names = changed_units(old, new)
        levels = ambient_units(old) | ambient_units(new)
        if followed and MODULE in names and (moved := moved_imports(old, new, paths)) is not None:
            levels.discard(MODULE)
            if moved:
                names |= functions_using(old or "", moved) | functions_using(new or "", moved)
        ambient = bool(names & levels)
        affected.update(index for index, name in recorded[path] if ambient or unit_dependencies(name) & names)
    return affected


def _test_id(context: str) -> str:
    return context.rsplit("|", 1)[0]


def _executed(coverage_file: Path, root: Path) -> tuple[dict[str, set[str]], dict[str, dict[str, list[int]]], set[str]]:
    """Return the units and the lines each test ran, and the functions that ran outside any test, while modules loaded."""
    from coverage import CoverageData

    data = CoverageData(basename=str(coverage_file))
    data.read()
    executed: dict[str, set[str]] = {}
    lines: dict[str, dict[str, list[int]]] = {}
    loading: set[str] = set()
    for measured in sorted(data.measured_files()):
        path = Path(measured)
        relative = path.relative_to(root).as_posix() if path.is_absolute() else path.as_posix()
        if not (root / relative).is_file():
            continue
        try:
            by_line = line_units((root / relative).read_text(encoding="utf-8"))
        except SyntaxError:
            by_line = {}
        for line, contexts in data.contexts_by_lineno(measured).items():
            unit = f"{relative}::{by_line.get(line, MODULE)}"
            if "" in contexts and line in by_line:
                loading.add(unit)
            for context in filter(None, contexts):
                test = _test_id(context)
                executed.setdefault(test, set()).add(unit)
                lines.setdefault(test, {}).setdefault(relative, []).append(line)
    return (
        executed,
        {test: {path: sorted(set(found)) for path, found in paths.items()} for test, paths in lines.items()},
        loading,
    )


def _load(held: dict[str, set[str] | None], module: str, files: list[str] | None) -> None:
    """Add the files under tests one report says a test module loaded; a report without them voids the module's."""
    known = held.setdefault(module, set())
    if known is None or files is None:
        held[module] = None
    else:
        known.update(files)


def _loaded(held: dict[str, set[str] | None]) -> dict[str, list[str] | None]:
    return {module: None if files is None else sorted(files) for module, files in sorted(held.items())}


def build(coverage_file: Path, inputs: list[Path], root: Path, commit: str, environment: str) -> dict[str, Any]:
    executed, lines, loading = _executed(coverage_file, root)
    units = sorted(set[str]().union(*executed.values()))
    index = {name: number for number, name in enumerate(units)}
    tests: dict[str, dict[str, Any]] = {
        test: {"units": sorted(index[name] for name in found), "files": [], "escapes": False}
        for test, found in executed.items()
    }
    shared: dict[tuple[tuple[Any, ...], ...], list[list[Any]]] = {}
    held: dict[str, set[str] | None] = {}
    unreported = set(tests)
    for report in inputs:
        with report.open() as handle:
            for line in filter(str.strip, handle):
                seen = json.loads(line)
                unreported.discard(seen["test"])
                _load(held, _module(seen["test"]), seen.get("loaded"))
                test = tests.setdefault(seen["test"], {"units": [], "files": [], "escapes": False})
                test["files"] = sorted(set(test["files"]) | set(seen["files"]))
                test["escapes"] = test["escapes"] or seen["escapes"]
                if "reasons" in seen:
                    merged = tuple(sorted({tuple(reason) for reason in [*test.get("reasons", ()), *seen["reasons"]]}))
                    test["reasons"] = shared.setdefault(merged, [list(reason) for reason in merged])
    for test in unreported:
        _load(held, _module(test), None)
    return {
        "version": 2,
        "commit": commit,
        "environment": environment,
        "units": units,
        "loading": sorted(loading),
        **({"loaded": _loaded(held)} if inputs else {}),
        "tests": dict(sorted(tests.items())),
        "lines": lines,
    }


def _joined(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    """Return one record of a test two parts hold, its units numbered alike in both."""
    joined: dict[str, Any] = {
        "units": sorted({*first["units"], *second["units"]}),
        "files": sorted({*first["files"], *second["files"]}),
        "escapes": first["escapes"] or second["escapes"],
    }
    if "reasons" in first or "reasons" in second:
        reasons = {tuple(reason) for found in (first, second) for reason in found.get("reasons", ())}
        joined["reasons"] = [list(reason) for reason in sorted(reasons)]
    return joined


def merge(parts: list[dict[str, Any]], commit: str, environment: str) -> dict[str, Any]:
    """Return the manifest one build over the coverage and inputs of every part would write."""
    units = sorted({str(name) for part in parts for name in part["units"]})
    index = {name: number for number, name in enumerate(units)}
    tests: dict[str, dict[str, Any]] = {}
    lines: dict[str, dict[str, list[int]]] = {}
    loads: dict[str, set[str] | None] = {}
    for part in parts:
        for module in set(map(_module, part["tests"])):
            _load(loads, module, part.get("loaded", {}).get(module))
        numbers = [index[name] for name in part["units"]]
        for test, found in part["tests"].items():
            moved: dict[str, Any] = {**found, "units": [numbers[unit] for unit in found["units"]]}
            tests[test] = _joined(tests[test], moved) if test in tests else moved
        for test, paths in part["lines"].items():
            held = lines.setdefault(test, {})
            for path, ran in paths.items():
                held[path] = sorted({*held.get(path, []), *ran})
    return {
        "version": 2,
        "commit": commit,
        "environment": environment,
        "units": units,
        "loading": sorted({str(name) for part in parts for name in part["loading"]}),
        **({"loaded": _loaded(loads)} if any("loaded" in part for part in parts) else {}),
        "tests": dict(sorted(tests.items())),
        "lines": lines,
    }


def _entry(found: dict[str, Any], files: dict[tuple[str, ...], int]) -> list[Any]:
    """Return a test record packed as units, files index, escapes and, when it has one, its outside list's index."""
    entry = [found["units"], files.setdefault(tuple(found["files"]), len(files)), found["escapes"]]
    if "outside" in found:
        entry.append(files.setdefault(tuple(found["outside"]), len(files)))
    return entry


def pack(manifest: dict[str, Any]) -> dict[str, Any]:
    """Return the manifest with each test record packed by _entry, its file lists and line spans stored once, and
    each list of escape reasons stored once with the tests that carry it."""
    files: dict[tuple[str, ...], int] = {}
    spans: dict[tuple[str, tuple[int, ...]], int] = {}
    reasons: dict[tuple[tuple[Any, ...], ...], list[str]] = {}
    packed = {key: value for key, value in manifest.items() if key not in ("tests", "lines")}
    packed["tests"] = {test: _entry(found, files) for test, found in manifest["tests"].items()}
    if "lines" in manifest:
        packed["lines"] = {
            test: [spans.setdefault((path, tuple(found)), len(spans)) for path, found in paths.items()]
            for test, paths in manifest["lines"].items()
        }
    packed["files"] = [list(found) for found in files]
    packed["spans"] = [[path, list(found)] for path, found in spans]
    for test, found in manifest["tests"].items():
        if "reasons" in found:
            reasons.setdefault(tuple(tuple(reason) for reason in found["reasons"]), []).append(test)
    if reasons:
        packed["reasons"] = [[[list(reason) for reason in found], tests] for found, tests in reasons.items()]
    return packed


def _record(entry: list[Any], files: list[Any]) -> dict[str, Any]:
    """Return the test record a packed entry holds, with its outside list only when the entry carries one."""
    units, index, escapes, *outside = entry
    record = {"units": units, "files": files[index], "escapes": escapes}
    if outside:
        (at,) = outside
        record["outside"] = files[at]
    return record


def unpack(packed: dict[str, Any]) -> dict[str, Any]:
    """Return the manifest a packed one holds, each test record restored by _record with its escape reasons."""
    files, spans = packed.pop("files"), packed.pop("spans")
    packed["tests"] = {test: _record(entry, files) for test, entry in packed["tests"].items()}
    for found, tests in packed.pop("reasons", ()):
        for test in tests:
            packed["tests"][test]["reasons"] = found
    if "lines" in packed:
        packed["lines"] = {test: dict(spans[index] for index in found) for test, found in packed["lines"].items()}
    return packed


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def _show(repo: Path, revision: str, path: str) -> str | None:
    shown = subprocess.run(["git", "-C", str(repo), "show", f"{revision}:{path}"], capture_output=True)
    return shown.stdout.decode("utf-8", "replace") if shown.returncode == 0 else None


def producers(*workflows: dict[str, Any]) -> set[str]:
    """Return the jobs the unit tests run in or need, over the jobs of each workflow given."""
    pending, found = list[str](UNIT_JOBS), set[str]()
    while pending:
        name = pending.pop()
        if name in found:
            continue
        found.add(name)
        for jobs in workflows:
            needs = jobs.get(name, {}).get("needs", [])
            pending.extend([needs] if isinstance(needs, str) else needs)
    return found


def _judged_jobs(workflow: dict[str, Any]) -> dict[str, Any]:
    jobs = workflow["jobs"]
    if not isinstance(jobs, dict) or not all(isinstance(jobs[name], dict) for name in ("unit", "split")):
        raise TypeError("the workflow has no unit and split job")
    return cast(dict[str, Any], jobs)


def _strings(value: object, key: str = "") -> Iterator[tuple[bool, str]]:
    """Yield each text of a parsed workflow or action with whether a uses key holds it. Checked out paths are left
    out, since a checkout runs nothing."""
    if isinstance(value, dict):
        for name, item in cast(dict[str, object], value).items():
            if name != "sparse-checkout":
                yield from _strings(item, name)
    elif isinstance(value, list):
        for item in cast(list[object], value):
            yield from _strings(item, key)
    elif isinstance(value, str):
        yield key == "uses", value


def _file_strings(path: str, text: str) -> list[tuple[bool, str]]:
    if path.endswith((".yml", ".yaml")):
        return list(_strings(yaml.safe_load(text)))
    return [(False, "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#")))]


def _named(text: str, uses: bool, tree: set[str]) -> set[str]:
    """Return the files a text names: a script, a used action or workflow, and for a folder or a path that ends in a
    variable or a pattern every file it can mean."""
    found = tree.intersection(SHELL.findall(text))
    for match in NAMED.finditer(text):
        name = posixpath.normpath(match[0].rstrip("."))
        if name.startswith(WORKFLOWS) and not uses:
            continue
        action = tree.intersection((f"{name}/action.yml", f"{name}/action.yaml")) if uses else set[str]()
        if action:
            found |= action
        elif name in tree and text[match.end() : match.end() + 1] not in tuple("$*?[{"):
            found.add(name)
        else:
            found.update(path for path in tree if path.startswith(name))
    return found


def _beside(source: str, text: str, tree: set[str]) -> set[str]:
    """Return the files in the source's folder that its text names, or all of them when it reaches one by a name it
    computes."""
    folder = source[: source.rfind("/") + 1]
    near = {path for path in tree if path.startswith(folder) and path != source}
    named = {path for path in near if path.rsplit("/", 1)[-1] in text}
    return near if COMPUTED.search(text) or BESIDE.search(text) and not named else named


def _used(repo: Path, revision: str) -> frozenset[str] | None:
    """Return the files the jobs the unit tests need use at a revision, None when that cannot be decided."""
    try:
        workflow = yaml.safe_load(_show(repo, revision, TESTS) or "")
        jobs = _judged_jobs(workflow)
        tree = set(_git(repo, "ls-tree", "-rz", "--name-only", "--full-tree", revision).split("\0")) - {""}
        started = [workflow.get("env"), workflow.get("defaults"), *(jobs.get(name) for name in producers(jobs))]
        pending = [("", *found) for found in _strings(started)]
        used = set[str]()
        while pending:
            source, uses, text = pending.pop()
            inside = source.startswith(".github/")
            if WHOLE.search(text) or inside and CLIMBS.search(text):
                return None
            for path in (_named(text, uses, tree) | (_beside(source, text, tree) if inside else set[str]())) - used:
                used.add(path)
                pending.extend((path, *found) for found in _file_strings(path, cast(str, _show(repo, revision, path))))
    except (TypeError, KeyError, AttributeError, yaml.YAMLError):
        return None
    return frozenset(used)


def _executed_files(repo: Path, base: str, head: str, paths: list[str]) -> frozenset[str]:
    """Return the files the unit test jobs use at either commit, every changed file under .github when undecided."""
    changed = frozenset(path for path in paths if path.startswith(".github/"))
    if not changed:
        return changed
    before, after = (_used(repo, revision) for revision in (base, head))
    return changed if before is None or after is None else before | after


def changes(repo: Path, base: str, head: str) -> Changes:
    paths = _git(repo, "diff", "--no-renames", "--name-only", base, head).splitlines()
    _git(repo, "diff", "--no-renames", "--numstat", base, head, "--", "*.py", ".github")
    found = Changes(executed=_executed_files(repo, base, head, paths))
    for path in paths:
        if path.endswith(".py") or path.startswith(".github/"):
            found.append((path, _show(repo, base, path), _show(repo, head, path)))
        else:
            found.append((path, None, None))
    return found


def _global(path: str) -> bool:
    if path in GLOBAL_FILES or path.startswith(GLOBAL_PREFIXES):
        return True
    return path.endswith(".py") and not path.startswith(MEASURED + ("tests/",))


def _reruns_every_test(path: str) -> bool:
    return path in RECORDERS or path.startswith("tests/") and path.endswith("/conftest.py")


def global_change(repo: Path, base: str, head: str) -> str | None:
    try:
        paths = _git(repo, "diff", "--no-renames", "--name-only", base, head).splitlines()
        if every := next(filter(_reruns_every_test, paths), None):
            return every
        executed = _executed_files(repo, base, head, paths)
    except subprocess.SubprocessError:
        return None
    for path in filter(_global, paths):
        judged = path.startswith(WORKFLOWS)
        old, new = (_show(repo, revision, path) if judged else None for revision in (base, head))
        if global_input(path, old, new, 2, executed):
            return path
    return None


def workflow_execution_changed(old: str | None, new: str | None) -> bool:
    try:
        before, after = (yaml.safe_load(text) for text in (old, new))  # pyright: ignore[reportArgumentType]
        jobs, moved = _judged_jobs(before), _judged_jobs(after)
        return any(before.get(key) != after.get(key) for key in ("env", "defaults")) or any(
            jobs.get(name) != moved.get(name) for name in producers(jobs, moved)
        )
    except (TypeError, KeyError, AttributeError, yaml.YAMLError):
        return True


def global_input(
    path: str, old: str | None, new: str | None, version: int | None, executed: frozenset[str] | None = None
) -> bool:
    if version == 2 and path not in GLOBAL_FILES:
        if path.startswith(EXAMPLES):
            return False
        if path.startswith(WORKFLOWS):
            if not path.endswith(".py"):
                return path in (executed or ()) or path == TESTS and workflow_execution_changed(old, new)
        elif path.startswith(".github/") and executed is not None:
            return path in executed
    return _global(path)


def _openers(tests: dict[str, Any], opened: Callable[[Iterable[str]], bool]) -> set[str]:
    """Return the tests with a list of opened files the question holds for, asked once for a list many tests share."""
    asked: dict[int, bool] = {}
    hit: set[str] = set()
    for test, found in tests.items():
        for files in (found["files"], found.get("outside", ())):
            if id(files) not in asked:
                asked[id(files)] = opened(files)
            if asked[id(files)]:
                hit.add(test)
    return hit


def _reader_modules(tests: dict[str, Any], path: str, moved: bool) -> set[str]:
    """Return the test modules where a test read the path or, for one that appeared or went, any file like it. The
    whole module counts, since a cached helper's read is recorded for its first caller only."""
    like = ".github/" if path.startswith(".github/") else ".semgrep"

    def read(files: Iterable[str]) -> bool:
        return path in files or moved and any(name.startswith(like) and name != SESSION for name in files)

    return set(map(_module, _openers(tests, read)))


def _entries(repo: Path, revision: str) -> dict[str, set[str]]:
    """Return the names each folder of a revision holds, by the folder's name as a record writes it."""
    held: dict[str, set[str]] = {}
    for path in _git(repo, "ls-tree", "-r", "-z", "--name-only", "--full-tree", revision).split("\0"):
        for entry in (PurePosixPath(path), *PurePosixPath(path).parents[:-1]) if path else ():
            held.setdefault(f"{entry.parent}/", set()).add(entry.name)
    return held


def relisted(manifest: dict[str, Any], repo: Path, head: str) -> set[str]:
    """Return the tests that listed a folder which holds other names at head than at the record's commit."""
    tests: dict[str, dict[str, Any]] = manifest["tests"]
    listed = {
        name for files in {tuple(found["files"]) for found in tests.values()} for name in files if name[-1:] == "/"
    }
    if not listed:
        return set()
    before, after = _entries(repo, manifest["commit"]), _entries(repo, head)
    moved = {folder for folder in listed if before.get(folder) != after.get(folder)}
    return {test for test, found in tests.items() if not moved.isdisjoint(found["files"])}


def _module(test: str) -> str:
    return test.split("::", 1)[0]


def _rerun_modules(loaded: dict[str, list[str] | None], modules: set[str], path: str, new: bool) -> set[str]:
    """Return the test modules a changed Python file under tests reruns: those that loaded it and, for a helper, those
    without a whole record and those that loaded a file of its name, which a new one can shadow."""
    name = path.rsplit("/", 1)[-1]
    if name.startswith("test_"):
        return {path} | {module for module in modules if path in (loaded.get(module) or ())}
    if _reruns_every_test(path) or new and name.removesuffix(".py") in sys.stdlib_module_names:
        return modules

    def reruns(held: list[str] | None) -> bool:
        return held is None or path in held or new and any(file.rsplit("/", 1)[-1] == name for file in held)

    return {module for module in modules if reruns(loaded.get(module))}


def invalidated(manifest: dict[str, Any], changed: list[Change], followed: bool = False) -> tuple[set[str], str | None]:
    tests = manifest["tests"]
    executed = changed.executed if isinstance(changed, Changes) else None
    for path, old, new in changed:
        if global_input(path, old, new, manifest.get("version"), executed):
            return set(tests), path
    units = affected_units(manifest["units"], changed, followed)
    paths = {path for path, _, _ in changed}
    hit = _openers(tests, lambda files: not paths.isdisjoint(files))
    loaded: dict[str, list[str] | None] = manifest.get("loaded", {})
    modules = {_module(test) for test in tests}
    rerun = {module for module in modules if loaded.get(module) is None} if "loaded" in manifest else set[str]()
    source_changed = False
    for path, old, new in changed:
        if path.startswith(MEASURED):
            source_changed = True
            if path.endswith(".py"):
                continue
        if path.startswith("tests/") and path.endswith(".py"):
            source_changed = True
            rerun |= _rerun_modules(loaded, modules, path, old is None)
            continue
        if path.startswith((".github/", *EXAMPLES)):
            rerun |= _reader_modules(tests, path, old is None or new is None)
        if path.startswith(("tests/", ".github/", *EXAMPLES)):
            source_changed = True
    for test, found in tests.items():
        if (source_changed and found["escapes"]) or _module(test) in rerun or units.intersection(found["units"]):
            hit.add(test)
    return hit, None


def share(manifest: dict[str, Any], repo: Path, ref: str, merges: int) -> dict[str, Any]:
    commits = _git(repo, "rev-list", "--first-parent", f"-n{merges}", ref).split()
    total = len(manifest["tests"])
    rows: list[dict[str, Any]] = []
    for commit in commits:
        hit, cause = invalidated(manifest, changes(repo, f"{commit}^1", commit))
        rows.append({"commit": commit, "invalidated": len(hit), "reusable": 1 - len(hit) / total, "global": cause})
    shares = [row["reusable"] for row in rows]
    return {
        "tests": total,
        "merges": len(rows),
        "mean": statistics.mean(shares) if shares else 0.0,
        "median": statistics.median(shares) if shares else 0.0,
        "rows": rows,
    }


def node(test: str) -> str:
    return re.sub(r"@[^\[\]]*$", "", test)


def plan(
    manifest: dict[str, Any],
    changed: list[tuple[str, str | None, str | None]],
    run: str,
    readers: Callable[[], set[str]] = set,
) -> dict[str, Any]:
    """Return the tests a run may leave out: neither invalidated by the change nor among those readers names, which is
    asked only while a test is left."""
    hit, cause = invalidated(manifest, changed, followed=readers is not set)
    if len(hit) < len(manifest["tests"]):
        hit |= readers()
    reused = sorted({node(test) for test in manifest["tests"] if test not in hit})
    return {"run": run, "commit": manifest["commit"], "global": cause, "invalidated": len(hit), "tests": reused}


def deselect(reused: list[str], collected: list[str]) -> dict[str, list[str]]:
    tests = set(reused).intersection(collected)
    files: dict[str, bool] = {}
    for nodeid in collected:
        path = nodeid.split("::", 1)[0]
        files[path] = files.get(path, True) and nodeid in tests
    return {"tests": sorted(tests), "files": sorted(path for path, whole in files.items() if whole)}


def branch_only(plans: list[dict[str, Any]], tests: list[str]) -> list[str]:
    dev = {test for plan in plans if "runs" not in plan for test in plan["tests"]}
    return [test for test in tests if test not in dev]


def _deselect_plans(paths: list[Path], collected: Path, out: Path) -> int:
    plans = [json.loads(path.read_text()) for path in paths]
    chosen = deselect([test for plan in plans for test in plan["tests"]], json.loads(collected.read_text()))
    if len(plans) > 1 or any("runs" in plan for plan in plans):
        chosen["branch"] = branch_only(plans, chosen["tests"])
    out.write_text(json.dumps(chosen))
    print(f"Reusing {len(chosen['tests'])} collected tests; {len(chosen['files'])} test files are not collected")
    if "branch" in chosen:
        print(f"{len(chosen['branch'])} of them passed on earlier runs of this pull request")
    return 0


def _write(manifest: dict[str, Any], out: Path, packed: Path | None) -> int:
    out.write_text(json.dumps(manifest, separators=(",", ":")))
    if packed:
        packed.write_text(json.dumps(pack(manifest), separators=(",", ":")))
    escaping = sum(found["escapes"] for found in manifest["tests"].values())
    print(f"Dependency manifest: {len(manifest['tests'])} tests, {len(manifest['units'])} units, {escaping} escape")
    return 0


def _merge_parts(folder: Path, least: int, commit: str, environment: str) -> dict[str, Any] | str:
    """Return the manifest of the parts under a folder, or why they cannot make a whole record."""
    parts = [unpack(json.loads(path.read_text())) for path in sorted(folder.rglob("*.json"))]
    if len(parts) < max(least, 1):
        return f"{len(parts)} of {least} parts of the dependency manifest under {folder}."
    if any(part["commit"] != commit for part in parts):
        return f"A part of the dependency manifest names another commit than {commit}."
    manifest = merge(parts, commit, environment)
    if not any(found["files"] for found in manifest["tests"].values()):
        return "No part of the dependency manifest holds the input reports of a test."
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    built = commands.add_parser("build")
    built.add_argument("--coverage", type=Path, required=True)
    built.add_argument("--inputs", type=Path, required=True)
    built.add_argument("--root", type=Path, default=Path.cwd())
    built.add_argument("--commit", required=True)
    built.add_argument("--environment", required=True)
    built.add_argument("--out", type=Path, required=True)
    built.add_argument("--packed", type=Path)
    built.add_argument("--partial", action="store_true", help="one shard's part, which may hold no test of its own")
    merged = commands.add_parser("merge")
    merged.add_argument("--parts", type=Path, required=True)
    merged.add_argument("--least", type=int, default=1, help="the parts below which the record is incomplete")
    merged.add_argument("--commit", required=True)
    merged.add_argument("--environment", required=True)
    merged.add_argument("--out", type=Path, required=True)
    merged.add_argument("--packed", type=Path, required=True)
    checked = commands.add_parser("invalidated")
    checked.add_argument("--manifest", type=Path, required=True)
    checked.add_argument("--repo", type=Path, default=Path.cwd())
    checked.add_argument("--base")
    checked.add_argument("--head", default="HEAD")
    measured = commands.add_parser("share")
    measured.add_argument("--manifest", type=Path, required=True)
    measured.add_argument("--repo", type=Path, default=Path.cwd())
    measured.add_argument("--ref", default="origin/dev")
    measured.add_argument("--merges", type=int, default=40)
    deselected = commands.add_parser("deselect")
    deselected.add_argument("--plan", type=Path, action="append", required=True)
    deselected.add_argument("--collected", type=Path, required=True)
    deselected.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "deselect":
        return _deselect_plans(args.plan, args.collected, args.out)
    if args.command == "build":
        reports = sorted(args.inputs.rglob("*.jsonl"))
        if not reports and not args.partial:
            print(f"::error::No dependency input reports under {args.inputs}.", file=sys.stderr)
            return 1
        manifest = build(args.coverage, reports, args.root.resolve(), args.commit, args.environment)
        if not manifest["tests"] and not args.partial:
            print("::error::The coverage data holds no per test contexts.", file=sys.stderr)
            return 1
        return _write(manifest, args.out, args.packed)
    if args.command == "merge":
        whole = _merge_parts(args.parts, args.least, args.commit, args.environment)
        if isinstance(whole, str):
            print(f"::error::{whole}", file=sys.stderr)
            return 1
        return _write(whole, args.out, args.packed)
    manifest = json.loads(args.manifest.read_text())
    if args.command == "invalidated":
        hit, cause = invalidated(manifest, changes(args.repo, args.base or manifest["commit"], args.head))
        print(json.dumps({"global": cause, "tests": sorted(hit)}, indent=2))
        return 0
    found = share(manifest, args.repo, args.ref, args.merges)
    print(json.dumps(found, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

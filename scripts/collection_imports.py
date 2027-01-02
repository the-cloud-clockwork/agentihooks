"""Finds the MCP SDK a test module loads while collecting or when its tests run, from module sources under a root."""

import ast
import os
import re
from functools import cache
from pathlib import Path

HEAVY = frozenset({"mcp", "mcp_types", "fastmcp"})
_COMMENTS_STRINGS_CONTINUATIONS = re.compile(
    r"#[^\n]*|(\"\"\"|''')(?:\\[\s\S]|[^\\])*?\1|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|\\\n"
)
_IMPORT_BODY = (
    r"(?:import\s+(?P<modules>[^\n;]+)|from\s+(?P<module>\w[\w.]*)\s+import\s*(?P<members>\([^)]*\)|[^\n;]+))"
)
_IMPORT = re.compile(r"(?:^|;[ \t]*)" + _IMPORT_BODY, re.MULTILINE)
_ANY_IMPORT = re.compile(r"(?:^[ \t]*|;[ \t]*)" + _IMPORT_BODY, re.MULTILINE)
_FUNCTION = re.compile(r"([ \t]*)(?:async[ \t]+)?def[ \t]+(\w+)\b")
SDK_GROUP = 'xdist_group("mcp-sdk")'


@cache
def _entries(folder: Path) -> frozenset[str]:
    try:
        return frozenset(os.listdir(folder))
    except OSError:
        return frozenset()


@cache
def _module_file(root: Path, name: str) -> Path | None:
    base = root.joinpath(*name.split("."))
    beside = _entries(base.parent)
    if f"{base.name}.py" in beside and (path := base.with_suffix(".py")).is_file():
        return path
    if base.name in beside and "__init__.py" in _entries(base) and (path := base / "__init__.py").is_file():
        return path
    return None


def _import_names(source: str, pattern: re.Pattern[str] = _IMPORT) -> set[str]:
    names: set[str] = set()
    for match in pattern.finditer(_COMMENTS_STRINGS_CONTINUATIONS.sub(" ", source)):
        if match["modules"]:
            names |= {alias.split()[0] for alias in match["modules"].split(",")}
        else:
            module = match["module"]
            names.add(module)
            members = match["members"].strip("() \t").split(",")
            names |= {f"{module}.{alias.split()[0]}" for alias in members if alias.strip()}
    return names


def imports_one_of(source: str, modules: set[str]) -> bool:
    """Return whether the source imports one of these modules or anything below it, at its top or inside a function."""
    within = tuple(f"{module}." for module in modules)
    return any(f"{name}.".startswith(within) for name in _import_names(source, _ANY_IMPORT))


@cache
def _module_level_imports(path: Path) -> frozenset[str]:
    names = _import_names(path.read_text())
    return frozenset(".".join(parts[:i]) for parts in (n.split(".") for n in names) for i in range(1, len(parts) + 1))


def loads_heavy(root: Path, name: str, seen: set[str]) -> bool:
    """Return whether importing the named module under root loads the MCP SDK, skipping modules already seen."""
    if name in seen:
        return False
    seen.add(name)
    if name.split(".")[0] in HEAVY:
        return True
    path = _module_file(root, name)
    parents = {name.rsplit(".", i)[0] for i in range(1, name.count(".") + 1)}
    return path is not None and any(loads_heavy(root, dep, seen) for dep in parents | _module_level_imports(path))


def heavy_import(root: Path, name: str) -> str:
    """Return the package or import of the named module that loads the MCP SDK with it, or nothing when none does."""
    path = _module_file(root, name)
    parents = {name.rsplit(".", i)[0] for i in range(1, name.count(".") + 1)}
    loaded = sorted(parents | _module_level_imports(path)) if path else []
    return next((dep for dep in loaded if loads_heavy(root, dep, set())), "")


@cache
def _function_sources(path: Path) -> dict[str, str]:
    lines = path.read_text().splitlines(keepends=True)
    bodies: dict[str, str] = {}
    for i, line in enumerate(lines):
        if (match := _FUNCTION.match(line)) and match[2] not in bodies:
            body: list[str] = []
            for rest in lines[i + 1 :]:
                stripped = rest.lstrip()
                if stripped and len(rest) - len(stripped) <= len(match[1]) and not stripped.startswith(")"):
                    break
                body.append(rest)
            bodies[match[2]] = "".join(body)
    return bodies


@cache
def _function_imports(path: Path, function: str) -> frozenset[str]:
    return frozenset(_import_names(_function_sources(path).get(function, ""), _ANY_IMPORT))


def calls_heavy(root: Path, name: str, seen: set[str]) -> bool:
    """Return whether calling the named function of a module under root imports a module that loads the MCP SDK."""
    module, _, function = name.rpartition(".")
    path = _module_file(root, module) if module else None
    if path is None or _module_file(root, name) is not None:
        return False
    return any(loads_heavy(root, dep, seen) for dep in _function_imports(path, function))


def loads_sdk_when_run(root: Path, source: str, seen: set[str] | None = None) -> bool:
    """Return whether the source, run against the modules under root, loads the MCP SDK at any import or call."""
    seen = set() if seen is None else seen
    return any(
        loads_heavy(root, name, seen) or calls_heavy(root, name, seen) for name in _import_names(source, _ANY_IMPORT)
    )


def _grouped(marks: list[ast.expr]) -> bool:
    return any(SDK_GROUP in ast.unparse(mark).replace("'", '"') for mark in marks)


def _marks(scope: ast.Module | ast.ClassDef) -> list[ast.expr]:
    assigned = [s.value for s in scope.body if isinstance(s, ast.Assign) and ast.unparse(s.targets[0]) == "pytestmark"]
    return assigned + (scope.decorator_list if isinstance(scope, ast.ClassDef) else [])


def _imported(tree: ast.Module) -> dict[str, str]:
    names: dict[str, str] = {}
    for statement in tree.body:
        if isinstance(statement, ast.ImportFrom):
            names |= {alias.asname or alias.name: f"{statement.module}.{alias.name}" for alias in statement.names}
        elif isinstance(statement, ast.Import):
            names |= {alias.asname or alias.name.split(".")[0]: alias.name for alias in statement.names}
    return names


def _members_and_requests(part: ast.AST) -> list[str]:
    if isinstance(part, ast.Attribute) and ast.unparse(part.value) in ("self", "cls"):
        return [part.attr]
    if isinstance(part, ast.Call) and ast.unparse(part.func).endswith(("usefixtures", "getfixturevalue")):
        return [arg.value for arg in part.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]
    return []


def _reaches_sdk(root: Path, start: list[ast.AST], helpers: dict[str, list[ast.AST]], imported: dict[str, str]) -> bool:
    waiting, met = list(start), set[str]()
    while waiting:
        node = waiting.pop()
        parts = list(ast.walk(node))
        names = {part.id for part in parts if isinstance(part, ast.Name)}
        loaded = _import_names(ast.unparse(node), _ANY_IMPORT) | {imported[name] for name in names if name in imported}
        if any(loads_heavy(root, name, set()) or calls_heavy(root, name, set()) for name in loaded):
            return True
        names |= {part.arg for part in parts if isinstance(part, ast.arg)}
        names |= {name for part in parts for name in _members_and_requests(part)}
        waiting += [helper for name in names - met for helper in helpers.get(name, [])]
        met |= names
    return False


def ungrouped_sdk_tests(root: Path, source: str) -> list[str]:
    """Return the tests of a source that load the MCP SDK outside its worker group, through helpers and fixtures too."""
    if SDK_GROUP not in source:
        return ["every test"]
    tree = ast.parse(source)
    if _grouped(_marks(tree)):
        return []
    helpers: dict[str, list[ast.AST]] = {}
    tests: list[tuple[str, list[ast.AST]]] = []
    shared: list[ast.AST] = []
    for scope in (tree, *(node for node in tree.body if isinstance(node, ast.ClassDef))):
        functions = [node for node in scope.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)]
        around: list[ast.AST] = [*_marks(scope)]
        for node in functions:
            if not node.name.startswith("test"):
                helpers.setdefault(node.name, []).append(node)
                if node.name.startswith("setup") or "autouse=True" in map(ast.unparse, _keywords(node)):
                    around.append(node)
        if scope is tree:
            shared = around
            helpers |= {node.name: [node] for node in tree.body if isinstance(node, ast.ClassDef)}
        for node in functions:
            if node.name.startswith("test") and not _grouped([*_marks(scope), *node.decorator_list]):
                tests.append((node.name, [node, *around, *shared]))
    imported = _imported(tree)
    return [name for name, start in tests if _reaches_sdk(root, start, helpers, imported)]


def _keywords(function: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.keyword]:
    return [word for call in function.decorator_list if isinstance(call, ast.Call) for word in call.keywords]

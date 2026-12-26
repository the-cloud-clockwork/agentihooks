"""The tests that can see a changed module level name without having run a line of its file.

A constant, a default or a class body is evaluated once per process, while its module loads, so coverage gives it to no
test. A changed name is followed by its spelling instead: to each function and module level statement that names it in
its own file or in a file that names its module, and from such a statement to the names it binds. A statement that binds
none, such as a call that registers something, can touch every name of its own module and of each module it names.
Code that names a module and one of ANY_NAME can read any name of it.
"""

import ast
import re
import subprocess
import sys
from collections import defaultdict
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from scripts import dep_manifest

TREES = ("hooks", "scripts", "tests")
WORD = re.compile(r"\w+")
ANY_NAME = frozenset({"__dict__", "vars", "getmembers"})
LISTED = ANY_NAME | {"dir"}
NO_NAME: frozenset[str] = frozenset()
TOP = "tests/conftest.py"


class Statement(NamedTuple):
    binds: frozenset[str]
    text: str
    words: frozenset[str]


class Module(NamedTuple):
    statements: tuple[Statement, ...]
    functions: dict[str, frozenset[str]]


def _words(text: str) -> frozenset[str]:
    return frozenset(WORD.findall(text))


def _bound(node: ast.AST) -> set[str]:
    found: set[str] = set()
    for part in ast.walk(node):
        if isinstance(part, (ast.Name, ast.Attribute, ast.Subscript)) and isinstance(part.ctx, (ast.Store, ast.Del)):
            root: ast.AST = part
            while isinstance(root, (ast.Attribute, ast.Subscript)):
                if isinstance(root, ast.Attribute):
                    found.add(root.attr)
                root = root.value
            if isinstance(root, ast.Name):
                found.add(root.id)
        elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(part.name)
        elif isinstance(part, ast.alias):
            found.add((part.asname or part.name).split(".")[0])
    return found


@cache
def read(text: str) -> Module:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    statements: list[Statement] = []
    functions: dict[str, frozenset[str]] = {}

    def source(first: int, last: int) -> str:
        return "\n".join(lines[first - 1 : last])

    def visit(node: ast.stmt, prefix: str, owner: str) -> None:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            origin = f"{node.level} {node.module or ''}" if isinstance(node, ast.ImportFrom) else "0"
            for alias in node.names:
                name = owner or (alias.asname or alias.name).split(".")[0]
                text = f"{origin} {alias.name} {alias.asname or ''}"
                statements.append(Statement(frozenset({name}), text, _words(text)))
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            first = min([node.lineno, *(mark.lineno for mark in node.decorator_list)])
            head = source(first, max(node.lineno, node.body[0].lineno - 1))
            statements.append(Statement(frozenset({owner or node.name}), head, _words(head)))
            if not isinstance(node, ast.ClassDef):
                name = prefix + node.name
                functions[name] = functions.get(name, frozenset()) | _words(source(first, node.end_lineno or first))
                return
            for child in node.body:
                visit(child, f"{prefix}{node.name}.", owner or node.name)
            return
        if (isinstance(node, ast.If) and "__main__" in ast.unparse(node.test)) or (
            isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        ):
            return
        text = source(node.lineno, node.end_lineno or node.lineno)
        statements.append(Statement(frozenset({owner} if owner else _bound(node)), text, _words(text)))

    for node in ast.parse(text).body:
        visit(node, "", "")
    return Module(tuple(statements), functions)


def changed_statements(old: str | None, new: str | None) -> list[Statement]:
    """Return the module level statements of the old module whose names are bound otherwise in the new one, and of both
    those that bind no name and are not in the other."""
    before = read(old).statements if old is not None else ()
    after = read(new).statements if new is not None else ()

    def texts(statements: tuple[Statement, ...]) -> dict[frozenset[str], list[str]]:
        found: dict[frozenset[str], list[str]] = {}
        for statement in statements:
            found.setdefault(statement.binds, []).append(" ".join(statement.text.split()))
        return found

    one, other = texts(before), texts(after)
    changed = {binds for binds in one.keys() | other.keys() if one.get(binds) != other.get(binds)}
    names = set[str]().union(*changed)
    bare = [] if old is None else [found for found in after if not found.binds and NO_NAME in changed]
    return [found for found in before if (found.binds & names if found.binds else NO_NAME in changed)] + bare


def sources(repo: Path, revision: str) -> dict[str, str]:
    """Return the text of every Python file under the followed trees of a revision, read without a checkout."""

    def git(*args: str, given: bytes = b"") -> bytes:
        return subprocess.run(["git", "-C", str(repo), *args], input=given, check=True, capture_output=True).stdout

    listed = git("ls-tree", "-r", "-z", "--format=%(objectname) %(path)", revision, "--", *TREES).decode()
    blobs = [entry.split(" ", 1) for entry in listed.split("\0") if entry.endswith(".py")]
    packed = git("cat-file", "--batch", given="".join(f"{blob}\n" for blob, _ in blobs).encode())
    found: dict[str, str] = {}
    start = 0
    for _, path in blobs:
        header = packed.index(b"\n", start)
        end = header + 1 + int(packed[start:header].split()[2])
        found[path] = packed[header + 1 : end].decode("utf-8", "replace")
        start = end + 1
    return found


def _called(path: str) -> str:
    file = PurePosixPath(path)
    return file.parent.name if file.name == "__init__.py" else file.stem


def _last(node: ast.AST) -> str:
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def _reaches(text: str, module: str, names: set[str]) -> bool:
    """Return whether a source can reach one of the names through a module: imported from it, as its attribute, written
    in a text or, once the source hands the module itself on, through anything it could be handed to."""
    parts = list(ast.walk(ast.parse(text)))
    called = {module}
    for found in parts:
        if isinstance(found, ast.ImportFrom) and (found.module or module).split(".")[-1] == module:
            if not (names | {"*"}).isdisjoint(alias.name for alias in found.names):
                return True
        if isinstance(found, (ast.Import, ast.ImportFrom)):
            called.update(alias.asname for alias in found.names if alias.asname and alias.name.split(".")[-1] == module)
    attributes = [part for part in parts if isinstance(part, ast.Attribute)]
    texts = {part.value for part in parts if isinstance(part, ast.Constant) and isinstance(part.value, str)}
    owners = {_last(part.value) for part in attributes if part.attr in names | {"__dict__"}}
    if owners & called or any(f"{module}.{name}" in found for found in texts for name in names):
        return True
    bases = {id(part.value) for part in attributes}
    if not any(_last(part) in called and id(part) not in bases for part in parts) and not any(
        found.split(".")[-1] == module for found in texts
    ):
        return False
    whole = not LISTED.isdisjoint(map(_last, parts))
    return whole or bool(owners - sys.stdlib_module_names) or not names.isdisjoint(texts)


class Names:
    """The changed names each file of a tree can see, and the functions and test files that use one."""

    def __init__(self, tree: dict[str, str], loading: set[str]) -> None:
        self.tree = tree
        self.loading = loading
        self.homes: defaultdict[str, set[str]] = defaultdict(set)
        self.named: defaultdict[str, set[str]] = defaultdict(set)
        self.followed: defaultdict[str, set[str]] = defaultdict(set)
        self.pending: defaultdict[str, set[str]] = defaultdict(set)
        self.units: set[str] = set()
        self.tests: set[str] = set()
        for path, text in tree.items():
            self.homes[_called(path)].add(path)
            for word in _words(text):
                self.named[word].add(path)

    def follow(self, path: str, names: set[str] | frozenset[str]) -> None:
        if fresh := names - self.followed[path]:
            self.followed[path] |= fresh
            self.pending[path] |= fresh

    def touch(self, path: str, statement: Statement) -> None:
        if statement.binds:
            self.follow(path, statement.binds)
            return
        for home in {path}.union(*(self.homes[word] for word in statement.words)) & self.tree.keys():
            self.follow(home, set[str]().union(*(found.binds for found in read(self.tree[home]).statements)))

    def users(self, path: str, names: set[str]) -> dict[str, set[str]]:
        """Return the files that can use one of the names, each with the words that say so."""
        near = self.named[_called(path)]
        whole = near.intersection(*(self.named[part] for part in PurePosixPath(path).parent.parts))
        whole &= set[str]().union(*(self.named[name] for name in ANY_NAME))
        found = dict.fromkeys(near & set[str]().union(*(self.named[name] for name in names)), names)
        found.update(dict.fromkeys(whole, names | ANY_NAME))
        found.update(dict.fromkeys({path} & self.tree.keys(), names))
        return found

    def use(self, path: str, words: set[str]) -> None:
        module, in_tests = read(self.tree[path]), path.startswith("tests/")
        statements = [statement for statement in module.statements if statement.words & words]
        functions = {name for name, found in module.functions.items() if found & words}
        self.units.update(f"{path}::{name}" for name in functions)
        if in_tests:
            self.follow(path, {name.split(".")[0] for name in functions}.union(*(found.binds for found in statements)))
            if statements or functions:
                self.tests.add(path)
            return
        self.follow(path, {name.split(".")[0] for name in functions if f"{path}::{name}" in self.loading})
        for statement in statements:
            self.touch(path, statement)

    def change(self, path: str, old: str | None, new: str | None) -> None:
        moved = dep_manifest.moved_imports(old, new, {path, *self.tree}) or NO_NAME
        lent: set[str] = set()
        for statement in changed_statements(old, new):
            if statement.binds and statement.binds <= moved:
                lent |= statement.binds
            else:
                self.touch(path, statement)
        if lent:
            self.lend(path, lent)
        bodies = dep_manifest.changed_units(old, new) if old is not None else set[str]()
        self.follow(path, {unit.split(".")[0] for unit in bodies if f"{path}::{unit}" in self.loading})

    def lend(self, path: str, names: set[str]) -> None:
        """Follow standard library names a module imports: other files import most of them on their own, so only the
        module's functions and the files that reach a name through the module count."""
        functions = dep_manifest.functions_using(self.tree[path], frozenset(names))
        self.units.update(f"{path}::{name}" for name in functions)
        self.follow(path, {name.split(".")[0] for name in functions if f"{path}::{name}" in self.loading})
        for user in self.named[_called(path)] - {path}:
            if _reaches(self.tree[user], _called(path), names):
                self.use(user, names | LISTED)
                if any("*" in statement.binds for statement in read(self.tree[user]).statements):
                    self.follow(user, names)

    def spread(self) -> None:
        while self.pending and TOP not in self.tests:
            pending, self.pending = self.pending, defaultdict(set)
            wanted: defaultdict[str, set[str]] = defaultdict(set)
            for path, names in pending.items():
                for user, words in self.users(path, names).items():
                    wanted[user] |= words
            for user, words in wanted.items():
                self.use(user, words)


def readers(
    manifest: dict[str, Any], changed: list[tuple[str, str | None, str | None]], tree: dict[str, str]
) -> set[str]:
    """Return the tests that name a changed module level name directly or through what they run, or every test when a
    file on the way does not parse."""
    tests: dict[str, dict[str, Any]] = manifest["tests"]
    units: list[str] = manifest["units"]
    names = Names(tree, set(manifest.get("loading", units)))
    try:
        for path, old, new in changed:
            if path.endswith(".py") and path.startswith(dep_manifest.MEASURED):
                names.change(path, old, new)
        names.spread()
    except SyntaxError:
        return set(tests)
    used = {index for index, unit in enumerate(units) if unit in names.units}
    folders = tuple(path.removesuffix("conftest.py") for path in names.tests if path.endswith("/conftest.py"))
    return {
        test
        for test, found in tests.items()
        if test.split("::", 1)[0] in names.tests or test.startswith(folders) or not used.isdisjoint(found["units"])
    }


def readers_at(
    manifest: dict[str, Any], changed: list[tuple[str, str | None, str | None]], repo: Path, revision: str
) -> set[str]:
    """Return readers over the tree of a revision, which is read only when the change holds code to follow."""
    if not any(path.endswith(".py") and path.startswith(dep_manifest.MEASURED) for path, _, _ in changed):
        return set()
    return readers(manifest, changed, sources(repo, revision))

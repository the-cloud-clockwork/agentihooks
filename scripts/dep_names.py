"""The tests that can see a changed module level name without having run a line of its file.

A constant, a default or a class body is evaluated once per process, while its module loads, so coverage gives it to no
test. A changed name is followed instead: to each function and module level statement that names it in its own file, or
in a file that names its module by an import, an attribute or a text its imports allow to mean that module, and from
such a statement to the names it binds. A statement that binds none, such as a call that registers something, can touch
every name of its own module and of each module it names. Code that names a module and one of ANY_NAME can read any
name of it.

A Reach holds the words by which code can name something of another file, each with the base it is looked up on: a dotted
name, ANYWHERE when the file's imports do not tell, FIXTURE for a parameter, which only a test file can fill, or all the
words of the text it stands in.
"""

import ast
import re
import subprocess
from collections import defaultdict
from collections.abc import Iterable
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from scripts import dep_manifest

TREES = ("hooks", "scripts", "tests")
WORD = re.compile(r"\w+")
ANY_NAME = frozenset({"__dict__", "vars", "getmembers"})
NO_NAME: frozenset[str] = frozenset()
TOP = "tests/conftest.py"


Base = str | frozenset[str]
Reach = frozenset[tuple[str, Base]]
ANYWHERE = ""
FIXTURE = "()"


class Statement(NamedTuple):
    binds: frozenset[str]
    text: str
    words: frozenset[str]
    reach: Reach
    kind: str


class Function(NamedTuple):
    words: frozenset[str]
    reach: Reach


class Module(NamedTuple):
    statements: tuple[Statement, ...]
    functions: dict[str, Function]
    starred: bool


def _words(text: str) -> frozenset[str]:
    return frozenset(WORD.findall(text))


def _binding(node: ast.AST) -> list[tuple[str, str]]:
    """Return the names one node binds, each with the dotted name an import gives it or ANYWHERE."""
    if isinstance(node, ast.Import):
        roots = [alias.name if alias.asname else alias.name.split(".")[0] for alias in node.names]
        return [(alias.asname or root, root) for alias, root in zip(node.names, roots)]
    if isinstance(node, ast.ImportFrom):
        home = ANYWHERE if node.level else f"{node.module}."
        return [(alias.asname or alias.name, home and home + alias.name) for alias in node.names]
    if isinstance(node, ast.arg):
        return [(node.arg, ANYWHERE)]
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        return [(node.id, ANYWHERE)]
    named = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler, ast.MatchAs, ast.MatchStar)
    return [(node.name, ANYWHERE)] if isinstance(node, named) and node.name else []


def _imported(tree: ast.Module) -> dict[str, str]:
    """Return the dotted name behind each name a file binds by one import only and by nothing else."""
    found: defaultdict[str, set[str]] = defaultdict(set)
    for node in ast.walk(tree):
        for name, origin in _binding(node):
            found[name].add(origin)
    return {name: min(origins) for name, origins in found.items() if len(origins) == 1}


def _base(node: ast.expr, imported: dict[str, str]) -> str:
    """Return the dotted name an expression of plain attributes stands for."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    first = imported.get(node.id, ANYWHERE) if isinstance(node, ast.Name) else ANYWHERE
    return ".".join([first, *reversed(parts)]) if first else ANYWHERE


def _named(node: ast.AST, imported: dict[str, str]) -> set[tuple[str, Base]]:
    """Return the words one node can name something of another file by. A bare name is one of its own file, so only
    ANY_NAME counts among those, on its first argument when it has one."""
    if isinstance(node, ast.Attribute):
        return {(node.attr, _base(node.value, imported))}
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        words = _words(node.value)
        return {(word, ANYWHERE if len(words) == 1 else words) for word in words}
    if isinstance(node, ast.ImportFrom):
        return {(alias.name, ANYWHERE if node.level else node.module or ANYWHERE) for alias in node.names}
    if isinstance(node, ast.arg):
        return {(node.arg, FIXTURE)}
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "multiple":
        return {(given.arg, ANYWHERE) for given in node.keywords if given.arg}
    if isinstance(node, ast.Name) and node.id in ANY_NAME:
        return {(node.id, ANYWHERE)}
    return set()


def _reach(nodes: Iterable[ast.AST], imported: dict[str, str]) -> Reach:
    found: set[tuple[str, Base]] = set()
    looked: set[int] = set()
    for node in (part for start in nodes for part in ast.walk(start)):
        if isinstance(node, ast.Call) and node.args:
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if called in ANY_NAME:
                looked.add(id(node.func))
                found.add((called, _base(node.args[0], imported)))
        if id(node) not in looked:
            found |= _named(node, imported)
    return frozenset(found)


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
    functions: dict[str, Function] = {}
    tree = ast.parse(text)
    imported = _imported(tree)

    def source(first: int, last: int) -> str:
        return "\n".join(lines[first - 1 : last])

    def state(binds: frozenset[str], text: str, parts: Iterable[ast.AST], kind: str = "value") -> None:
        statements.append(Statement(binds, text, _words(text), _reach(parts, imported), kind))

    def visit(node: ast.stmt, prefix: str, owner: str) -> None:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            origin = f"{node.level} {node.module or ''}" if isinstance(node, ast.ImportFrom) else "0"
            for alias in node.names:
                name = owner or (alias.asname or alias.name).split(".")[0]
                parts = [ast.ImportFrom(node.module, [alias], node.level)] if isinstance(node, ast.ImportFrom) else []
                state(frozenset({name}), f"{origin} {alias.name} {alias.asname or ''}", parts, "import")
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            first = min([node.lineno, *(mark.lineno for mark in node.decorator_list)])
            head = source(first, max(node.lineno, node.body[0].lineno - 1))
            if isinstance(node, ast.ClassDef):
                state(frozenset({owner or node.name}), head, [*node.decorator_list, *node.bases, *node.keywords])
                for child in node.body:
                    visit(child, f"{prefix}{node.name}.", owner or node.name)
                return
            parts = [*node.decorator_list, node.args, *([node.returns] if node.returns else [])]
            state(frozenset({owner or node.name}), head, parts, "value" if owner else "function")
            name = prefix + node.name
            words, reach = functions.get(name, Function(frozenset(), frozenset()))
            words |= _words(source(first, node.end_lineno or first))
            functions[name] = Function(words, reach | _reach([node], imported))
            return
        if (isinstance(node, ast.If) and "__main__" in ast.unparse(node.test)) or (
            isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        ):
            return
        text = source(node.lineno, node.end_lineno or node.lineno)
        state(frozenset({owner} if owner else _bound(node)), text, [node])

    for node in tree.body:
        visit(node, "", "")
    starred = any(isinstance(node, ast.ImportFrom) and node.names[0].name == "*" for node in ast.walk(tree))
    return Module(tuple(statements), functions, starred)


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
        self.known: dict[tuple[Base, str], bool] = {}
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

    def stands(self, base: Base, origin: str) -> bool:
        """Whether a base can stand for a file of the tree or for something in it."""
        if (known := self.known.get((base, origin))) is None:
            if not isinstance(base, str):
                known = _called(origin) in base
            elif base == FIXTURE:
                known = origin.startswith("tests/")
            elif base == ANYWHERE or base.split(".")[0] not in TREES:
                known = base == ANYWHERE or base.split(".")[0] in self.homes
            else:
                dotted = origin.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
                same = f"{dotted}.".startswith(f"{base}.") or f"{base}.".startswith(f"{dotted}.")
                known = same or self.passes_on(base.split("."))
            self.known[base, origin] = known
        return known

    def passes_on(self, parts: list[str]) -> bool:
        """Whether a dotted name can lead out of the file it starts in: unless that file is the whole name or defines
        its next part as a function, and does not answer for names it lacks."""
        for end in range(len(parts), 0, -1):
            stem = "/".join(parts[:end])
            for home in {f"{stem}.py", f"{stem}/__init__.py"} & self.tree.keys():
                held = read(self.tree[home])
                replaced = any({"modules", "__name__"} <= found.words for found in held.statements)
                if replaced or "__getattr__" in held.functions:
                    return True
                kinds = {found.kind for found in held.statements if end < len(parts) and parts[end] in found.binds}
                return end < len(parts) and kinds != {"function"}
        return True

    def use(self, path: str, words: dict[str, set[str]]) -> None:
        """Follow the words a file uses, each set under the file its names belong to."""
        module, in_tests = read(self.tree[path]), path.startswith("tests/")
        own = set[str]().union(*(found for origin, found in words.items() if origin == path or module.starred))
        if module.starred:
            self.follow(path, own - ANY_NAME)

        def uses(found: Statement | Function) -> bool:
            return not own.isdisjoint(found.words) or any(
                word in names and origin != path and self.stands(base, origin)
                for word, base in found.reach
                for origin, names in words.items()
            )

        own.update(*(found.binds for found in module.statements if found.kind == "import" and uses(found)))
        statements = [found for found in module.statements if uses(found)]
        functions = {name for name, found in module.functions.items() if uses(found)}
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
        for statement in changed_statements(old, new):
            self.touch(path, statement)
        bodies = dep_manifest.changed_units(old, new) if old is not None else set[str]()
        self.follow(path, {unit.split(".")[0] for unit in bodies if f"{path}::{unit}" in self.loading})

    def spread(self) -> None:
        while self.pending and TOP not in self.tests:
            pending, self.pending = self.pending, defaultdict(set)
            wanted: defaultdict[str, dict[str, set[str]]] = defaultdict(dict)
            for path, names in pending.items():
                for user, words in self.users(path, names).items():
                    wanted[user][path] = words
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

"""The tests that can see a changed module level name without having run a line of its file.

A constant, a default or a class body is evaluated once per process, while its module loads, so coverage gives it to no
test. A changed name is followed instead: to each function and module level statement that names it in its own file, or
in a file that names its module by an import, an attribute or a text its imports allow to mean that module, and from
such a statement to the names it binds. A statement that binds none, such as a call that registers something, can touch
every name of its own module and of each module its code, not its prose, names. Code that names a module and one of
ANY_NAME can read any name of it. A plain method is followed by its own name, see changed_methods.

A Reach holds the words by which code can name something of another file, each with the base it is looked up on: a dotted
name the file's imports give, with leading dots for a relative one, ANYWHERE when they do not tell, or all the words of
the text it stands in. Loose holds the dotted names code hands around as values, so that something else can be looked up
on them out of sight. Flows tell where such a value goes: a module is followed into each parameter, attribute, key and
fixture it is handed to, so that a parameter nothing hands it to is no use of its names. A call of KEEPS hands nothing
to code of this repository, and one of FILLS puts it in what it is called on. A module held under HANDS names is
followed no further once the files its last names reached are done, so that no order of names decides what is followed.
"""

import ast
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterable
from functools import cache
from io import TextIOWrapper
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple, cast

from scripts import dep_ahead, dep_manifest

TREES = ("hooks", "scripts", "tests")
WORD = re.compile(r"\w+")
BLANKS = {code: " " for code in range(128) if not (chr(code).isalnum() or chr(code) == "_")}
IMPORT = re.compile(r"\b(?:from\s+([.\w]+)\s+import\s+(\([^)]*\)|[^\n;]*)|import\s+([^\n;]*))")
COMPUTED = re.compile(r"\b(?:import_module|__import__|run_path|run_module|spec_from_file_location|pytest_plugins)\b")
LOADED = re.compile(r"\b(?:import_module|__import__|run_module)\(\s*[\"'](\w[\w.]*)[\"']\s*[,)]")
WRITTEN = re.compile(rf"\bfrom\s+importlib\s+import\s+import_module\b|{LOADED.pattern}")
BEHIND_DOT = re.compile(r"\.(\w+)")
SPELLED = re.compile(r"[\w./]+")
DERIVED = re.compile(r"class(?<!\wclass) \w+\(([^)]*)\)")
REPLACED = re.compile(r"sys\.modules\[__name__\](?:\.__class__)?\s*=(?!=)")
DEFINED = tuple(re.compile(rf"{word}(?<!\w{word})\s+(\w+)") for word in ("def", "class"))
LOADERS = ("import_module", "__import__", "run_path", "run_module", "spec_from_file_location", "pytest_plugins")
WALKERS = ("dir(", "vars(", "getmembers", "create_autospec", "spec=", "spec_set=", "__dict__")
BUILDERS = ("getattr", "hasattr", "attrgetter", "methodcaller")
MANY = 64
ANY_NAME = frozenset({"__dict__", "vars", "getmembers"})
BY_TEXT = frozenset({"setattr", "getattr", "hasattr", "delattr", "object"})
BY_KEYWORD = frozenset({"multiple", "configure_mock"})
REACHES_ALL = ANY_NAME | {"globals", "setattr", "delattr", "exec", "eval", "reload", "patch"}
KEEPS = BY_TEXT | ANY_NAME | {"cast", "multiple", "reload", "isinstance", "id", "repr", "str", "getsource", "getfile"}
FILLS = frozenset({"append", "add", "insert", "extend", "update", "setdefault", "appendleft", "put", "put_nowait"})
PROTOCOL = frozenset(dir(TextIOWrapper)) | frozenset(dir(dict))
PLAIN = frozenset({"property", "staticmethod", "classmethod"})
WALKS = re.compile(
    r"""(?<![\w.])(?:dir|vars)\((\w+)(?!\w*\)(?:\.get\(|\[)["'])|\b(?:getmembers|create_autospec)\b"""
    r"""|\b(?:autospec|spec|spec_set)=[A-Za-z_]|\b(\w+)\.__dict__\b"""
)
BUILT = re.compile(r"\b(?:getattr|hasattr|attrgetter|methodcaller)\(\s*(?:[^,\"'()]+,\s*)?(?![\"'\s])")


def _kinds(*bases: type[ast.AST]) -> frozenset[type[ast.AST]]:
    """Return node types and those below them, to ask a node's type in one step: millions are asked in a plan."""
    return frozenset(kind for base in bases for kind in (base, *base.__subclasses__()))


MARKS = _kinds(ast.expr_context, ast.operator, ast.unaryop, ast.boolop, ast.cmpop)
LEAVES = _kinds(ast.Name, ast.Constant)
SILENCES = _kinds(ast.Expr, ast.arg, ast.AnnAssign, ast.FunctionDef, ast.AsyncFunctionDef)
SPEAKS = _kinds(ast.Name, ast.Attribute, ast.Constant, ast.Call, ast.ImportFrom)
STORES = _kinds(ast.Assign, ast.AnnAssign, ast.NamedExpr, ast.For, ast.AsyncFor, ast.comprehension)
HANDING = STORES | _kinds(ast.Call, ast.Dict, ast.arguments, ast.FunctionDef, ast.AsyncFunctionDef)
MAKES = _kinds(ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler, ast.MatchAs, ast.MatchStar)
BINDS = MAKES | _kinds(ast.Import, ast.ImportFrom, ast.arg, ast.Name)
NO_NAME: frozenset[str] = frozenset()
TOP = "tests/conftest.py"
HANDS = 400
Base = str | frozenset[str]
Reach = frozenset[tuple[str, Base]]
Taker = tuple[str, tuple[str, ...]]
ANYWHERE = ""
UNKNOWN = "?"
MADE = "!"
ITSELF = "="
EVERY = "*"


SHAPE = re.compile(r"\b(?:signature|getfullargspec|getargspec|__defaults__|__kwdefaults__|__code__|__get__)\b")


MethodContext = tuple[tuple[tuple[str, str], ...], frozenset[str]]


class Body(NamedTuple):
    reach: Reach
    loose: frozenset[str]


class Flow(NamedTuple):
    """A value handed on by a function of a file, its scope. The source is a dotted name the imports give, UNKNOWN with
    a name of the scope or a dotted attribute, MADE for a computed import or ITSELF. It goes to a place, a position or
    a keyword, of the function called, or else to a name: of the scope, or of any file for an attribute, a key and a
    fixture. A value that stands beside a function in a call of something else goes through that call."""

    source: str
    scope: str
    called: str = ""
    place: int | str = ""
    name: str = ""
    anywhere: bool = False
    through: str = ""


class Statement(NamedTuple):
    binds: frozenset[str]
    text: str
    words: frozenset[str]
    body: Body
    imports: bool = False
    method: str = ""


class Function(NamedTuple):
    words: frozenset[str]
    texts: tuple[str, ...]


class Module(NamedTuple):
    statements: tuple[Statement, ...]
    functions: dict[str, Function]
    imported: dict[str, str]
    loose: frozenset[str]
    starred: bool
    flows: frozenset[Flow]
    takers: dict[str, list[Taker]]
    given: frozenset[str]


def words(text: str) -> frozenset[str]:
    """Return the words of a text, each held in memory once however many texts say it."""
    return frozenset(map(sys.intern, set(text.translate(BLANKS).split() if text.isascii() else WORD.findall(text))))


def _under(home: str, name: str) -> str:
    return f"{home}{name}" if home.endswith(".") else f"{home}.{name}"


def _home(node: ast.ImportFrom) -> str:
    return "." * node.level + (node.module or "")


@cache
def taken(text: str) -> dict[str, frozenset[str]]:
    """Return the dotted names behind each name a file's import lines bind, those inside its texts and comments
    included, without parsing it."""
    found: defaultdict[str, set[str]] = defaultdict(set)
    for home, names, whole in IMPORT.findall(text):
        for part in re.sub(r"#[^\n]*|[()\\]", " ", names or whole).split(","):
            if given := part.split():
                first = given[0] if home or "as" in given[1:2] else given[0].split(".")[0]
                known = given[2] if "as" in given[1:2] and len(given) > 2 else first
                found[known].add(_under(home, given[0]) if home else given[0])
    return {name: frozenset(origins) for name, origins in found.items()}


def _binding(node: ast.AST) -> list[tuple[str, str]]:
    """Return the names one node binds, each with the dotted name an import gives it or ANYWHERE."""
    if isinstance(node, ast.Import):
        roots = [alias.name if alias.asname else alias.name.split(".")[0] for alias in node.names]
        return [(alias.asname or root, root) for alias, root in zip(node.names, roots)]
    if isinstance(node, ast.ImportFrom):
        return [(alias.asname or alias.name, _under(_home(node), alias.name)) for alias in node.names]
    if isinstance(node, ast.arg):
        return [(node.arg, ANYWHERE)]
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        return [(node.id, ANYWHERE)]
    named = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler, ast.MatchAs, ast.MatchStar)
    return [(node.name, ANYWHERE)] if isinstance(node, named) and node.name else []


def _base(node: ast.expr, imported: dict[str, str]) -> str:
    """Return the dotted name an expression of plain attributes stands for, or else UNKNOWN with the name it is, with a
    dot before the last attribute or key, and nothing after it for the result of a call."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    named = node.id if isinstance(node, ast.Name) else ANYWHERE
    if first := imported.get(named, ANYWHERE):
        return ".".join([first, *reversed(parts)])
    if not parts and isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        parts = [str(node.slice.value)]
    return f"{UNKNOWN}.{parts[0]}" if parts else f"{UNKNOWN}{named}"


def _named(node: ast.AST, imported: dict[str, str]) -> set[tuple[str, Base]]:
    """Return the words one node can name something of another file by. A bare name is one of its own file."""
    if isinstance(node, ast.Attribute):
        return {(node.attr, _base(node.value, imported))}
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        found = words(node.value)
        return {(word, ANYWHERE if len(found) == 1 else found) for word in found}
    if isinstance(node, ast.ImportFrom):
        return {(alias.name, _home(node)) for alias in node.names}
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "multiple":
        base = _base(node.args[0], imported) if node.args else ANYWHERE
        return {(given.arg, base) for given in node.keywords if given.arg}
    if isinstance(node, ast.Name) and node.id in ANY_NAME:
        return {(node.id, ANYWHERE)}
    return set()


def _looked_up(node: ast.AST) -> tuple[ast.AST, str, ast.expr] | None:
    """Return the part of a call that names something, the word and what it is looked up on: the function for one of
    ANY_NAME, the text for a call such as setattr."""
    if not isinstance(node, ast.Call) or not node.args:
        return None
    called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
    if called in ANY_NAME:
        return node.func, called, node.args[0]
    given = node.args[1] if called in BY_TEXT and len(node.args) > 1 else None
    if isinstance(given, ast.Constant) and isinstance(given.value, str):
        return given, given.value, node.args[0]
    return None


def _silent(node: ast.AST) -> list[ast.AST]:
    """Return the parts of a node that name nothing of another file at run time: a docstring and an annotation."""
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
        return [node.value]
    kept = (getattr(node, "annotation", None), getattr(node, "returns", None))
    parts = [part for start in kept if isinstance(start, ast.expr) for part in ast.walk(start)]
    return [part for part in parts if isinstance(part, (ast.Constant, ast.Name))]


class Parts:
    """The nodes of a syntax tree without its contexts and operators, which name nothing. Each node is asked once for
    the parts below it and for the names it binds, and every walk of a part of the tree reads that."""

    def __init__(self, tree: ast.Module) -> None:
        self.below: dict[ast.AST, list[ast.AST]] = {}
        self.nodes = self.walk(tree)
        self.binding = {node: pairs for node in self.nodes if type(node) in BINDS and (pairs := _binding(node))}

    def walk(self, node: ast.AST) -> list[ast.AST]:
        """Return a node and all below it in the order of ast.walk."""
        found = [node]
        for part in found:
            if type(part) in LEAVES:
                continue
            if (known := self.below.get(part)) is None:
                known = [child for child in ast.iter_child_nodes(part) if type(child) not in MARKS]
                self.below[part] = known
            found += known
        return found

    def bound(self, nodes: Iterable[ast.AST]) -> dict[str, set[str]]:
        found: defaultdict[str, set[str]] = defaultdict(set)
        for node in nodes:
            for name, origin in self.binding.get(node, ()):
                found[name].add(origin)
        return dict(found)

    def drop(self) -> None:
        """Let the tree go: the functions inside a reader hold it in a circle, and the planner collects none."""
        self.below, self.binding, self.nodes = {}, {}, []


def scan(nodes: Iterable[ast.AST], imported: dict[str, str], reaches: bool = True) -> Body:
    """Read nodes given with every parent before its children, for their loose names alone when no reach is asked."""
    found: set[tuple[str, Base]] = set()
    loose: set[str] = set()
    silent: set[int] = set()
    held: set[int] = set()
    for node in nodes:
        kind = type(node)
        if kind in SILENCES:
            silent.update(id(part) for part in _silent(node))
            continue
        if kind not in SPEAKS:
            continue
        if kind is ast.Call and (known := _looked_up(node)):
            part, word, base = known
            silent.add(id(part))
            held.add(id(base))
            if reaches:
                found.add((word, _base(base, imported)))
        if isinstance(node, ast.Attribute):
            held.add(id(node.value))
        if id(node) in silent:
            continue
        if reaches:
            found |= _named(node, imported)
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load) and id(node) not in held:
            loose.add(_base(node, imported))
    return Body(frozenset(found), frozenset(name for name in loose if not name.startswith(UNKNOWN)))


def _whole(node: ast.AST | None) -> list[ast.expr]:
    """Return what an expression can hand on whole, through a choice, a container or the function called for it."""
    if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)):
        itself = isinstance(node, ast.Subscript) and ast.unparse(node) == "sys.modules[__name__]"
        return [node] if itself or not isinstance(node, ast.Subscript) else []
    if isinstance(node, (ast.IfExp, ast.BoolOp, ast.Starred, ast.NamedExpr, ast.Tuple, ast.List, ast.Set, ast.Dict)):
        return [found for part in ast.iter_child_nodes(node) for found in _whole(part)]
    return _whole(node.func) if isinstance(node, ast.Call) else []


class Hands:
    """The flows of one function, or of one statement outside any."""

    def __init__(self, scope: str, origins: dict[str, set[str]], imported: dict[str, str], parts: Parts) -> None:
        self.scope = scope
        self.parts = parts
        self.origins = origins
        self.imported = imported
        self.flows: set[Flow] = set()

    def sources(self, node: ast.AST | None) -> set[str]:
        found: set[str] = set()
        for part in _whole(node):
            if isinstance(part, ast.Subscript):
                found.add(ITSELF)
            elif COMPUTED.fullmatch(part.id if isinstance(part, ast.Name) else getattr(part, "attr", "")):
                found.add(MADE)
            elif isinstance(part, ast.Name):
                found |= {origin or f"{UNKNOWN}{part.id}" for origin in self.origins.get(part.id, ())}
            else:
                found.add(_base(part, self.imported))
        return found

    def name(self, value: ast.AST | None, name: str, anywhere: bool = False) -> None:
        self.flows |= {Flow(source, self.scope, name=name, anywhere=anywhere) for source in self.sources(value)}

    def store(self, target: ast.AST, value: ast.AST | None) -> None:
        if isinstance(target, ast.Name):
            self.name(value, target.id)
        elif isinstance(target, ast.Attribute):
            self.name(value, f".{target.attr}", anywhere=True)
        elif isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant):
            self.name(value, f".{target.slice.value}", anywhere=True)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for part in target.elts:
                self.store(part, value)

    def call(self, node: ast.Call) -> None:
        func = node.func
        called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if called == "setattr" and len(node.args) > 2 and isinstance(node.args[-2], ast.Constant):
            self.name(node.args[-1], f".{node.args[-2].value}", anywhere=True)
        if called in KEEPS:
            return
        if isinstance(func, ast.Attribute) and called in FILLS:
            for value in node.args:
                self.store(func.value, value)
            return
        taker = _base(func, self.imported)
        if isinstance(func, ast.Name) and taker.startswith(UNKNOWN):
            taker = f"{UNKNOWN}{UNKNOWN}{called}"
        given = [*enumerate(node.args), *((part.arg or EVERY, part.value) for part in node.keywords)]
        for place, value in given:
            place = EVERY if isinstance(value, ast.Starred) else place
            beside = {_base(part, self.imported) for _, other in given if other is not value for part in _whole(other)}
            for source in self.sources(value):
                self.flows.add(Flow(source, self.scope, taker, place))
                self.flows |= {Flow(source, self.scope, other, EVERY, through=taker) for other in beside}

    def read(self, node: ast.AST) -> None:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                self.store(target, node.value)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
            self.store(node.target, node.value)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            self.store(node.target, node.iter)
        elif isinstance(node, ast.Call):
            self.call(node)
        elif isinstance(node, (ast.Dict, ast.arguments)):
            self.pair(node)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.fixture(node)

    def pair(self, node: ast.Dict | ast.arguments) -> None:
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    self.name(value, f".{key.value}", anywhere=True)
            return
        last = [*node.posonlyargs, *node.args][::-1]
        for part, value in [*zip(last, node.defaults[::-1]), *zip(node.kwonlyargs, node.kw_defaults)]:
            self.name(value, part.arg)

    def fixture(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        if any("fixture" in ast.unparse(mark) for mark in node.decorator_list):
            for part in self.parts.walk(node):
                if isinstance(part, (ast.Return, ast.Yield)):
                    self.name(part.value, node.name, anywhere=True)


def _taker(node: ast.FunctionDef | ast.AsyncFunctionDef, scope: str) -> Taker:
    """Return the function whose names its parameters are and those: a keyword one after "=", one of many after "*"."""
    given = node.args
    plain = [part.arg for part in (*given.posonlyargs, *given.args)]
    many = [f"*{part.arg}" for part in (given.vararg, given.kwarg) if part]
    return scope, (*plain, *(f"={part.arg}" for part in given.kwonlyargs), *many)


def handed(
    tree: ast.Module, imported: dict[str, str], parts: Parts
) -> tuple[frozenset[Flow], dict[str, list[Taker]], frozenset[str]]:
    """Return what the functions of a file hand on, what each function and class of it takes, and the parameters, each
    after the function it belongs to, that only a caller gives a value."""
    flows: set[Flow] = set()
    takers: defaultdict[str, list[Taker]] = defaultdict(list)
    given: set[str] = set()

    def visit(node: ast.stmt, prefix: str) -> None:
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                visit(child, f"{prefix}{node.name}.")
            starts = [found for found in takers["__init__"] if found[0] == f"{prefix}{node.name}.__init__"]
            fields = [part.target for part in node.body if isinstance(part, ast.AnnAssign)]
            named = [field.id for field in fields if isinstance(field, ast.Name)]
            takers[node.name] += starts or ([(ANYWHERE, ("self", *named))] if named else [])
            return
        inside = parts.walk(node)
        scope = f"{prefix}{node.name}" if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else ""
        hands = Hands(scope, shared | parts.bound(inside) if scope else shared, imported, parts)
        for part in inside:
            if type(part) in HANDING:
                hands.read(part)
            if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)):
                takers[part.name].append(_taker(part, scope))
        flows.update(hands.flows)
        if asked := [part.arg for part in inside if isinstance(part, ast.arg)]:
            kept = parts.bound(part for part in inside if not isinstance(part, ast.arg))
            given.update(f"{scope}:{name}" for name in asked if name not in kept)

    functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    shared = parts.bound(part for node in tree.body if node not in functions for part in parts.walk(node))
    shared |= {node.name: {ANYWHERE} for node in functions}
    for node in tree.body:
        visit(node, "")
    return frozenset(flows), dict(takers), frozenset(given)


def _bound(nodes: Iterable[ast.AST]) -> set[str]:
    found: set[str] = set()
    for part in nodes:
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


def _shape(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """The name of a method and, behind it, all of its head but the annotations, which nothing reads at run time."""
    given = node.args
    named = [part.arg for part in (*given.posonlyargs, *given.args, *given.kwonlyargs)]
    counts = f"{len(given.posonlyargs)} {len(given.args)}"
    packed = [part.arg if part else "" for part in (given.vararg, given.kwarg)]
    defaults = [ast.unparse(part) if part else "" for part in (*given.defaults, *given.kw_defaults)]
    marks = [ast.unparse(mark) for mark in node.decorator_list]
    return f"{node.name} {type(node).__name__} {counts} {named} {packed} {defaults} {marks}"


def _plain(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether only code that names a method, or walks the members of its class, can tell that it is there."""
    if node.name in PROTOCOL or node.name.startswith("__") and node.name.endswith("__"):
        return False
    if not all(isinstance(mark, ast.Name) and mark.id in PLAIN for mark in node.decorator_list):
        return False
    defaults = [part for part in (*node.args.defaults, *node.args.kw_defaults) if part]
    parts = [part for default in defaults for part in ast.walk(default)]
    return not any(isinstance(part, (ast.Call, ast.NamedExpr, ast.Await)) for part in parts)


def _put_together(text: str) -> set[str]:
    """The longest constant part of each name a text puts together, a blank where it holds none."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(f"if True:\n{text}" if text[:1].isspace() else text)):
        if isinstance(node, ast.JoinedStr):
            held = [str(part.value) for part in node.values if isinstance(part, ast.Constant)]
            found.add(max(held, key=len, default=""))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            sides = [side.value for side in (node.left, node.right) if isinstance(side, ast.Constant)]
            found.update(side for side in sides if isinstance(side, str))
    return found


@cache
def read(text: str) -> Module:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    statements: list[Statement] = []
    functions: dict[str, Function] = {}
    tree = ast.parse(text)
    parts = Parts(tree)
    origins = parts.bound(parts.nodes)
    imported = {name: min(found) for name, found in origins.items() if len(found) == 1}
    unsure = {origin for found in origins.values() if len(found) > 1 for origin in found}

    def source(first: int, last: int) -> str:
        return "\n".join(lines[first - 1 : last])

    def state(
        binds: frozenset[str], text: str, nodes: Iterable[ast.AST], imports: bool = False, method: str = ""
    ) -> None:
        statements.append(Statement(binds, text, words(text), scan(nodes, imported), imports, method))

    def below(roots: Iterable[ast.AST]) -> Iterable[ast.AST]:
        return (part for root in roots for part in parts.walk(root))

    def visit(node: ast.stmt, prefix: str, owner: str, bare: bool = False) -> None:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            origin = f"{node.level} {node.module or ''}" if isinstance(node, ast.ImportFrom) else "0"
            for alias in node.names:
                name = owner or (alias.asname or alias.name).split(".")[0]
                alone = [ast.ImportFrom(node.module, [alias], node.level)] if isinstance(node, ast.ImportFrom) else []
                state(frozenset({name}), f"{origin} {alias.name} {alias.asname or ''}", alone, imports=True)
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            first = min([node.lineno, *(mark.lineno for mark in node.decorator_list)])
            head = source(first, max(node.lineno, node.body[0].lineno - 1))
            if isinstance(node, ast.ClassDef):
                roots = [*node.decorator_list, *node.bases, *node.keywords]
                state(frozenset({owner or node.name}), head, below(roots))
                bare = not (owner or roots)
                for child in node.body:
                    visit(child, f"{prefix}{node.name}.", owner or node.name, bare)
                return
            roots = [*node.decorator_list, node.args, *([node.returns] if node.returns else [])]
            method = _shape(node) if bare and _plain(node) else ""
            state(frozenset({owner or node.name}), head, below(roots), method=method)
            name, body = prefix + node.name, source(first, node.end_lineno or first)
            held, texts = functions.get(name, Function(frozenset(), ()))
            functions[name] = Function(held | words(body), (*texts, body))
            return
        if (isinstance(node, ast.If) and "__main__" in ast.unparse(node.test)) or (
            isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        ):
            return
        text, nodes = source(node.lineno, node.end_lineno or node.lineno), parts.walk(node)
        state(frozenset({owner} if owner else _bound(nodes)), text, nodes)

    for node in tree.body:
        visit(node, "", "")
    starred = any(isinstance(node, ast.ImportFrom) and node.names[0].name == "*" for node in parts.nodes)
    loose = scan(parts.nodes, imported, reaches=False).loose | frozenset(unsure - {ANYWHERE})
    found = Module(tuple(statements), functions, imported, loose, starred, *handed(tree, imported, parts))
    parts.drop()
    return found


def read_each(texts: list[str]) -> list[Module | None]:
    """Read files and keep none of them, for a process beside the planner: None for one that does not parse."""
    found: list[Module | None] = []
    for text in texts:
        try:
            found.append(read.__wrapped__(text))
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            found.append(None)
    return found


def body(found: Function, imported: dict[str, str]) -> Body:
    """Read a function from its text, which is done only once a word of it is looked for."""
    trees = [ast.parse(f"if True:\n{text}" if text[:1].isspace() else text) for text in found.texts]
    return scan((node for tree in trees for node in _walked(tree)), imported)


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
    names = set[str]().union(*changed) - changed_methods(old, new).keys()
    bare = [] if old is None else [found for found in after if not found.binds and NO_NAME in changed]
    return [found for found in before if (found.binds & names if found.binds else NO_NAME in changed)] + bare


def _methods(text: str) -> tuple[dict[str, list[str]], dict[str, dict[str, list[str]]]]:
    """Return, by the name bound, the text of every statement but plain methods, and the heads of those by method."""
    rest: defaultdict[str, list[str]] = defaultdict(list)
    methods: defaultdict[str, defaultdict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for found in read(text).statements:
        for name in found.binds:
            if found.method:
                methods[name][found.method.split()[0]].append(found.method)
            else:
                rest[name].append(" ".join(found.text.split()))
    return dict(rest), {name: dict(held) for name, held in methods.items()}


def changed_methods(old: str | None, new: str | None) -> dict[str, set[str]]:
    """Return the plain methods that differ in each class of both modules that differs in nothing else, none for a
    class whose methods differ only in their bodies and annotations.

    Only code that says the name of a method, puts it together or walks the members of what it holds can tell that a
    class has it. A class with bases, keywords or decorators, a special method, one PROTOCOL holds and a default that
    runs code are followed by the name of the class."""
    if old is None or new is None:
        return {}
    (one, before), (other, after) = _methods(old), _methods(new)
    changed: dict[str, set[str]] = {}
    for name in before.keys() | after.keys():
        ours, theirs = before.get(name, {}), after.get(name, {})
        if one.get(name) == other.get(name):
            changed[name] = {method for method in ours.keys() | theirs.keys() if ours.get(method) != theirs.get(method)}
    return changed


def _method_kinds(heads: list[str]) -> set[tuple[str, str]]:
    return {(head.split()[1], head.rsplit("] ", 1)[-1]) for head in heads}


def gained_methods(old: str | None, new: str | None) -> dict[str, set[str]]:
    if old is None or new is None:
        return {}
    rest, after = _methods(new)
    _, before = _methods(old)
    gained: dict[str, set[str]] = {}
    for name, methods in changed_methods(old, new).items():
        other = words(" ".join(rest.get(name, [])))
        if {"__getattr__", "__getattribute__"}.intersection(other):
            continue
        gained[name] = {
            method
            for method in methods & after.get(name, {}).keys()
            if method not in other
            and (
                not before.get(name, {}).get(method)
                or _method_kinds(before[name][method]) == _method_kinds(after[name][method])
            )
            and not any(
                "property" in words(head) for head in [*after[name][method], *before.get(name, {}).get(method, [])]
            )
        }
    return gained


def _attribute_names(node: ast.Call, called: str) -> tuple[set[str], set[str]]:
    if called not in {"getattr", "getattr_static", "hasattr", "setattr", "delattr", "attrgetter", "methodcaller"}:
        return set(), set()
    index = 0 if called in {"attrgetter", "methodcaller"} else 1
    if len(node.args) <= index:
        return {"*"}, {"*"}
    argument = node.args[index]
    named = words(argument.value) if isinstance(argument, ast.Constant) and isinstance(argument.value, str) else {"*"}
    observed = called not in {"getattr", "getattr_static"} or len(node.args) >= 3 or node.keywords
    return set(named), set(named) if observed else set()


def _catches(node: ast.ExceptHandler, shadowed: frozenset[str]) -> bool:
    unrelated = {
        "ValueError",
        "KeyError",
        "IndexError",
        "OSError",
        "RuntimeError",
        "ImportError",
        "AssertionError",
        "StopIteration",
    }
    types = list(ast.walk(node.type)) if node.type else []
    return not types or any(
        isinstance(part, ast.Attribute)
        or isinstance(part, ast.Name)
        and (part.id not in unrelated or part.id in shadowed)
        for part in types
    )


def _module_context(module: Module, source: str) -> MethodContext:
    return _method_context(
        source, tuple(module.imported.items()), frozenset[str]().union(*(found.binds for found in module.statements))
    )


def _method_tree(text: str) -> ast.Module | None:
    text = text.expandtabs()
    indent = " " * (len(text) - len(text.lstrip(" ")) + 4)
    held = f"if True:\n{text}" if text[:1].isspace() else text
    for source in (held, f"{held}\n{indent}pass"):
        try:
            return ast.parse(source)
        except SyntaxError:
            continue
    return None


@cache
def _method_context(
    source: str, imported: tuple[tuple[str, str], ...] | None = None, shadowed: frozenset[str] | None = None
) -> MethodContext:
    if not source:
        return (), frozenset()
    if imported is None or shadowed is None:
        module = read(source)
        imported = tuple(module.imported.items())
        shadowed = frozenset[str]().union(*(found.binds for found in module.statements))
    aliases = dict(imported)
    for name, origin in re.findall(r"(?m)^\s*(\w+)\s*=\s*([\w.]+)\s*$", source):
        first, _, tail = origin.partition(".")
        resolved = ".".join(filter(None, (aliases.get(first, first), tail)))
        if resolved.rsplit(".", 1)[-1] in {
            "getattr",
            "hasattr",
            "getattr_static",
            "getmembers",
            "getmembers_static",
            "vars",
            "dir",
            "attrgetter",
            "methodcaller",
            "signature",
            "raises",
            "suppress",
        }:
            if not aliases.get(name):
                aliases[name] = resolved
    return tuple(aliases.items()), shadowed


def _method_attributes(nodes: list[ast.AST]) -> tuple[set[str], set[str]]:
    reads = {node.attr for node in nodes if isinstance(node, ast.Attribute)}
    asks: set[str] = set()
    return reads, asks


def _walks_internal(node: ast.Call, called: str, imported: dict[str, str]) -> bool:
    if called not in {"getmembers", "getmembers_static", "getattr_static", "vars", "dir"} or not node.args:
        return False
    held = _base(node.args[0], imported)
    return UNKNOWN in held or held.startswith(".") or held.split(".")[0] in TREES


@cache
def method_facts(
    text: str, source: str = "", context: MethodContext | None = None
) -> tuple[frozenset[str], frozenset[str], bool, bool]:
    tree = _method_tree(text)
    if tree is None:
        return frozenset({"*"}), frozenset({"*"}), True, True
    aliases, shadowed = context or _method_context(source)
    imported = dict(aliases)
    shadowed |= frozenset(_bound(ast.walk(tree)))
    nodes = list(ast.walk(tree))
    reads, asks = _method_attributes(nodes)
    handles = False
    shape = False
    for node in nodes:
        if isinstance(node, ast.MatchClass):
            asks.update(node.kwd_attrs)
        if isinstance(node, ast.ExceptHandler):
            handles |= _catches(node, shadowed)
        if not isinstance(node, ast.Call):
            continue
        called = _base(node.func, imported).strip(f"{UNKNOWN}.").rsplit(".", 1)[-1]
        if called in BY_KEYWORD:
            asks.update(given.arg for given in node.keywords if given.arg)
        if called in {"patch", "object"}:
            for argument in node.args:
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    asks.update(BEHIND_DOT.findall(argument.value))
        handles |= called in {"raises", "suppress", "assertRaises", "assertRaisesRegex", "assert_raises"}
        shape |= called in {"signature", "getfullargspec", "getargspec"}
        if _walks_internal(node, called, imported):
            asks.add("*")
        named, observed = _attribute_names(node, called)
        reads.update(named)
        asks.update(observed)
    shape |= bool(reads.intersection({"__code__", "__defaults__", "__kwdefaults__", "__get__"}))
    return frozenset(reads), frozenset(asks), handles, shape


def spoken(text: str, own: set[str]) -> tuple[set[str], set[str]]:
    """Return the words by which a statement can name a module, its names but the file's own, its attributes and a text
    of one word, and the dotted names its longer texts spell. Other words of a text are prose."""
    found: set[str] = set()
    spelled: set[str] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Name):
            found |= {node.id} - own
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.alias):
            found |= words(node.name)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            held = words(node.value)
            found |= held if len(held) == 1 else NO_NAME
            names = {name.strip("./").removesuffix(".py").replace("/", ".") for name in SPELLED.findall(node.value)}
            spelled |= {name for name in names if "." in name}
    return found, spelled


def _made_here(text: str) -> bool:
    """Whether a statement binds something its own file makes, a function, a class, a constant or an instance of a
    class, which can be no module of another file."""
    if re.match(r"\s*(?:@|async def|def|class)\b|\s*@", text):
        return True
    try:
        node = ast.parse(text.strip()).body[0]
    except (SyntaxError, IndexError):
        return False
    value = node.value if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
    if isinstance(value, ast.Call):
        return isinstance(value.func, ast.Name) and value.func.id[:1].isupper()
    return isinstance(value, ast.Constant)


@cache
def looked_up(text: str) -> set[str]:
    """Return the words of a statement, a function or the head of one by which it can look something up on an object:
    attributes, the keywords of a call of BY_KEYWORD, a text of one word, a word behind a dot of a longer one and every
    word of a text it splits. Its other names, keywords and its prose look nothing up."""
    held = f"if True:\n{text}" if text[:1].isspace() else text
    for body in (held, f"{held} pass"):
        try:
            tree = ast.parse(body)
        except SyntaxError:
            continue
        break
    else:
        return set(WORD.findall(text))
    nodes = _walked(tree)
    splits = any(isinstance(node, ast.Attribute) and node.attr == "split" for node in nodes)
    told = {id(node.value) for node in nodes if isinstance(node, ast.Expr)}
    found: set[str] = set()
    for node in nodes:
        if id(node) in told and isinstance(node, ast.Constant):
            continue
        if isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.Call) and _base(node.func, {}).strip(f"{UNKNOWN}.") in BY_KEYWORD:
            found.update(given.arg for given in node.keywords if given.arg)
        elif isinstance(node, ast.MatchClass):
            found.update(node.kwd_attrs)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            said = words(node.value)
            found |= said if len(said) == 1 or splits else set(BEHIND_DOT.findall(node.value))
    return found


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


@cache
def _called(path: str) -> str:
    file = PurePosixPath(path)
    return file.parent.name if file.name == "__init__.py" else file.stem


@cache
def _folder(path: str) -> str:
    return PurePosixPath(path.removesuffix("/__init__.py")).parent.name


@cache
def _dotted(path: str) -> str:
    return path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


@cache
def _above(name: str) -> frozenset[str]:
    """Return a dotted name and every one it starts with."""
    parts = name.split(".")
    return frozenset(".".join(parts[:end]) for end in range(1, len(parts) + 1))


def _says(text: str, parts: tuple[str, ...]) -> bool:
    """Whether a text holds one of the parts a pattern needs, which is told many times faster than the pattern."""
    return any(part in text for part in parts)


def _spells(text: str, folder: str, name: str) -> bool:
    """Whether a text says a folder and a name in it as whole words, with a dot or a slash between."""
    for part in (f"{folder}.{name}", f"{folder}/{name}") if folder else ():
        start = text.find(part)
        while start >= 0:
            beside = text[max(start - 1, 0) : start], text[start + len(part) : start + len(part) + 1]
            if not any(letter.isalnum() or letter == "_" for letter in beside):
                return True
            start = text.find(part, start + 1)
    return False


def _walked(tree: ast.AST) -> list[ast.AST]:
    """Return the nodes of a tree but its contexts and operators, in the order of ast.walk and in half its time."""
    found = [tree]
    for part in found:
        if type(part) in LEAVES:
            continue
        for field in part._fields:
            value = getattr(part, field, None)
            if isinstance(value, list):
                found += [child for child in cast("list[object]", value) if isinstance(child, ast.AST)]
            elif isinstance(value, ast.AST) and type(value) not in MARKS:
                found.append(value)
    return found


class Reading:
    """What was read of the files of a tree. All of it is read in the background from the moment many are asked for,
    since a change that needs so many goes on to need most of them."""

    def __init__(self, tree: dict[str, str]) -> None:
        self.tree = tree
        self.modules: dict[str, Module] = {}
        self.ahead = dep_ahead.Ahead(read_each)
        self.alone = 0
        self.began = False

    def module(self, path: str) -> Module:
        if (known := self.modules.get(path)) is None:
            done = self.ahead.take(path)
            self.modules.update({name: found for name, found in done.items() if found is not None})
            if (known := self.modules.get(path)) is None:
                known = self.modules[path] = read(self.tree[path])
                self.alone += 1
                self.expect(())
        return known

    def expect(self, paths: Iterable[str]) -> None:
        """Begin once MANY files were read here or are about to be."""
        if self.began:
            return
        first = [path for path in paths if path in self.tree and path not in self.modules]
        if max(len(first), self.alone) >= MANY:
            self.begin(first)

    def begin(self, first: Iterable[str] = ()) -> None:
        self.began = True
        rest = self.tree.keys() - self.modules.keys()
        self.ahead.start({path: self.tree[path] for path in (*first, *sorted(rest.difference(first)))})

    def close(self) -> None:
        self.ahead.close()


def begun(repo: Path, base: str, head: str) -> Reading | None:
    """Begin to read the tree of a head before anything is known of the tests, None when its change since the base
    holds no code to follow or git cannot tell."""
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), "diff", "--no-renames", "--name-only", base, head, "--", *dep_manifest.MEASURED],
            check=True,
            capture_output=True,
            text=True,
        )
        if not any(path.endswith(".py") for path in done.stdout.splitlines()):
            return None
        reading = Reading(sources(repo, head))
    except subprocess.SubprocessError:
        return None
    reading.begin()
    return reading


class Names:
    """The changed names each file of a tree can see, and the functions and test files that use one."""

    def __init__(self, tree: dict[str, str], loading: set[str], reading: Reading | None = None) -> None:
        self.tree = tree
        self.loading = loading
        self.reading = reading or Reading(tree)
        self.module = self.reading.module
        self.homes: defaultdict[str, set[str]] = defaultdict(set)
        self.named: defaultdict[str, set[str]] = defaultdict(set)
        self.followed: defaultdict[str, set[str]] = defaultdict(set)
        self.pending: defaultdict[str, set[str]] = defaultdict(set)
        self.units: set[str] = set()
        self.direct: dict[tuple[str, str], bool] = {}
        self.led: dict[tuple[str, str], bool] = {}
        self.given: dict[tuple[str, str], bool] = {}
        self.held: dict[tuple[str, str], bool] = {}
        self.defined: defaultdict[str, set[str]] = defaultdict(set)
        self.spotted: dict[str, defaultdict[str, set[str]]] = {}
        self.landed: dict[tuple[str, Flow], list[tuple[str, str]]] = {}
        self.seen: dict[str, set[str]] = {}
        loaders = {path: text for path, text in tree.items() if _says(text, LOADERS)}
        self.computing = {path for path, text in loaders.items() if COMPUTED.search(WRITTEN.sub("", text))}
        self.loads = {path: LOADED.findall(text) for path, text in loaders.items()}
        self.bodies: dict[tuple[str, str], Body] = {}
        self.taken: dict[str, tuple[str, ...]] = {}
        self.imported: dict[str, tuple[set[str], set[str], set[str]]] = {}
        self.handing: dict[str, tuple[defaultdict[str, list[Flow]], defaultdict[str, list[Flow]]]] = {}
        self.tests: set[str] = set()
        self.methods: set[str] = set()
        self.gained: set[str] = set()
        self.lookups: set[str] = set()
        self.inspections: set[str] = set()
        self.metadata: set[str] = set()
        self.derived = [words(bases) for text in tree.values() for bases in DERIVED.findall(text) if "," in bases]
        for path, text in tree.items():
            self.homes[_called(path)].add(path)
            for word in words(text):
                self.named[word].add(path)
            for name in (name for kind in DEFINED for name in kind.findall(text)):
                self.defined[name].add(path)

    def follow(self, path: str, names: set[str] | frozenset[str]) -> None:
        if fresh := names - self.followed[path]:
            self.followed[path] |= fresh
            self.pending[path] |= fresh

    def touch(self, path: str, statement: Statement) -> None:
        """Follow the names a statement can change. One that binds none, such as a call, can change what it mentions in
        its own file, through the functions and classes there too, and what it reaches in the modules its code names."""
        if statement.binds or path not in self.tree:
            self.follow(path, statement.binds)
            return
        module = self.module(path)
        self.follow(path, self.mentioned(module, statement.words))
        held = [found for found in module.statements if not found.imports and not _made_here(found.text)]
        own = set[str]().union(*(found.binds for found in module.statements))
        said, spelled = spoken(
            statement.text, own - module.imported.keys() - set[str]().union(*(s.binds for s in held))
        )
        homes: set[str] = set()
        given = set(statement.words)
        for word in said:
            target = self.full(module.imported.get(word, ANYWHERE), path)
            near = {home for part in (word, *target.split(".")) for home in self.homes.get(part, ())}
            near = {home for home in near if (self.same(target, home) if target else self.imports(path, home))}
            homes |= near
            given |= set(target.split(".")) if near else set()
        whole: set[str] = set() if statement.words.isdisjoint(REACHES_ALL) else set(homes)
        whole |= {home for home in homes for name in statement.body.loose if self.around(self.full(name, path), home)}
        for name in spelled:
            near = {home for part in name.split(".") for home in self.homes.get(part, ())}
            whole |= {home for home in near if self.same(name, home) or f".{_dotted(home)}".endswith(f".{name}")}
        for home in (homes | whole) - {path}:
            self.follow(home, self.reaches(home, None if home in whole else given))

    def reaches(self, home: str, given: set[str] | None) -> set[str]:
        """Return the names of a file a call can change that says the given words, through the functions and statements
        behind them: every one for a call that says none of them or is handed the file, or when code on the way can set
        a name it does not say."""
        module = self.module(home)
        behind: defaultdict[str, set[str]] = defaultdict(set)
        for found in module.statements:
            for name in found.binds:
                behind[name] |= found.words
        names = set(behind)
        for unit, body in module.functions.items():
            behind[unit.split(".")[0]] |= body.words
        seen, fresh = set[str](), names & given if given is not None else set[str]()
        while fresh:
            seen |= fresh
            said = set[str]().union(*(behind[name] for name in fresh))
            if not said.isdisjoint(REACHES_ALL):
                return names
            fresh = (names & said) - seen
        return seen or names

    @staticmethod
    def mentioned(module: Module, given: frozenset[str]) -> set[str]:
        names = set[str]().union(*(found.binds for found in module.statements))
        bodies: defaultdict[str, set[str]] = defaultdict(set)
        for unit, found in module.functions.items():
            bodies[unit.split(".")[0]] |= found.words
        seen, fresh = set[str](), names & given
        while fresh:
            seen |= fresh
            fresh = (names & set[str]().union(*(bodies[name] for name in fresh))) - seen
        return seen

    def users(self, path: str, names: set[str]) -> dict[str, set[str]]:
        """Return the files that can use one of the names, each with the words that say so."""
        named = self.named[_called(path)]
        spots = self.spots(path) if path in self.tree else {}
        near = named.union(spots.keys() & self.tree.keys(), *(self.naming(name) for name in spots.get(ANYWHERE, ())))
        whole = named.intersection(*(self.named[part] for part in PurePosixPath(path).parent.parts))
        whole &= set[str]().union(*(self.named[name] for name in ANY_NAME))
        found = dict.fromkeys(near & set[str]().union(*(self.named[name] for name in names)), names)
        found.update(dict.fromkeys(whole, names | ANY_NAME))
        found = {user: used for user, used in found.items() if self.obtains(user, path)}
        found.update(dict.fromkeys({path} & self.tree.keys(), names))
        return found

    def full(self, base: str, path: str) -> str:
        """The dotted name behind a relative one of a file."""
        name = base.lstrip(".")
        if name == base:
            return base
        parts = PurePosixPath(path).parent.parts
        return ".".join([*parts[: len(parts) - (len(base) - len(name)) + 1], *([name] if name else [])])

    def same(self, base: str, origin: str) -> bool:
        """Whether a dotted name is a file, a folder around it or something in it."""
        if (first := base.split(".", 1)[0]) not in TREES:
            return first == _called(origin)
        return base in _above(_dotted(origin)) or f"{base}.".startswith(f"{_dotted(origin)}.")

    def around(self, base: str, origin: str) -> bool:
        """Whether a dotted name is a whole file or a folder around it."""
        return base == _called(origin) or base in _above(_dotted(origin))

    def home(self, target: str) -> tuple[str, str]:
        """The file a dotted name starts in, empty when none does, and the name looked up in it."""
        parts = target.split(".")
        for end in range(len(parts), 0, -1):
            stem = "/".join(parts[:end])
            for path in (f"{stem}.py", f"{stem}/__init__.py", *(sorted(self.homes.get(stem, ())) if end == 1 else ())):
                if path in self.tree:
                    return path, parts[end] if end < len(parts) else ""
        return "", ""

    def imports(self, path: str, origin: str) -> bool:
        """Whether a file names another one's module itself: by an import, by its path or by a computed import."""
        if (known := self.direct.get((path, origin))) is None:
            called, dotted = _called(origin), _dotted(origin)
            if path not in self.imported:
                targets = set(self.targets(path))
                inside = {name for name in targets if name.split(".", 1)[0] in TREES}
                outside = {name.split(".", 1)[0] for name in targets - inside}
                self.imported[path] = inside, set[str]().union(*map(_above, inside)), outside
            whole, above, outside = self.imported[path]
            known = self.direct[path, origin] = (
                called in outside
                or dotted in above
                or not whole.isdisjoint(_above(dotted))
                or _spells(self.tree[path], _folder(origin), called)
                or self.computes(path, origin)
            )
        return known

    def targets(self, path: str) -> tuple[str, ...]:
        """The dotted names behind what the import lines of a file bind."""
        if (known := self.taken.get(path)) is None:
            found = taken(self.tree[path]).values()
            known = self.taken[path] = tuple({self.full(target, path): None for names in found for target in names})
        return known

    def computes(self, path: str, origin: str) -> bool:
        """Whether a call in a file can load another one's module: one by a written name loads that module alone."""
        if path not in self.named[_called(origin)]:
            return False
        return path in self.computing or any(self.same(name, origin) for name in self.loads.get(path, ()))

    def naming(self, name: str) -> set[str]:
        return self.named[name.removeprefix(".")]

    def spots(self, origin: str) -> dict[str, set[str]]:
        """The names a module is held under in each file it is handed to, each after the function it belongs to, and
        under ANYWHERE those that hold it in any file: attributes and keys, after a dot, and fixtures."""
        if (known := self.spotted.get(origin)) is None:
            known = self.spotted[origin] = defaultdict(set)
            near = {path for path in self.named[_called(origin)] if path != origin and self.imports(path, origin)}
            self.reading.expect(near)
            fresh = {path for path in near if self.computes(path, origin) or self.loosens(path, origin)} | {origin}
            count = 0
            while fresh and count < HANDS:
                further: set[str] = set()
                for path in sorted(fresh & self.tree.keys()):
                    for flow in self.live(path, origin, near):
                        for place, name in self.lands(flow, path):
                            if place != origin and name not in known[place]:
                                known[place].add(name)
                                count += 1
                                further |= {place} if place else self.naming(name)
                fresh = further
        return known

    def loosens(self, path: str, origin: str) -> bool:
        """Whether a file uses a module itself as a value."""
        return any(self.around(self.full(target, path), origin) for target in self.module(path).loose)

    def live(self, path: str, origin: str, near: set[str]) -> list[Flow]:
        """The values a file hands on that can be another one's module."""
        told, unknown = self.values(path)
        found = [flow for base in _above(_dotted(origin)) | {_called(origin)} for flow in told.get(base, ())]
        found += told.get(MADE, ()) if path in near else ()
        found += told.get(ITSELF, ()) if path == origin else ()
        spots = self.spotted[origin]
        held = spots.get(path, NO_NAME)
        named = {*spots.get(ANYWHERE, NO_NAME), *(spot.partition(":")[2] for spot in held)}
        for name in unknown if EVERY in held else unknown.keys() & named:
            found += [flow for flow in unknown[name] if self.spotted_as(spots, path, flow.scope, name)]
        return found

    def values(self, path: str) -> tuple[dict[str, list[Flow]], dict[str, list[Flow]]]:
        """The values a file hands on, by the whole dotted name they stand for, and those of UNKNOWN by their name."""
        if (known := self.handing.get(path)) is None:
            known = self.handing[path] = defaultdict(list), defaultdict(list)
            for flow in self.module(path).flows:
                if flow.source.startswith(UNKNOWN):
                    known[1][flow.source.removeprefix(UNKNOWN)].append(flow)
                else:
                    told = flow.source in (MADE, ITSELF)
                    known[0][flow.source if told else self.full(flow.source, path)].append(flow)
        return known

    @staticmethod
    def spotted_as(spots: dict[str, set[str]], path: str, unit: str, name: str) -> bool:
        """Whether a name read in a function of a file holds the module."""
        held = spots.get(path, NO_NAME)
        return name in spots.get(ANYWHERE, NO_NAME) or not held.isdisjoint((f"{unit}:{name}", f":{name}", EVERY))

    def lands(self, flow: Flow, path: str) -> list[tuple[str, str]]:
        """The files and names a value handed on is held under."""
        if (known := self.landed.get((path, flow))) is None:
            known = self.landed[path, flow] = self.land(flow, path)
        return known

    def land(self, flow: Flow, path: str) -> list[tuple[str, str]]:
        if not flow.called:
            return [(ANYWHERE, flow.name) if flow.anywhere else (path, f"{flow.scope}:{flow.name}")]
        if flow.through and self.defines(flow.through, path)[0]:
            return []
        homes, name = self.defines(flow.called, path)
        told = not flow.called.startswith(UNKNOWN)
        if not homes and flow.called.startswith(f"{UNKNOWN}.") and not flow.through:
            homes = self.defined.get(name, set())
            homes = homes & self.sees(path) or homes
        found: list[tuple[str, str]] = []
        for home in sorted(homes):
            takers = self.module(home).takers.get(name)
            if takers is None and told and not flow.through:
                found.append((home, EVERY))
            for unit, given in takers or ():
                names = self.placed(flow.place, given)
                found += [(home, f"{unit}:{part}") if unit else (ANYWHERE, f".{part}") for part in names]
        if not homes and isinstance(flow.place, str) and flow.place != EVERY and not flow.through:
            found.append((ANYWHERE, f".{flow.place}"))
        return found

    @staticmethod
    def placed(place: int | str, given: tuple[str, ...]) -> list[str]:
        """The parameters a position, a keyword or EVERY one of them fills."""
        names = [part.lstrip("*=") for part in given]
        many = [part[1:] for part in given if part[0] == "*"]
        if place == EVERY:
            return names
        if isinstance(place, str):
            return [place] if place in names else many
        plain = [part for part in given if part[0] not in "*="]
        first = place + (plain[:1] in (["self"], ["cls"]))
        return plain[first : first + 1] or many

    def defines(self, called: str, path: str) -> tuple[set[str], str]:
        """The file that defines a called function or class, none when nothing tells it, and the name it has there."""
        name = called.lstrip(f"{UNKNOWN}.")
        if called.startswith(UNKNOWN):
            return {path} if name in self.module(path).takers else set(), name
        home, start = self.origin(self.full(called, path))
        last = name.rsplit(".", 1)[-1]
        return {home} - {""}, last if home and last in self.module(home).takers else start or last

    def origin(self, target: str) -> tuple[str, str]:
        """The file that defines what a dotted name stands for, through the imports of the files on the way."""
        seen: set[str] = set()
        while target not in seen:
            seen.add(target)
            path, name = self.home(target)
            if not path or not (further := self.module(path).imported.get(name)):
                return path, name
            target = self.full(further, path)
        return "", ""

    def sees(self, path: str) -> set[str]:
        """The files that define what a file imports."""
        if (known := self.seen.get(path)) is None:
            known = self.seen[path] = {self.origin(target)[0] for target in self.targets(path)}
        return known

    def obtains(self, path: str, origin: str) -> bool:
        """Whether a file can hold another one's module, told without parsing it: it names that module itself, takes
        in something of a file that does, or is handed it by another file."""
        spots = self.spots(origin)
        return (
            self.imports(path, origin)
            or path in spots
            or any(path in self.naming(name) for name in spots.get(ANYWHERE, ()))
            or any(self.leads(target, origin) for target in self.targets(path))
        )

    def leads(self, target: str, origin: str) -> bool:
        """Whether a dotted name comes from a file that names another one's module, through the imports on the way. A no
        is kept only for names searched to the end, so an import circle answers alike whichever is asked first."""
        if (known := self.led.get((target, origin))) is not None:
            return known
        seen, fresh = {target}, [target]
        while fresh:
            asked = fresh.pop()
            path, name = self.home(asked)
            if self.led.get((asked, origin)) or (path and self.imports(path, origin)):
                self.led[target, origin] = True
                return True
            further = taken(self.tree[path]).get(name, NO_NAME) if path else NO_NAME
            more = {self.full(found, path) for found in further} - seen
            seen |= more
            fresh += more
        self.led.update(dict.fromkeys(((name, origin) for name in seen), False))
        return False

    def stands(self, word: str, base: Base, path: str, origin: str, unit: str) -> bool:
        """Whether a base a function of a file looks a word up on can be another one's module. A parameter is one only
        when something hands it there, a folder never, and a text that spells both alike only with the folder."""
        if not isinstance(base, str):
            return _called(origin) in base and (word != _called(origin) or _folder(origin) in base)
        if base == ANYWHERE or base.startswith(UNKNOWN):
            name = base.removeprefix(UNKNOWN)
            if self.spotted_as(self.spots(origin), path, unit, name):
                return True
            return f"{unit}:{name}" not in self.module(path).given and self.holds(path, origin)
        target = self.full(base, path)
        folder = _dotted(origin).startswith(f"{target}.")
        return (self.same(target, origin) and not folder) or self.gives(target, origin)

    def gives(self, target: str, origin: str) -> bool:
        """Whether a dotted name of another file can be the module of a third one."""
        if (known := self.given.get((target, origin))) is None:
            self.given[target, origin] = False
            path, name = self.home(target)
            known = self.given[target, origin] = bool(path) and self.hands_on(path, name, origin)
        return known

    def hands_on(self, path: str, name: str, origin: str) -> bool:
        """Whether a file imports another one's module under a name, hands it around in what it binds to the name, or
        answers for names it lacks."""
        module, text = self.module(path), self.tree[path]
        if module.starred or "__getattr__" in module.functions or REPLACED.search(text):
            return self.imports(path, origin)
        if not name:
            return False
        if further := module.imported.get(name):
            target = self.full(further, path)
            return self.around(target, origin) or self.gives(target, origin)
        bodies = [found.body for found in module.statements if name in found.binds]
        bodies += [self.body(path, unit) for unit in module.functions if unit.split(".")[0] == name]
        loose = {self.full(target, path) for found in bodies for target in found.loose}
        return any(self.around(target, origin) for target in loose) or self.computes(path, origin)

    def holds(self, path: str, origin: str) -> bool:
        """Whether something a file looks a name up on out of sight can be another one's module: it hands that module
        around, computes an import, or takes in something of a file that gives it."""
        if (known := self.held.get((path, origin))) is None:
            loose = {self.full(target, path) for target in self.module(path).loose}
            known = self.held[path, origin] = (
                any(self.around(target, origin) for target in loose)
                or self.computes(path, origin)
                or any(
                    (self.gives(target, origin) and (bool(self.home(target)[1]) or target in loose))
                    or self.returns(target, origin)
                    for target in self.targets(path)
                )
            )
        return known

    def returns(self, target: str, origin: str) -> bool:
        """Whether a whole module hands another one around, so that a call of it can return that one."""
        path, name = self.home(target)
        loose = self.module(path).loose if path and not name else ()
        return any(self.around(self.full(found, path), origin) for found in loose)

    def body(self, path: str, unit: str) -> Body:
        if (path, unit) not in self.bodies:
            module = self.module(path)
            self.bodies[path, unit] = body(module.functions[unit], module.imported)
        return self.bodies[path, unit]

    def use(self, path: str, given: dict[str, set[str]]) -> None:
        """Follow the words a file uses, each set under the file its names belong to."""
        module = self.module(path)
        own = set[str]().union(*(found for origin, found in given.items() if origin == path or module.starred))
        away: defaultdict[str, list[str]] = defaultdict(list)
        for origin, names in given.items():
            for word in names if origin != path else ():
                away[word].append(origin)
        if module.starred:
            self.follow(path, own - ANY_NAME)

        def uses(found: Statement | Function, unit: str = "") -> bool:
            if not own.isdisjoint(found.words):
                return True
            if found.words.isdisjoint(away):
                return False
            reach = self.body(path, unit).reach if isinstance(found, Function) else found.body.reach
            return any(
                self.stands(word, base, path, origin, unit) for word, base in reach for origin in away.get(word, ())
            )

        own.update(*(found.binds for found in module.statements if found.imports and uses(found)))
        statements = [found for found in module.statements if uses(found)]
        self.used(path, statements, {name for name, found in module.functions.items() if uses(found, name)})

    def used(self, path: str, statements: list[Statement], functions: set[str]) -> None:
        """Note the functions of a file that use a followed name, and follow what its statements bind."""
        self.units.update(f"{path}::{name}" for name in functions)
        if path.startswith("tests/"):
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
        listed = changed_methods(old, new)
        gained = gained_methods(old, new)
        for name, methods in listed.items():
            if methods and self.shared(path, name, methods):
                self.follow(path, {name})
            else:
                self.methods |= methods - gained.get(name, set())
                self.gained |= methods & gained.get(name, set())
        bodies = dep_manifest.changed_units(old, new) - listed.keys() if old is not None else set[str]()
        self.follow(path, {unit.split(".")[0] for unit in bodies if f"{path}::{unit}" in self.loading})

    def shared(self, path: str, name: str, methods: set[str]) -> bool:
        """Whether a class stands beside another base that can hold one of its methods too."""
        beside = [bases for bases in self.derived if name in bases]
        elsewhere = any(self.defined[method] - {path} for method in methods)
        return any(elsewhere or any(base not in self.defined for base in bases) for bases in beside)

    def reached(self, methods: set[str]) -> None:
        """Follow the code that names one of the methods, puts its name together or walks the members of an object."""
        named = set[str]().union(*(self.named[method] for method in methods))
        looking = {
            path
            for path, text in self.tree.items()
            if _says(text, WALKERS) and WALKS.search(text) or _says(text, BUILDERS) and BUILT.search(text)
        }
        near = [path for path in self.tree if path in named or path in looking]
        self.reading.expect(near)
        for path in near:
            module, looks = self.module(path), path in looking
            statements = [
                found for found in module.statements if self.tells(module, found.text, found.words, methods, looks)
            ]
            functions = {
                name
                for name, found in module.functions.items()
                if (looks or not methods.isdisjoint(found.words))
                and any(
                    self.tells(module, part, found.words if len(found.texts) == 1 else words(part), methods, looks)
                    for part in found.texts
                )
            }
            self.used(path, statements, functions)

    def gained_reached(self) -> None:
        named = set[str]().union(*(self.named[method] for method in self.gained))
        for path, text in self.tree.items():
            if (
                path not in named
                and not WALKS.search(text)
                and not BUILT.search(text)
                and not SHAPE.search(text)
                and not re.search(
                    r"\b(?:getattr|hasattr|getattr_static|getmembers|getmembers_static|signature|suppress|raises)\b",
                    text,
                )
            ):
                continue
            module = self.module(path)
            context = _module_context(module, text)
            aliases = {
                alias
                for alias, origin in context[0]
                if origin.rsplit(".", 1)[-1]
                in {
                    "getattr",
                    "hasattr",
                    "getattr_static",
                    "getmembers",
                    "getmembers_static",
                    "signature",
                    "vars",
                    "dir",
                    "attrgetter",
                    "methodcaller",
                }
            }
            statements = [
                found
                for found in module.statements
                if not found.imports
                and (
                    not self.gained.isdisjoint(found.words)
                    or not aliases.isdisjoint(found.words)
                    or WALKS.search(found.text)
                    or BUILT.search(found.text)
                    or SHAPE.search(found.text)
                )
                and (
                    self.observes(module, found.text, self.gained, text, context)
                    or self.accesses(found.text, self.gained, text, context)
                )
            ]
            self.used(path, statements, set())
            for name, found in module.functions.items():
                if (
                    self.gained.isdisjoint(found.words)
                    and aliases.isdisjoint(found.words)
                    and not any(WALKS.search(part) or BUILT.search(part) or SHAPE.search(part) for part in found.texts)
                ):
                    continue
                if aliases.isdisjoint(found.words) and not any(
                    self.tells(
                        module,
                        part,
                        found.words if len(found.texts) == 1 else words(part),
                        self.gained,
                        bool(WALKS.search(part) or BUILT.search(part)),
                    )
                    or SHAPE.search(part)
                    for part in found.texts
                ):
                    continue
                unit = f"{path}::{name}"
                if any(self.observes(module, part, self.gained, text, context) for part in found.texts):
                    self.inspections.add(unit)
                if any(self.accesses(part, self.gained, text, context) for part in found.texts):
                    self.lookups.add(unit)
                if any(method_facts(part, text, context)[3] for part in found.texts):
                    self.metadata.add(unit)
                if unit in self.loading and (unit in self.lookups or unit in self.inspections):
                    self.used(path, [], {name})

    @staticmethod
    def accesses(text: str, methods: set[str], source: str = "", context: MethodContext | None = None) -> bool:
        reads, _, _, _ = method_facts(text, source, context)
        return "*" in reads or not methods.isdisjoint(reads)

    @staticmethod
    def observes(
        module: Module, text: str, methods: set[str], source: str = "", context: MethodContext | None = None
    ) -> bool:
        _, asks, _, _ = method_facts(text, source, context)
        if "*" in asks or not methods.isdisjoint(asks):
            return True
        if WALKS.search(text):
            return Names.tells(module, text, words(text), set(), True)
        return False

    @staticmethod
    def tells(module: Module, text: str, said: frozenset[str], methods: set[str], looks: bool) -> bool:
        """Whether a text can tell that a class has one of the methods, by a word it said or, in a file that looks at
        members, by a walk. A walk of what the file imports from outside the tree tells nothing."""
        if not methods.isdisjoint(said) and not methods.isdisjoint(looked_up(text)):
            return True
        for walk in WALKS.finditer(text) if looks else ():
            held = module.imported.get(walk[1] or walk[2] or "") or TREES[0]
            if held.startswith(".") or held.split(".")[0] in TREES:
                return True
        if not looks or not BUILT.search(text):
            return False
        try:
            parts = _put_together(text)
        except SyntaxError:
            return True
        return any(part in method for part in parts for method in methods)

    def spread(self) -> None:
        if self.gained:
            self.gained_reached()
        if self.methods:
            self.reached(self.methods)
        while self.pending and TOP not in self.tests:
            pending, self.pending = self.pending, defaultdict(set)
            wanted: defaultdict[str, dict[str, set[str]]] = defaultdict(dict)
            for path, names in pending.items():
                for user, used in self.users(path, names).items():
                    wanted[user][path] = used
            self.reading.expect(wanted)
            for user, given in wanted.items():
                self.use(user, given)


def method_readers(manifest: dict[str, Any], names: Names) -> set[str]:
    if not names.gained:
        return set()

    @cache
    def context(path: str) -> MethodContext:
        return _module_context(names.module(path), names.tree[path])

    @cache
    def flags(unit: str) -> tuple[bool, bool, bool, bool]:
        path, _, name = unit.partition("::")
        if path not in names.tree:
            return False, False, False, False
        module = names.module(path)
        if name == dep_manifest.MODULE:
            texts = tuple(found.text for found in module.statements if not found.imports)
        else:
            while name not in module.functions and "." in name:
                name = name.rsplit(".", 1)[0]
            found = module.functions.get(name)
            texts = found.texts if found else ()
        reached = f"{path}::{name}"
        caught = name.rsplit(".", 1)[-1] in {"__exit__", "__aexit__"} or any(
            re.search(r"\b(?:except|raises|suppress|with|assertRaises|assertRaisesRegex|assert_raises)\b", text)
            and method_facts(text, names.tree[path], context(path))[2]
            for text in texts
        )
        return reached in names.lookups, reached in names.inspections, caught, reached in names.metadata

    indexed = [flags(unit) for unit in manifest["units"]]
    affected: set[str] = set()
    for test, found in manifest["tests"].items():
        path, _, name = test.split("|", 1)[0].partition("::")
        own = flags(f"{path}::{name.split('[', 1)[0].replace('::', '.')}")
        ran = [indexed[int(index)] for index in found["units"]]
        lookup = own[0] or any(value[0] for value in ran)
        inspection = own[1] or any(value[1] for value in ran)
        caught = own[2] or any(value[2] for value in ran)
        metadata = own[3] or any(value[3] for value in ran)
        if inspection or lookup and (caught or metadata):
            affected.add(test)
    return affected


def readers(
    manifest: dict[str, Any],
    changed: list[tuple[str, str | None, str | None]],
    tree: dict[str, str],
    reading: Reading | None = None,
) -> set[str]:
    """Return the tests that name a changed module level name directly or through what they run, or every test when a
    file on the way does not parse. A reading given serves several calls and is closed by its owner."""
    tests: dict[str, dict[str, Any]] = manifest["tests"]
    units: list[str] = manifest["units"]
    names = Names(tree, set(manifest.get("loading", units)), reading)
    try:
        for path, old, new in changed:
            if path.endswith(".py") and path.startswith(dep_manifest.MEASURED):
                names.change(path, old, new)
        names.spread()
        extra = method_readers(manifest, names)
    except SyntaxError:
        return set(tests)
    finally:
        if reading is None:
            names.reading.close()
    used = {index for index, unit in enumerate(units) if unit in names.units}
    folders = tuple(path.removesuffix("conftest.py") for path in names.tests if path.endswith("/conftest.py"))
    return {
        test
        for test, found in tests.items()
        if test in extra
        or test.split("::", 1)[0] in names.tests
        or test.startswith(folders)
        or not used.isdisjoint(found["units"])
    }


def readers_at(
    manifest: dict[str, Any],
    changed: list[tuple[str, str | None, str | None]],
    repo: Path,
    revision: str,
    reading: Reading | None = None,
) -> set[str]:
    """Return readers over the tree of a revision, which is read only when the change holds code to follow, unless its
    reading was begun before."""
    if not any(path.endswith(".py") and path.startswith(dep_manifest.MEASURED) for path, _, _ in changed):
        return set()
    return readers(manifest, changed, reading.tree if reading else sources(repo, revision), reading)

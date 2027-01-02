"""Tell whether a file reads a name of a module that a landing changed."""

import ast
from collections.abc import Collection, Iterator

from scripts import type_gate

PATCHERS = frozenset({"setattr", "delattr", "object"})
UNKNOWN = frozenset({"*", "__getattr__"})


def reads(reader: str, source: str, changed: str, before: str, after: str, landed: Collection[str]) -> bool:
    """Whether a file can read a name of a module whose type the landing changed, directly or through other names of
    that module. A file whose reads cannot be told does. landed holds every module the landing changed."""
    taken = _taken(reader, source, type_gate.module_name(changed))
    moved = _moved(changed, before, after, landed)
    return not taken or bool(UNKNOWN & (taken | moved)) or bool(taken & moved)


def _taken(reader: str, source: str, module: str) -> set[str]:
    """The names of the module a file reads, with a star when it can read any."""
    nodes = list(ast.walk(ast.parse(source)))
    taken, whole = _drawn(reader, nodes, module)
    told: set[ast.AST] = set()
    for node in nodes:
        match node:
            case ast.Attribute(value=ast.Name(id=name) as owner, attr=read) if name in whole:
                told.add(owner)
                taken.add(read)
            case ast.Call(
                func=ast.Attribute(attr=called) | ast.Name(id=called),
                args=[ast.Name(id=name) as owner, ast.Constant(value=str(read)), *_],
            ) if name in whole and called in PATCHERS:
                told.add(owner)
                taken.add(read)
            case _:
                pass
    if any(isinstance(node, ast.Name) and node.id in whole and node not in told for node in nodes):
        taken.add("*")
    return taken


def _drawn(reader: str, nodes: list[ast.AST], module: str) -> tuple[set[str], set[str]]:
    """The names the imports of a file take of the module, and the names they give the module itself."""
    taken: set[str] = set()
    whole: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == module and (alias.asname or "." not in module):
                    whole.add(alias.asname or module)
                elif f"{alias.name}.".startswith(f"{module}."):
                    taken.add("*")
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                one = ast.ImportFrom(module=node.module, names=[alias], level=node.level)
                named = type_gate.imported(reader, ast.unparse(one).encode())
                if f"{module}.{alias.name}" in named:
                    taken.add(alias.name)
                elif module in named and not any(name.startswith(f"{module}.") for name in named):
                    whole.add(alias.asname or alias.name)
    return taken, whole


def _moved(path: str, before: str, after: str, landed: Collection[str]) -> set[str]:
    """The names of a module whose statements differ, or read such a name or another landed module."""
    old, new = _bindings(before), _bindings(after)
    moved = {
        name
        for name in old.keys() | new.keys()
        if [ast.dump(part) for part in old.get(name, [])] != [ast.dump(part) for part in new.get(name, [])]
        or any(_draws(path, part, landed) for part in new.get(name, []))
    }
    used = {name: {word for part in parts for word in _words(part)} for name, parts in new.items()}
    while more := {name for name, words in used.items() if name not in moved and words & moved}:
        moved |= more
    return moved


def _bindings(source: str) -> dict[str, list[ast.stmt]]:
    """The top level statements that bind each name. A function that declares what it returns counts without its body."""
    bound: dict[str, list[ast.stmt]] = {}
    for part in ast.parse(source).body:
        if (
            isinstance(part, ast.FunctionDef)
            and part.returns
            and not any(isinstance(node, ast.Global) for node in ast.walk(part))
        ):
            part.body = []
        for name in set(_binds(part)):
            bound.setdefault(name, []).append(part)
    return bound


def _binds(part: ast.stmt) -> Iterator[str]:
    for node in ast.walk(part):
        match node:
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) | ast.ClassDef(name=name):
                yield name
            case ast.alias(name=name, asname=renamed):
                yield renamed or name.split(".")[0]
            case ast.Name(id=name, ctx=ast.Store()):
                yield name
            case ast.Global(names=names):
                yield from names
            case _:
                pass


def _draws(path: str, part: ast.stmt, landed: Collection[str]) -> bool:
    """Whether a statement imports from another module the landing changed."""
    return isinstance(part, ast.Import | ast.ImportFrom) and not type_gate.imported(
        path, ast.unparse(part).encode()
    ).isdisjoint(landed)


def _words(part: ast.stmt) -> Iterator[str]:
    """The names a statement reads, those in quoted annotations included."""
    for node in ast.walk(part):
        if isinstance(node, ast.Name):
            yield node.id
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield from node.value.replace("[", " ").replace("]", " ").replace(",", " ").replace(".", " ").split()

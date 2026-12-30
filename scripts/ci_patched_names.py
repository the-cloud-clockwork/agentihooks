"""Refuse a push that takes a name out of a module while a test still patches it there by its name in text.

It compares names only and runs no test. A name counts as patched when the test names the module by an import, and not
when the patch allows a missing name."""

import argparse
import ast
import os
import re
import subprocess
from collections.abc import Callable, Collection, Iterator
from functools import cache
from pathlib import Path
from types import UnionType

Imports = Callable[[str], dict[str, str]]
NESTED = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
ALLOWED = {"raising": False, "create": True}
LOOPS = ast.For | ast.AsyncFor
BRANCHES = ast.If | ast.Match | ast.Try | ast.TryStar | ast.While
OWNER = r"\(\s*(?:[^\"'(),]+(?:\([^()]*\)[^\"'(),]*)?,\s*"
ARGUMENT = OWNER + r"[\"']|[\"'][\w.]*\.)(WORDS)[\"']"
PATCH = r"(?:setattr|delattr|patch|object)" + OWNER + ")?"
JOINED = re.compile(PATCH + r"(?:f([\"'])(?P<shape>[^\"']*)\1(?=\s*[,)])|f[\"']|[\"'][^\"']*[\"']\s*\+|\w+\s*\+)")
LOOPED = re.compile(PATCH + r"\w+\s*(?:\)|,(?!\s*[\"']))")
SPLIT = (
    r"(^ *|(setattr|delattr|patch|object)\(([^\"'(),]+, *)?)"
    r"(f[\"'][A-Za-z0-9_.]*\{[A-Za-z0-9_.{}]*[\"']|[\"'][A-Za-z0-9_.]*[\"'] \+|[A-Za-z0-9_]+ \+ [\"'])"
)


def _module(name: str) -> str:
    """The dotted name of the module a file holds."""
    return name.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def _files(module: str) -> tuple[str, str]:
    path = module.replace(".", "/")
    return f"{path}.py", f"{path}/__init__.py"


def _before(base: str, module: str) -> ast.Module:
    """The module at the base, an empty one where the base does not hold it."""
    for name in _files(module):
        shown = subprocess.run(["git", "show", f"{base}:{name}"], capture_output=True)
        if not shown.returncode:
            return ast.parse(shown.stdout)
    return ast.parse("")


def _held(module: str) -> Path | None:
    """The file of the checkout, which holds HEAD, that holds the module."""
    return next((path for name in _files(module) if (path := Path(name)).is_file()), None)


def _now(module: str) -> ast.Module:
    """The module of the checkout, an empty one where it is gone."""
    path = _held(module)
    return ast.parse(path.read_bytes() if path else b"")


def _own(node: ast.AST, apart: UnionType = NESTED) -> Iterator[ast.AST]:
    """The nodes below the node, without those inside a nested function or class or another node set apart."""
    stack = [*ast.iter_child_nodes(node)]
    while stack:
        child = stack.pop()
        yield child
        if not isinstance(child, apart):
            stack.extend(ast.iter_child_nodes(child))


def _names(tree: ast.Module) -> Iterator[str]:
    """The names bound at the top level of the module."""
    for node in _own(tree):
        match node:
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) | ast.ClassDef(name=name):
                yield name
            case ast.Name(id=name, ctx=ast.Store()):
                yield name
            case ast.alias(name=name, asname=other):
                yield other or name.partition(".")[0]
            case _:
                pass


def _taken(base: str, module: str) -> set[str]:
    """The names the module had at the base and has no more. A package keeps the name of a module inside it, a module with
    a __getattr__ each name it writes as text, and one with a star import can hold any name."""
    now = _now(module)
    after = set(_names(now))
    if "*" in after:
        return set()
    if "__getattr__" in after:
        after |= {
            node.value for node in ast.walk(now) if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
    gone = set(_names(_before(base, module))) - after
    return {name for name in gone if not _held(f"{module}.{name}")}


def _dotted(node: ast.AST, known: dict[str, str]) -> str:
    """The dotted name the expression stands for by the imports in ``known``, or nothing."""
    match node:
        case ast.Name(id=name):
            return known.get(name, "")
        case ast.Attribute(value=value, attr=name):
            return f"{owner}.{name}" if (owner := _dotted(value, known)) else ""
        case ast.Call(
            func=ast.Name(id="import_module") | ast.Attribute(attr="import_module"),
            args=[ast.Constant(value=str(name)), *_],
        ):
            return name
        case _:
            return ""


def _imported(node: ast.AST, outer: dict[str, str]) -> dict[str, str]:
    """What each name in the scope of the node stands for, by its imports and those of the scopes around it."""
    known, shadowed = dict[str, str](), set[str]()
    for child in _own(node):
        match child:
            case ast.ImportFrom(module=str(module), names=names, level=0):
                known.update({name.asname or name.name: f"{module}.{name.name}" for name in names})
            case ast.Import(names=names):
                known.update({name.asname: name.name for name in names if name.asname})
                known.update({root: root for name in names if not name.asname for root in name.name.split(".")[:1]})
            case ast.Assign(targets=[target], value=value) | ast.AnnAssign(target=target, value=value):
                if isinstance(target, ast.Name) and value and (module := _dotted(value, {})):
                    known[target.id] = module
            case ast.arg(arg=name) | ast.Name(id=name, ctx=ast.Store()):
                shadowed.add(name)
            case _:
                pass
    return {name: module for name, module in outer.items() if name not in shadowed} | known


def _text(node: ast.AST, texts: dict[str, str]) -> str | None:
    """The text the expression is when each of its parts is plain text, by the loop variables in ``texts``."""
    match node:
        case ast.Constant(value=str(text)):
            return text
        case ast.Name(id=name):
            return texts.get(name)
        case ast.FormattedValue(value=value, conversion=-1, format_spec=None):
            return _text(value, texts)
        case ast.BinOp(left=left, op=ast.Add(), right=right):
            parts = [_text(left, texts), _text(right, texts)]
        case ast.JoinedStr(values=values):
            parts = [_text(value, texts) for value in values]
        case _:
            return None
    plain = [part for part in parts if part is not None]
    return "".join(plain) if len(plain) == len(parts) else None


def _branches(node: ast.AST) -> bool:
    """Whether the statement can leave out what stands in it, also one written as an expression, such as ``a and b()``."""
    if isinstance(node, ast.Expr):
        return isinstance(node.value, ast.BoolOp | ast.IfExp)
    return isinstance(node, BRANCHES)


def _rows(loop: ast.For | ast.AsyncFor, texts: dict[str, str]) -> Iterator[dict[str, str]]:
    """The plain text each name holds in the body, once for each row of a loop over a literal. A name the body stores
    again holds none, and in a loop that branches neither does a name of the loop, since a branch can leave a row out."""
    body = [node for child in loop.body for node in ast.walk(child)]
    stored = {node.id for node in body if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
    stored |= {node.arg for node in body if isinstance(node, ast.arg)}
    targets = {node.id for node in ast.walk(loop.target) if isinstance(node, ast.Name)}
    around = {name: text for name, text in texts.items() if name not in stored | targets}
    if (
        loop.orelse
        or any(_branches(node) for node in body)
        or not isinstance(loop.iter, ast.Tuple | ast.List | ast.Set)
    ):
        yield around
        return
    for row in loop.iter.elts:
        pairs = [(loop.target, row)]
        if isinstance(loop.target, ast.Tuple) and isinstance(row, ast.Tuple | ast.List):
            pairs = [*zip(loop.target.elts, row.elts, strict=True)] if len(loop.target.elts) == len(row.elts) else []
        held = {
            name.id: text
            for name, value in pairs
            if isinstance(name, ast.Name) and name.id not in stored and (text := _text(value, texts)) is not None
        }
        yield around | held


def _target(call: ast.Call, known: dict[str, str], texts: dict[str, str]) -> tuple[str, str]:
    """The dotted owner and the name the call patches by text, both empty for any other call and for a patch that allows a
    missing name."""
    for word in call.keywords:
        if word.arg in ALLOWED and isinstance(word.value, ast.Constant) and word.value.value is ALLOWED[word.arg]:
            return "", ""
    match call:
        case ast.Call(
            func=ast.Attribute(attr="setattr" | "delattr" | "patch") | ast.Name(id="patch"), args=[first, *_]
        ) if whole := _text(first, texts):
            owner, _, name = whole.rpartition(".")
            return owner, name
        case ast.Call(func=ast.Attribute(attr="setattr" | "delattr" | "object"), args=[owner, second, *_]):
            return _dotted(owner, known), _text(second, texts) or ""
        case _:
            return "", ""


def _patches(
    node: ast.AST, outer: dict[str, str], texts: dict[str, str], test: str = ""
) -> Iterator[tuple[str, str, int, str]]:
    """The owner, name, line and enclosing test of every patch by text below the node, in a loop for each of its rows."""
    known = outer if isinstance(node, LOOPS) else _imported(node, outer)
    for child in _own(node, NESTED | LOOPS):
        if isinstance(child, LOOPS):
            for row in _rows(child, texts):
                yield from _patches(child, known, row, test)
        elif isinstance(child, NESTED):
            inner = test if isinstance(child, ast.ClassDef) else test or child.name
            yield from _patches(child, known, texts, inner)
        elif isinstance(child, ast.Call):
            owner, name = _target(child, known, texts)
            if owner:
                yield owner, name, child.lineno, test


def _home(owner: str, taken: Collection[str], imports: Imports, seen: tuple[str, ...] = ()) -> str:
    """The module the owner is, also when it is reached through modules that import it, unless they import it in a circle."""
    above, _, name = owner.rpartition(".")
    if owner in taken or not above or owner in seen or _held(owner):
        return owner
    through = imports(_home(above, taken, imports, (*seen, owner))).get(name, owner)
    return _home(through, taken, imports, (*seen, owner))


def _joins(text: str, names: set[str]) -> bool:
    """Whether a patch in the text joins parts which can become one of the names, told by what an f-string writes after
    its last dot and without a look at the parts of any other join."""
    for match in JOINED.finditer(text):
        if match["shape"] is None:
            return True
        last = re.sub(r"\{[^}]*\}", "\0", match["shape"]).rpartition(".")[2]
        shape = re.compile(".*".join(re.escape(part) for part in last.split("\0")))
        if any(shape.fullmatch(name) for name in names):
            return True
    return False


def _holding(taken: dict[str, set[str]]) -> Iterator[tuple[str, ast.Module]]:
    """The tests that write a taken name as the last part of a first or as a second argument, or build the name they
    patch, each parsed. A test that writes a whole name and not the module's own name is left out unread, since a name
    such as time stands in hundreds of tests. The search runs in the C locale, which halves its time."""
    if not taken:
        return
    names = {name for gone in taken.values() for name in gone}
    words = "|".join(sorted(re.escape(name) for name in names))
    whole = f"[\"'.]({words})[\"']"
    command = ["git", "grep", "-l", "-z", "-E", "-e", whole, "-e", SPLIT, "--", "tests/*.py"]
    argument, quoted = re.compile(ARGUMENT.replace("WORDS", words)), re.compile(whole)
    owners = [(*module.rpartition("."), gone) for module, gone in taken.items()]
    plain = {**os.environ, "LC_ALL": "C"}
    for test in subprocess.run(command, capture_output=True, text=True, env=plain).stdout.split("\0")[:-1]:
        text = Path(test).read_text()
        joined = _joins(text, names)
        found = {match[1] for match in quoted.finditer(text)} if LOOPED.search(text) else set(argument.findall(text))
        if any(
            last in text and (joined or found & gone and (f".{last}" in text or package in text))
            for package, _, last, gone in owners
        ):
            yield test, ast.parse(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("names", nargs="+")
    args = parser.parse_args(argv)
    modules = sorted({_module(name) for name in args.names})
    taken = {module: gone for module in modules if (gone := _taken(args.base, module))}
    names = {name for gone in taken.values() for name in gone}

    @cache
    def imports(module: str) -> dict[str, str]:
        return _imported(_now(module), {})

    errors = set[str]()
    for test, tree in _holding(taken):
        for owner, name, line, inside in _patches(tree, {}, {}):
            if name in names and name in taken.get(home := _home(owner, taken, imports), ()):
                errors.add(f"{test}:{line} {inside} patches {name} of {home}")
    print(f"patched names: {len(errors)} errors in {len(modules)} changed modules")
    for error in sorted(errors):
        print(f"::error::{error}, which this push takes away; patch a name the module has now")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

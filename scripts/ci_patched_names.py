"""Refuse a push that takes a name out of a module while a test still patches it there by its name in text.

It compares names only and runs no test. A name counts as patched when the test names the module by an import, and not
when the patch allows a missing name."""

import argparse
import ast
import re
import subprocess
from collections.abc import Callable, Collection, Iterator
from functools import cache
from pathlib import Path

Imports = Callable[[str], dict[str, str]]
NESTED = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
ALLOWED = {"raising": False, "create": True}
ARGUMENT = r"\(\s*(?:[^\"'(),]+(?:\([^()]*\)[^\"'(),]*)?,\s*[\"']|[\"'][\w.]*\.)(WORDS)[\"']"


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


def _own(node: ast.AST) -> Iterator[ast.AST]:
    """The nodes below the node, without those inside a nested function or class."""
    stack = [*ast.iter_child_nodes(node)]
    while stack:
        child = stack.pop()
        yield child
        if not isinstance(child, NESTED):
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


def _target(call: ast.Call, known: dict[str, str]) -> tuple[str, str]:
    """The dotted owner and the name the call patches by text, both empty for any other call and for a patch that allows a
    missing name."""
    for word in call.keywords:
        if word.arg in ALLOWED and isinstance(word.value, ast.Constant) and word.value.value is ALLOWED[word.arg]:
            return "", ""
    match call:
        case ast.Call(
            func=ast.Attribute(attr="setattr" | "delattr" | "patch") | ast.Name(id="patch"),
            args=[ast.Constant(value=str(whole)), *_],
        ):
            owner, _, name = whole.rpartition(".")
            return owner, name
        case ast.Call(
            func=ast.Attribute(attr="setattr" | "delattr" | "object"), args=[owner, ast.Constant(value=str(name)), *_]
        ):
            return _dotted(owner, known), name
        case _:
            return "", ""


def _patches(node: ast.AST, outer: dict[str, str], test: str = "") -> Iterator[tuple[str, str, int, str]]:
    """The owner, name, line and enclosing test of every patch by text below the node."""
    known = _imported(node, outer)
    for child in _own(node):
        if isinstance(child, NESTED):
            inner = test if isinstance(child, ast.ClassDef) else test or child.name
            yield from _patches(child, known, inner)
        elif isinstance(child, ast.Call):
            owner, name = _target(child, known)
            if owner:
                yield owner, name, child.lineno, test


def _home(owner: str, taken: Collection[str], imports: Imports, seen: tuple[str, ...] = ()) -> str:
    """The module the owner is, also when it is reached through modules that import it, unless they import it in a circle."""
    above, _, name = owner.rpartition(".")
    if owner in taken or not above or owner in seen or _held(owner):
        return owner
    through = imports(_home(above, taken, imports, (*seen, owner))).get(name, owner)
    return _home(through, taken, imports, (*seen, owner))


def _holding(taken: dict[str, set[str]]) -> Iterator[tuple[str, ast.Module]]:
    """The tests that write a taken name as the last part of a first or as a second argument, each parsed. A test that
    does not write the module's own name is left out unread, since a name such as time stands in hundreds of tests."""
    if not taken:
        return
    words = "|".join(sorted({re.escape(name) for gone in taken.values() for name in gone}))
    command = ["git", "grep", "-l", "-z", "-E", f"[\"'.]({words})[\"']", "--", "tests/*.py"]
    argument = re.compile(ARGUMENT.replace("WORDS", words))
    owners = [(*module.rpartition("."), gone) for module, gone in taken.items()]
    for test in subprocess.run(command, capture_output=True, text=True).stdout.split("\0")[:-1]:
        text = Path(test).read_text()
        found = set(argument.findall(text))
        if any(
            found & gone and (f".{last}" in text or package in text and last in text)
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

    errors: list[str] = []
    for test, tree in _holding(taken):
        for owner, name, line, inside in _patches(tree, {}):
            if name in names and name in taken.get(home := _home(owner, taken, imports), ()):
                errors.append(f"{test}:{line} {inside} patches {name} of {home}")
    print(f"patched names: {len(errors)} errors in {len(modules)} changed modules")
    for error in sorted(errors):
        print(f"::error::{error}, which this push takes away; patch a name the module has now")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

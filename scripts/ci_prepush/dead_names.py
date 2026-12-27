"""Refuse a push that removes a function or class the list of allowed dead code still counts.

The list holds a count per file and no names, so a removed name counts as listed when its file has an entry and nothing
the list grades used it. It reads names only and measures nothing; the measurement stays with scripts/dead_code.py."""

import argparse
import ast
import json
import re
import subprocess
from collections.abc import Iterator

from scripts.ci_prepush import DEAD_NAMES_LIST

GRADED = ("hooks/*.py", "scripts/*.py")
WRITE = "uv run --no-project --with vulture==2.14 python -m scripts.dead_code --write"


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def _source(revision: str, name: str) -> ast.Module:
    """The parsed file at the revision, an empty module where the revision does not hold it."""
    shown = subprocess.run(["git", "show", f"{revision}:{name}"], capture_output=True)
    return ast.parse(shown.stdout if shown.returncode == 0 else b"")


def _defined(node: ast.AST, inherits: bool = False) -> Iterator[str]:
    """The functions and classes below the node, without dunder names and the methods of a class with a base, which the
    measurement can hold for used though no line names them."""
    for child in ast.iter_child_nodes(node):
        named = isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        if named and not inherits and not re.fullmatch("__.*__", child.name):
            yield child.name
        yield from _defined(child, isinstance(child, ast.ClassDef) and bool(child.bases))


def _used(tree: ast.Module) -> Iterator[str]:
    """The names a file uses, as the measurement counts a use."""
    for node in ast.walk(tree):
        match node:
            case ast.Name(id=name, ctx=ast.Load() | ast.Del()) | ast.Attribute(attr=name, ctx=ast.Load()):
                yield name
            case ast.alias(name=name, asname=str()):
                yield name
            case ast.Call(func=ast.Name(id="getattr" | "hasattr"), args=[_, ast.Constant(value=str(name)), *_]):
                yield name
            case ast.Assign(targets=[ast.Name(id="__all__")], value=ast.List(elts=names) | ast.Tuple(elts=names)):
                yield from (item.value for item in names if isinstance(item, ast.Constant))
            case _:
                pass


def _unused(revision: str, names: set[str]) -> set[str]:
    """The names no graded file of the revision uses. It parses only files that hold a name still unused so far."""
    if not names:
        return names
    words = [part for name in sorted(names) for part in ("-e", name)]
    found = subprocess.run(
        ["git", "grep", "-o", "-z", "-w", "-F", *words, revision, "--", *GRADED], capture_output=True, text=True
    )
    held: dict[str, set[str]] = {}
    for line in found.stdout.splitlines():
        path, _, name = line.partition("\0")
        held.setdefault(path.removeprefix(f"{revision}:"), set()).add(name)
    left = set(names)
    for path, holding in held.items():
        if holding & left:
            left -= set(_used(_source(revision, path)))
    return left


def _written(base: str) -> str:
    """The last commit since the base that changed the list, or the base."""
    return _git("log", "-1", "--format=%H", f"{base}..HEAD", "--", DEAD_NAMES_LIST).strip() or base


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("names", nargs="+")
    args = parser.parse_args(argv)
    since = _written(args.base)
    recorded = json.loads(_git("show", f"{since}:{DEAD_NAMES_LIST}"))
    before = {name: set(_defined(_source(since, name))) for name in args.names if name in recorded}
    after = {name: set(_defined(_source("HEAD", name))) for name in before}
    gone = _unused(since, {word for name in before for word in before[name] - after[name]})
    new = _unused("HEAD", {word for name in before for word in after[name] - before[name]}) if gone else set[str]()
    errors: list[str] = []
    for name in before:
        lost, gained = (before[name] - after[name]) & gone, (after[name] - before[name]) & new
        if len(lost) > len(gained):
            errors.append(f"{name} no longer defines {', '.join(sorted(lost))}, which {DEAD_NAMES_LIST} still counts")
    print(f"dead code list: {len(errors)} errors in {len(args.names)} listed files")
    for error in errors:
        print(f"::error::{error}; write the list anew and commit it: {WRITE}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

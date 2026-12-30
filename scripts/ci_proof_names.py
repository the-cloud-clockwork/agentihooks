"""Refuse a focused proof that names a test its file does not define, before any test of the proof starts."""

import ast
import os
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path


def _bound(node: ast.AST) -> Iterator[tuple[str, ast.AST]]:
    """Every name bound below a node with what binds it, without entering a function or a class."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            yield child.name, child
            continue
        if isinstance(child, ast.Import | ast.ImportFrom):
            yield from ((alias.asname or alias.name, child) for alias in child.names)
        elif isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
            yield child.id, child
        yield from _bound(child)


def _may_hold(scope: ast.AST, parts: Sequence[str]) -> bool:
    """Whether pytest may collect the named test in this scope; a name the source cannot rule out counts as held."""
    name, *rest = parts
    for found, node in _bound(scope):
        if found == "*":
            return True
        if found != name:
            continue
        if isinstance(node, ast.ClassDef):
            inherits = bool(node.bases or node.keywords)
            if inherits or name.startswith("Test") and (not rest or _may_hold(node, rest)):
                return True
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if not rest and name.startswith("test"):
                return True
        else:
            return True
    return False


def _tree(file: Path) -> ast.Module:
    """The parsed file; an absent file holds no name, and one whose names cannot be read may hold any."""
    if not file.is_file():
        return ast.Module([], [])
    source = file.read_text()
    unreadable = ast.parse("from unreadable import *")
    try:
        return unreadable if "globals()" in source else ast.parse(source)
    except SyntaxError:
        return unreadable


def missing(requested: Sequence[str]) -> list[str]:
    """The requested node ids whose file does not define the named test."""
    named = [path for path in requested if "::" in path]
    trees = {file: _tree(Path(file)) for file in {path.partition("::")[0] for path in named}}
    gone: list[str] = []
    for path in named:
        file, _, node = path.partition("::")
        if not _may_hold(trees[file], node.partition("[")[0].split("::")):
            gone.append(path)
    return gone


def main() -> int:
    requested = os.environ["TEST_PATHS"].split()
    skip = os.environ.get("EXISTING_ONLY") == "true"
    gone = missing(requested)
    for path in gone:
        print(f"::{'warning' if skip else 'error'}::Test {path} does not exist.")
    if not gone or not skip:
        return 1 if gone else 0
    kept = [path for path in requested if path not in gone]
    if not kept:
        print("::error::No requested tests exist.")
        return 1
    with Path(os.environ["GITHUB_ENV"]).open("a") as output:
        output.write(f"TEST_PATHS={' '.join(kept)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Refuse a touched test file that loads the Redis client when it is imported, by the rule tests/test_suite_speed.py holds.

The store double and the Redis fake both load the client. The check reads the syntax of the named files and runs none."""

import argparse
import ast
from collections.abc import Iterator
from pathlib import Path

DOUBLES = ("tests.store_double", "fakeredis")
TYPE_ONLY = ("TYPE_CHECKING", "typing.TYPE_CHECKING")


def _at_import(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Every statement that runs when the module is imported: function bodies and type only branches do not."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        yield node
        if isinstance(node, ast.If) and ast.unparse(node.test) in TYPE_ONLY:
            yield from _at_import(node.orelse)
            continue
        for field in ("body", "orelse", "finalbody"):
            yield from _at_import(getattr(node, field, []))
        for handler in getattr(node, "handlers", []):
            yield from _at_import(handler.body)


def _imported(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.module and not node.level:
        return [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
    return []


def loads(text: str) -> list[int]:
    """The lines of the imports of a double that run when the module is imported."""
    return [
        node.lineno
        for node in _at_import(ast.parse(text).body)
        if any(name == double or name.startswith(f"{double}.") for name in _imported(node) for double in DOUBLES)
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("names", nargs="+")
    names = parser.parse_args(argv).names
    errors = [f"{name}:{line}" for name in names for line in loads(Path(name).read_text(encoding="utf-8"))]
    print(f"store double imports: {len(errors)} errors in {len(names)} touched test files")
    for error in errors:
        print(
            f"::error::{error} loads redis when the module is imported; import the double inside the function using it"
        )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Live check that the installed test planner asks each statement of a file for its parts once while it reads it."""

import ast
from collections.abc import Iterator
from unittest.mock import patch

from scripts import dep_names

STATEMENTS = 10
MADE = """import pytest
from scripts import limits

HELD = [limits]


@pytest.fixture
def made():
    kept = limits
    return kept


class Holder:
    size: int = 3

    def method(self, given=limits):
        self.kept = given
"""


def holds() -> bool:
    asked: list[ast.AST] = []
    listed = ast.iter_child_nodes

    def children(node: ast.AST) -> Iterator[ast.AST]:
        asked.append(node)
        return listed(node)

    dep_names.read.cache_clear()
    with patch.object(ast, "iter_child_nodes", children):
        dep_names.read(MADE)
    statements = [id(node) for node in asked if isinstance(node, ast.stmt)]
    return len(statements) == len(set(statements)) == STATEMENTS

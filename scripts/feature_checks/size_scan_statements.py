import ast
from collections.abc import Iterator
from unittest.mock import patch


def holds() -> bool:
    from scripts import size_limits

    real = ast.iter_child_nodes
    visited: list[ast.AST] = []

    def children(node: ast.AST) -> Iterator[ast.AST]:
        visited.append(node)
        return real(node)

    source = """@decorator(lambda: 0)
def outer(value: int = 1) -> None:
    if value:
        async def nested():
            return sum(x * x for x in range(value))
    class Nested:
        def method(self):
            return {key: key + 1 for key in range(value)}
"""
    with patch.object(ast, "iter_child_nodes", children):
        found = size_limits.functions(source)
    return (
        found == {2: ("outer", 7), 4: ("outer.nested", 2), 7: ("outer.Nested.method", 2)}
        and any(isinstance(node, ast.If) for node in visited)
        and any(isinstance(node, ast.AsyncFunctionDef) for node in visited)
        and any(isinstance(node, ast.ClassDef) for node in visited)
        and not any(isinstance(node, ast.expr) for node in visited)
    )

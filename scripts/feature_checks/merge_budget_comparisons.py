"""Live check that the installed merge budget check compares no seconds for equality, the finding S1244 of Sonar."""

import ast
from pathlib import Path


def _seconds(node: ast.expr) -> bool:
    """Whether the operand is a fraction written out or a budget the tick measured."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, float)
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "live_budget"


def close() -> bool:
    """Whether the check still judges the live budget and none of its equality tests has seconds on a side."""
    from scripts.feature_checks import merge_pass_budget

    nodes = list(ast.walk(ast.parse(Path(merge_pass_budget.__file__).read_text())))
    equal = [
        operand
        for node in nodes
        if isinstance(node, ast.Compare) and any(isinstance(sign, ast.Eq | ast.NotEq) for sign in node.ops)
        for operand in (node.left, *node.comparators)
    ]
    return any(isinstance(node, ast.expr) and _seconds(node) for node in nodes) and not any(map(_seconds, equal))

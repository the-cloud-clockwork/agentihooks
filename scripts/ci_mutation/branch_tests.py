import ast
import subprocess
from pathlib import Path

from scripts.ci_mutation.scope import blob, is_test_file


def test_units(source: bytes | None) -> dict[str, str]:
    """Map each collectable test function in a test module to the text of its syntax tree."""
    found: dict[str, str] = {}
    if source is None:
        return found

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef) and child.name.startswith("Test"):
                visit(child, f"{prefix}{child.name}::")
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) and child.name.startswith("test"):
                found[prefix + child.name] = ast.dump(child)

    visit(ast.parse(source), "")
    return found


def branch_tests(root: Path, base: str, head: str) -> tuple[str, ...]:
    """Name every test function the branch adds or changes since it left base, as pytest node ids."""
    fork = subprocess.check_output(["git", "merge-base", base, head], cwd=root).decode().strip()
    command = ["git", "diff", "--name-only", "--no-renames", "-z", fork, head, "--", "tests"]
    found: set[str] = set()
    for name in subprocess.check_output(command, cwd=root).decode().split("\0"):
        if not is_test_file(name):
            continue
        before = test_units(blob(root, fork, name))
        found.update(
            f"{name}::{unit}" for unit, tree in test_units(blob(root, head, name)).items() if before.get(unit) != tree
        )
    return tuple(sorted(found))

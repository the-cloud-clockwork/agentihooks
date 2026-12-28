import argparse
import ast
import os
from collections.abc import Iterator
from pathlib import Path

from scripts.ci_mutation.scope import discover_changes, select_tests


def imported_paths(root: Path, path: Path, nodes: list[ast.AST]) -> list[Path]:
    modules = []
    for node in nodes:
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = list(path.parent.relative_to(root).parts)
            if node.level:
                prefix = prefix[: len(prefix) - node.level + 1]
            else:
                prefix = []
            module = ".".join([*prefix, node.module or ""]).strip(".")
            modules.extend([module, *(f"{module}.{alias.name}" for alias in node.names)])
    paths = []
    for module in modules:
        target = root.joinpath(*module.split("."))
        paths.extend(
            candidate
            for candidate in (target.with_suffix(".py"), target / "__init__.py")
            if candidate.is_relative_to(root / "tests") and candidate.is_file()
        )
    return paths


def reached_nodes(root: Path, tests: list[str]) -> Iterator[ast.AST]:
    pending = [root / test for test in tests]
    for test in tests:
        parent = (root / test).parent
        while parent != root:
            pending.extend(path for path in (parent / "conftest.py", parent / "__init__.py") if path.is_file())
            parent = parent.parent
    seen = set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        nodes = list(ast.walk(ast.parse(path.read_text())))
        yield from nodes
        pending.extend(imported_paths(root, path, nodes))


def drives_browser(node: ast.AST) -> bool:
    if isinstance(node, ast.Import):
        return any(alias.name.split(".")[0] == "playwright" for alias in node.names)
    if isinstance(node, ast.ImportFrom):
        return (node.module or "").split(".")[0] == "playwright"
    if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
        return isinstance(node.args[0].value, str) and node.args[0].value.split(".")[0] == "playwright"
    return False


def runs_docker(node: ast.AST) -> bool:
    return (
        isinstance(node, (ast.List, ast.Tuple))
        and bool(node.elts)
        and isinstance(node.elts[0], ast.Constant)
        and node.elts[0].value == "docker"
    )


def needs_browser(root: Path, tests: list[str]) -> bool:
    return any(drives_browser(node) for node in reached_nodes(root, tests))


def has_docker_mark(node: ast.AST) -> bool:
    if isinstance(node, ast.Module):
        marks = [
            child.value
            for child in node.body
            if isinstance(child, (ast.Assign, ast.AnnAssign))
            and child.value is not None
            and any(
                isinstance(target, ast.Name) and target.id == "pytestmark"
                for target in (child.targets if isinstance(child, ast.Assign) else [child.target])
            )
        ]
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        marks = node.decorator_list
    else:
        return False
    return any(
        isinstance(mark, ast.Attribute)
        and mark.attr == "docker"
        and isinstance(mark.value, ast.Attribute)
        and mark.value.attr == "mark"
        for expression in marks
        for mark in ast.walk(expression)
    )


def needs_docker(root: Path, tests: list[str]) -> bool:
    return any(runs_docker(node) or has_docker_mark(node) for node in reached_nodes(root, tests))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="origin/dev")
    parser.add_argument("--bases")
    args = parser.parse_args()
    root = Path.cwd()
    changes = discover_changes(root, args.bases.split(",") if args.bases is not None else args.base, "HEAD")
    tests = sorted({test for path in changes for test in select_tests(root, Path(path))})
    browser = str(needs_browser(root, tests)).lower()
    print(f"Selected mutation tests: {len(tests)}\nBrowser required: {browser}")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a") as stream:
            stream.write(f"browser={browser}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

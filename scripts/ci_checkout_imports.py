"""Names the files the branch lane grader imports that the sparse checkout of its job leaves out."""

import ast
from importlib.util import resolve_name
from pathlib import Path
from typing import Any

import yaml

WORKFLOW = Path(".github/workflows/branch-lanes.yml")
GRADER = "scripts.ci_branch_lanes"
OUTSIDE_ACTIONS = Path("scripts/gh_audit.py")


def _files(root: Path, module: str) -> set[Path]:
    parts = module.split(".")
    paths = [Path(*parts[:depth]) for depth in range(1, len(parts) + 1)]
    candidates = {form for path in paths for form in (path / "__init__.py", path.with_suffix(".py"))}
    return {path for path in candidates - {OUTSIDE_ACTIONS} if (root / path).is_file()}


def _modules(root: Path, path: Path) -> set[str]:
    package = ".".join(path.parent.parts)
    found: set[str] = set()
    for node in ast.walk(ast.parse((root / path).read_text())):
        if isinstance(node, ast.Import):
            found |= {name.name for name in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            found |= {f"{base}.{name.name}" for name in node.names}
    return found


def imported(root: Path) -> set[Path]:
    """Every repository file the grader loads, following its imports inside functions too."""
    pending = _files(root, GRADER)
    seen: set[Path] = set()
    while pending:
        path = pending.pop()
        seen.add(path)
        for module in _modules(root, path):
            pending |= _files(root, module) - seen
    return seen


def absent(root: Path) -> list[str]:
    """The files the grader imports that no entry of its job's checkout list holds."""
    workflow: dict[str, Any] = yaml.safe_load((root / WORKFLOW).read_text())
    listed = workflow["jobs"]["grade"]["steps"][0]["with"]["sparse-checkout"].split()
    return sorted(
        name
        for name in (f"/{path.as_posix()}" for path in imported(root))
        if not any(name == entry or entry.endswith("/") and name.startswith(entry) for entry in listed)
    )

"""Pins the claim in docs/reference/swarm-review-lane.md, 'What the queue checks': the merge queue path never
reads the review record store."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "scripts" / "swarm" / "merge_queue.py"

pytestmark = pytest.mark.unit


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


@pytest.mark.feature("review-record-queue-independence")
def test_the_merge_queue_module_never_imports_the_review_record_store() -> None:
    imported = _imported_modules(MODULE)
    assert not any(name == "scripts.review" or name.startswith("scripts.review.") for name in imported)

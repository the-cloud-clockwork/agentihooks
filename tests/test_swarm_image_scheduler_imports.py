"""The swarm image lock pins every third party module the scheduler package imports, lazy imports included."""

import ast
import importlib.metadata
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
LOCAL = {"scripts", "hooks", "__future__"}


def _normal(name: str) -> str:
    """Return a distribution name in its PEP 503 normal form."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _scheduler_third_party_imports() -> set[str]:
    """Return the third party top level modules imported anywhere under the scheduler package."""
    third_party: set[str] = set()
    for source in sorted((ROOT / "scripts/scheduler").rglob("*.py")):
        for node in ast.walk(ast.parse(source.read_text())):
            if isinstance(node, ast.Import):
                names = {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                names = {node.module.split(".")[0]}
            else:
                continue
            third_party |= names - LOCAL - set(sys.stdlib_module_names)
    return third_party


@pytest.mark.feature("swarm-image-scheduler-imports")
def test_the_swarm_image_lock_pins_every_third_party_module_the_scheduler_imports() -> None:
    lock = (ROOT / "docker/swarm/requirements.lock").read_text()
    pinned = {_normal(line.split("==")[0]) for line in lock.splitlines() if "==" in line and not line.startswith(" ")}
    third_party = _scheduler_third_party_imports()
    distributions = importlib.metadata.packages_distributions()
    missing = sorted(
        module for module in third_party if not {_normal(name) for name in distributions.get(module, [module])} & pinned
    )
    assert "croniter" in third_party
    assert missing == []

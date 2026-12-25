"""Proof only, never landed: each planted fault in the store lines of the exits sweep fix fails its tests."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).parents[2]
REDIRECT = "\n                if last_taker(entries) != expected_receiver:"
POOL = "\n                    if last_taker(entries) != expected_receiver:"
FIND = 'return next((entry["by"] for entry in reversed(entries) if entry.get("state") in ("delivered", "read")), "")'
PLANTS = {
    "none": ("", ""),
    "redirect equal": (REDIRECT, REDIRECT.replace("!=", "==")),
    "redirect no entries": (REDIRECT, REDIRECT.replace("(entries)", "(None)")),
    "pool equal": (POOL, POOL.replace("!=", "==")),
    "pool no entries": (POOL, POOL.replace("(entries)", "(None)")),
    "by upper": (FIND, FIND.replace('"by"', '"BY"')),
    "oldest first": (FIND, FIND.replace("reversed(entries)", "entries")),
    "reversed none": (FIND, FIND.replace("reversed(entries)", "reversed(None)")),
    "not in": (FIND, FIND.replace(" in (", " not in (")),
    "state none": (FIND, FIND.replace('get("state")', "get(None)")),
    "state upper": (FIND, FIND.replace('get("state")', 'get("STATE")')),
    "state indexed": (FIND, FIND.replace('.get("state")', '["state"]')),
    "delivered upper": (FIND, FIND.replace('"delivered"', '"DELIVERED"')),
    "read upper": (FIND, FIND.replace('"read"', '"READ"')),
    "default text": (FIND, FIND.replace(', "")', ', "XXXX")')),
    "default none": (FIND, FIND.replace(', "")', ", None)")),
    "no default": (FIND, FIND.replace(', "")', ")")),
}
PLUGIN = """
import importlib, importlib.util, sys
from pathlib import Path
name = "scripts.inbox.store"
package = importlib.import_module("scripts.inbox")
spec = importlib.util.find_spec(name)
source = Path(spec.origin).read_text()
old, new = OLD, NEW
assert not old or source.count(old) == 1
module = importlib.util.module_from_spec(spec)
sys.modules[name] = module
exec(compile(source.replace(old, new) if old else source, spec.origin, "exec"), module.__dict__)
package.store = module
"""


@pytest.mark.timeout(300)
@pytest.mark.parametrize("plant", sorted(PLANTS))
def test_the_tests_fail_on_each_plant_and_pass_without_one(plant: str, tmp_path: Path) -> None:
    old, new = PLANTS[plant]
    assert plant == "none" or old != new
    (tmp_path / "store_plant.py").write_text(PLUGIN.replace("OLD, NEW", f"{old!r}, {new!r}"))
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "store_plant", "-q", "tests/inbox/test_exits_histories.py"],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": f"{tmp_path}{os.pathsep}{ROOT}"},
        capture_output=True,
        text=True,
    )
    assert ran.returncode == (0 if plant == "none" else 1), ran.stdout[-3000:] + ran.stderr[-2000:]

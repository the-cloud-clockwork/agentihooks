import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OLD = re.compile(r"([ \t]*)(?:async[ \t]+)?def[ \t]+(\w+)\b")
TIMED = """
import sys, time
import coverage
held = coverage.Coverage(data_file=None, config_file=".github/coverage/coverage.ini", source=["hooks", "scripts"])
held.start()
from pathlib import Path
from scripts import collection_imports
from scripts.ci_mutation import plan
from tests import test_overlap_probe
if sys.argv[1] == "old":
    from functools import cache
    kept = cache(test_overlap_probe.old_sources)
    collection_imports._function_source = lambda path, function: kept(path).get(function, "")
root = Path.cwd()
since = time.monotonic()
everything = plan.every_test(root)
chosen = plan.select_tests(root, Path("scripts/ci_mutation/plan.py"))
print("select", round(time.monotonic() - since, 2))
since = time.monotonic()
plan.validate_tests(root, everything)
print("validate", round(time.monotonic() - since, 2))
since = time.monotonic()
plan.validate_tests(root, everything)
print("again", round(time.monotonic() - since, 2))
"""


def old_sources(path):
    lines = path.read_text().splitlines(keepends=True)
    bodies = {}
    for i, line in enumerate(lines):
        if (match := OLD.match(line)) and match[2] not in bodies:
            body = []
            for rest in lines[i + 1 :]:
                stripped = rest.lstrip()
                if stripped and len(rest) - len(stripped) <= len(match[1]) and not stripped.startswith(")"):
                    break
                body.append(rest)
            bodies[match[2]] = "".join(body)
    return bodies


def test_same():
    from scripts import collection_imports

    seen, differ = 0, []
    for path in [*(ROOT / "scripts").rglob("*.py"), *(ROOT / "hooks").rglob("*.py"), *(ROOT / "tests").glob("*.py")]:
        old = old_sources(path)
        assert set(old) == set(collection_imports._functions(path)), path
        seen += len(old)
        differ += [f"{path}::{name}" for name in old if collection_imports._function_source(path, name) != old[name]]
    pytest.fail(f"PROBE same: {seen} functions, {len(differ)} differ {differ[:5]}")


@pytest.mark.parametrize("which", ["old", "new"])
@pytest.mark.xdist_group("timed")
def test_timed(which):
    ran = subprocess.run([sys.executable, "-c", TIMED, which], cwd=ROOT, capture_output=True, text=True)
    pytest.fail(f"PROBE {which}: {' '.join(ran.stdout.split())} {ran.stderr[-600:]}")

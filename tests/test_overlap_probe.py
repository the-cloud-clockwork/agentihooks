import cProfile
import io
import os
import pstats
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts import collection_imports
from scripts.ci_mutation import plan, scope

ROOT = Path(__file__).resolve().parents[1]
INNER = pytest.mark.skipif("PROBE_INNER" not in os.environ, reason="runs inside the measured process")
FLAGS = "--cov=hooks --cov=scripts --cov-report= --cov-config=.github/coverage/coverage.ini --cov-context=test"


def told(since, text=""):
    pytest.fail(f"PROBE {os.environ['PROBE_INNER']}: {time.monotonic() - since:.2f}s\n{text}")


@INNER
def test_inner_select():
    since = time.monotonic()
    plan.select_tests(ROOT, Path("scripts/ci_mutation/plan.py"))
    told(since)


@INNER
def test_inner_validate():
    since = time.monotonic()
    plan.validate_tests(ROOT, plan.every_test(ROOT))
    told(since)


@INNER
def test_inner_held():
    since = time.monotonic()
    with scope.held_tests(ROOT):
        read = time.monotonic() - since
        plan.validate_tests(ROOT, plan.every_test(ROOT))
    told(since, f"read {read:.2f}s")


@INNER
def test_inner_profile():
    profile = cProfile.Profile()
    since = time.monotonic()
    profile.enable()
    plan.validate_tests(ROOT, plan.every_test(ROOT))
    profile.disable()
    text = io.StringIO()
    pstats.Stats(profile, stream=text).sort_stats("tottime").print_stats(22)
    told(since, text.getvalue() + str(collection_imports._module_file.cache_info()))


@pytest.mark.skipif("PROBE_INNER" in os.environ, reason="starts the measured processes")
@pytest.mark.parametrize("plugins", ["", FLAGS, f"{FLAGS} -p tests.dep_inputs", "-p tests.dep_inputs"])
@pytest.mark.parametrize("inner", ["select", "validate", "held", "profile"])
def test_gate_like(inner, plugins, tmp_path):
    if inner == "profile" and "dep_inputs" not in plugins:
        pytest.skip("only the full gate is profiled")
    name = f"{inner}{' cov' if '--cov' in plugins else ''}{' inputs' if 'dep_inputs' in plugins else ''}"
    environment = {**os.environ, "PROBE_INNER": name, "COVERAGE_FILE": str(tmp_path / "coverage")}
    environment |= {"DEP_INPUTS_DIR": str(tmp_path / "inputs")} if "dep_inputs" in plugins else {}
    for key in [key for key in environment if key.startswith(("PYTEST_", "COV_"))]:
        del environment[key]
    command = [sys.executable, "-m", "pytest", *plugins.split(), "-p", "no:xdist", "-q", "--tb=short"]
    ran = subprocess.run(
        [*command, f"tests/test_overlap_probe.py::test_inner_{inner}"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
    )
    _, found, said = ran.stdout.partition("PROBE ")
    pytest.fail(f"PROBE {said[:4000] if found else (ran.stdout + ran.stderr)[-1500:]}")

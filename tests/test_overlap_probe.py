import cProfile
import io
import os
import pstats
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts.ci_mutation import plan

ROOT = Path(__file__).resolve().parents[1]
FLAGS = "--cov=hooks --cov=scripts --cov-report= --cov-config=.github/coverage/coverage.ini --cov-context=test"
NODES = [
    "tests/test_overlap_probe.py::test_inner_profile",
    "tests/test_ci_mutation_planned_selection.py -k every_test_selection",
    "tests/test_swarm_packaging.py -k copies_every_repository_file",
    "tests/swarm_ledger/test_stamp_retention.py -k over_five_thousand",
    "tests/swarm_ledger/test_partial_rebuild_corpus.py",
    "tests/test_collection_imports.py",
    "tests/ci_lab/test_executors.py -k leases_of_one_head",
]


@pytest.mark.skipif("PROBE_INNER" not in os.environ, reason="runs inside the measured process")
def test_inner_profile():
    profile = cProfile.Profile()
    since = time.monotonic()
    profile.enable()
    plan.validate_tests(ROOT, plan.every_test(ROOT))
    profile.disable()
    text = io.StringIO()
    pstats.Stats(profile, stream=text).sort_stats("tottime").print_stats(14)
    pytest.fail(f"INNER {time.monotonic() - since:.2f}s\n{text.getvalue()}")


@pytest.mark.skipif("PROBE_INNER" in os.environ, reason="starts the measured processes")
@pytest.mark.parametrize("node", NODES)
def test_gate_like(node, tmp_path):
    environment = {**os.environ, "PROBE_INNER": "1", "COVERAGE_FILE": str(tmp_path / "coverage")}
    environment["DEP_INPUTS_DIR"] = str(tmp_path / "inputs")
    for key in [key for key in environment if key.startswith(("PYTEST_", "COV_"))]:
        del environment[key]
    flags = [*FLAGS.split(), "-p", "tests.dep_inputs", "-p", "no:xdist", "-q", "--tb=short", "--durations=6"]
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", *flags, *node.split()],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
    )
    _, inner, said = ran.stdout.partition("INNER ")
    _, _, slowest = ran.stdout.partition("slowest")
    pytest.fail(f"PROBE {node}\n{said[:2600] if inner else slowest[:1500] or ran.stdout[-1500:]}")

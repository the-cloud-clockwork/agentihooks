import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("dependencies", [True, False])
def test_queue_collection_cpu(dependencies: bool, tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    label = "dependencies" if dependencies else "without-dependencies"
    reports = Path(os.environ["PROOF_REPORT_DIR"]) / label
    reports.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ)
    environment.pop("PYTEST_ADDOPTS", None)
    environment.pop("PYTEST_CURRENT_TEST", None)
    environment.update(
        COLLECTION_CPU_DIR=str(reports),
        DEP_INPUTS_DIR=str(tmp_path / "dep-inputs") if dependencies else "",
        COVERAGE_FILE=str(tmp_path / ".coverage"),
    )
    command = [
        sys.executable,
        "-m",
        "pytest",
        "tests/",
        "-v",
        "-n",
        "2",
        "--dist",
        "loadgroup",
        "--shard",
        "7/24",
        "-k",
        "queue_collection_probe_matches_nothing",
        "--cov=hooks",
        "--cov=scripts",
        "--cov-report=",
        "--cov-context=test",
        f"--cov-config={root}/.github/coverage/coverage.ini",
        "-p",
        "tests.browser_coverage",
        "-p",
        "tests.collect_cpu_probe",
        "-p",
        "tests.pass_record",
        "-p",
        "tests.flake_ledger",
        "-p",
        "no:anyio",
        "-p",
        "no:xdist.looponfail",
        "-p",
        "no:legacypath",
        "-p",
        "no:doctest",
        "-p",
        "no:pastebin",
        "-p",
        "no:junitxml",
    ]
    if dependencies:
        command.extend(["-p", "tests.dep_inputs"])
    result = subprocess.run(command, cwd=root, env=environment, capture_output=True, text=True, timeout=600)
    (reports / "pytest.log").write_text(result.stdout + result.stderr)
    assert result.returncode == 5, result.stdout[-8000:] + result.stderr[-4000:]
    rows = [json.loads(path.read_text()) for path in sorted(reports.glob("*.json"))]
    (reports / "summary.json").write_text(json.dumps(rows, indent=2))
    assert {row["role"] for row in rows} == {"controller", "gw0", "gw1"}, rows
    assert all(row["phases"]["collection_total"] > 0 for row in rows)

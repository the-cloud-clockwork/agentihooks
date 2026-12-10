import json
import os
import subprocess
import sys
from pathlib import Path


def test_baseline_unit_finish() -> None:
    root = Path(__file__).resolve().parents[1]
    report = Path(os.environ["PROOF_REPORT_DIR"]) / "dep-metadata"
    report.mkdir(parents=True, exist_ok=True)
    nodes = json.loads((root / "tests/dep_metadata_probe_nodes.json").read_text())
    environment = {
        **os.environ,
        "DEP_INPUTS_DIR": str(report / "inputs"),
    }
    for key in (
        "PYTEST_ADDOPTS",
        "PYTEST_CURRENT_TEST",
        "CI_REUSED",
        "COVERAGE_FILE",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "CI_QUEUE_TOKEN",
    ):
        environment.pop(key, None)
    command = [
        sys.executable,
        "-m",
        "pytest",
        *nodes,
        "-v",
        "-n",
        "2",
        "--dist",
        "loadgroup",
        "--cov=hooks",
        "--cov=scripts",
        "--cov-report=",
        "--cov-config=.github/coverage/coverage.ini",
        "--cov-context=test",
        "-p",
        "tests.dep_metadata_probe_plugin",
        "-p",
        "tests.dep_inputs",
        "--tb=short",
        "--timeout=60",
        "--timeout-method=thread",
        "-p",
        "no:anyio",
    ]
    (report / "command.json").write_text(json.dumps(command))
    with (report / "unit.log").open("w") as output:
        result = subprocess.run(
            command, cwd=root, env=environment, stdout=output, stderr=subprocess.STDOUT, timeout=720
        )
    rows = [json.loads(path.read_text()) for path in (report / "inputs").glob("finish-*.json")]
    print(json.dumps({"returncode": result.returncode, "finish": rows}), flush=True)
    assert sum(row["tests"] for row in rows) == len(nodes), (result.returncode, rows)
    assert all("seconds" in row for row in rows if row["tests"]), rows
    assert result.returncode == 0, (result.returncode, report / "unit.log")

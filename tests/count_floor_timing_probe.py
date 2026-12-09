import ast
import json
import os
import resource
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]


def pytest_sessionstart(session: pytest.Session) -> None:
    if os.environ.get("COUNT_FLOOR_TIMING_ISOLATE") == "1":
        os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"


def _assertions(source: str) -> dict[str, list[str]]:
    return {
        node.name: [ast.dump(node)]
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    }


@pytest.mark.unit
def test_count_floor_fixture_timing(tmp_path: Path) -> None:
    revision = (
        os.environ.get("COUNT_FLOOR_TIMING_BASE")
        or subprocess.check_output(["git", "merge-base", "origin/dev", "HEAD"], cwd=_ROOT, text=True).strip()
    )
    before = subprocess.check_output(["git", "show", f"{revision}:tests/test_count_floor.py"], cwd=_ROOT, text=True)
    after = (_ROOT / "tests/test_count_floor.py").read_text()
    original = _assertions(before)
    current = _assertions(after)
    assert {name: current[name] for name in original} == original
    report = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path))) / "count-floor-timing"
    report.mkdir(parents=True, exist_ok=True)
    subject = _ROOT / "tests/count_floor_timing_subject.py"
    assert not subject.exists()
    measurements = []
    command = [
        sys.executable,
        "-m",
        "pytest",
        "tests/count_floor_timing_subject.py",
        "-p",
        "tests.count_floor_timing_probe",
        "-n",
        "0",
        "--durations=0",
        "--tb=short",
        "--junitxml=" + str(report / "cases.xml"),
    ]
    variants = (
        [("before", before, False), ("isolated", before, True)]
        if before == after
        else [("before", before, False), ("after", after, False), ("after", after, False), ("before", before, False)]
    )
    try:
        for index, (mode, source, isolate) in enumerate(variants):
            subject.write_text(source)
            environment = {**os.environ, "COUNT_FLOOR_TIMING_ISOLATE": str(int(isolate))}
            environment.pop("PYTEST_DISABLE_PLUGIN_AUTOLOAD", None)
            environment["PROOF_REPORT_DIR"] = str(report / f"nested-{index}")
            usage = resource.getrusage(resource.RUSAGE_CHILDREN)
            started = time.perf_counter()
            result = subprocess.run(command, cwd=_ROOT, env=environment, capture_output=True, text=True)
            elapsed = time.perf_counter() - started
            finished = resource.getrusage(resource.RUSAGE_CHILDREN)
            (report / f"{index}-{mode}.log").write_text(result.stdout + result.stderr)
            cases = [
                {"name": case.attrib["name"], "seconds": float(case.attrib["time"])}
                for case in ET.parse(report / "cases.xml").iter("testcase")
            ]
            entry = {
                "mode": mode,
                "revision": revision if mode != "after" else "HEAD",
                "command": command,
                "elapsed": elapsed,
                "worker_seconds": sum(case["seconds"] for case in cases),
                "original_worker_seconds": sum(
                    case["seconds"] for case in cases if case["name"].split("[", 1)[0] in original
                ),
                "original_cases": sum(case["name"].split("[", 1)[0] in original for case in cases),
                "child_cpu": finished.ru_utime + finished.ru_stime - usage.ru_utime - usage.ru_stime,
                "returncode": result.returncode,
                "cases": cases,
            }
            measurements.append(entry)
            (report / "measurements.json").write_text(json.dumps(measurements, indent=2))
            print(json.dumps({key: value for key, value in entry.items() if key != "cases"}), flush=True)
            assert result.returncode == 0, result.stdout + result.stderr
        identities = [
            {case["name"] for case in entry["cases"] if case["name"].split("[", 1)[0] in original}
            for entry in measurements
        ]
        assert all(identity == identities[0] for identity in identities)
    finally:
        subject.unlink(missing_ok=True)

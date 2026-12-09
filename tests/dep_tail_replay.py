import hashlib
import json
import os
import statistics
import subprocess
import sys
import types
from pathlib import Path
from time import perf_counter

import pytest
from coverage import CoverageData

from tests.ci.test_dep_tail import recorded
from tests.dep_inputs import DepInputs

BASE = "840499a3c44792401b7a0ff98ef929dd5354d0bc"
ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.feature("dep-tail-finalization")


def run_tail(kind: type[DepInputs], root: Path) -> tuple[dict[str, str], dict[str, float | int]]:
    recorder = recorded(root, 256)
    files = set()
    for index in range(128):
        path = root / f"input-{index}.txt"
        path.write_text(str(index))
        files.add(str(path))
    recorder.shared[0].update(files)
    for opened, _ in recorder.tests.values():
        opened.update(files)
    recorder.__class__ = kind
    checks = 0
    raw_stat = recorder.stat

    def counted(path: str, *args: object, **kwargs: object) -> os.stat_result:
        nonlocal checks
        checks += 1
        return raw_stat(path, *args, **kwargs)

    setattr(recorder, "stat", counted)
    recorder.observe_metadata()
    instrumented_stat = os.stat

    def traced(path: str, *args: object, **kwargs: object) -> os.stat_result:
        nonlocal checks
        checks += 1
        return instrumented_stat(path, *args, **kwargs)

    setattr(os, "stat", traced)
    try:
        started = perf_counter()
        for test in recorder.tests:
            recorder.finish(test)
        partial_seconds = perf_counter() - started
        started = perf_counter()
        recorder.pytest_sessionfinish(None)
        final_seconds = perf_counter() - started
    finally:
        recorder.metadata_patches.undo()
    [terminal] = recorder.folder.glob("*.jsonl")
    output = {"partial": recorder.finished.read_text(), "terminal": terminal.read_text()}
    return output, {"partial_seconds": partial_seconds, "final_seconds": final_seconds, "checks": checks}


def coverage_output(kind: str, source: str, root: Path) -> dict[str, object]:
    target = root / "coverage"
    target.mkdir()
    (target / "pytest.ini").write_text("[pytest]\n")
    (target / "plugin.py").write_text(source)
    (target / "test_sample.py").write_text(
        "from pathlib import Path\n"
        "import pytest\n"
        "@pytest.fixture(scope='session')\n"
        "def shared():\n"
        "    return Path('shared.txt').read_text()\n"
        "def test_first(shared):\n"
        "    assert shared == 'shared'\n"
        "def test_second(shared):\n"
        "    assert Path('own.txt').read_text() == 'own'\n"
    )
    (target / "shared.txt").write_text("shared")
    (target / "own.txt").write_text("own")
    data_file = target / ".coverage"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            "pytest.ini",
            "-p",
            "plugin",
            "-p",
            "pytest_cov.plugin",
            "--cov=test_sample",
            "--cov-branch",
            "--cov-context=test",
            "--cov-report=",
            "-q",
            "test_sample.py",
        ],
        cwd=target,
        env={
            **os.environ,
            "PYTHONPATH": str(target) + os.pathsep + str(ROOT),
            "PYTEST_ADDOPTS": "",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "DEP_INPUTS_DIR": str(target / "inputs"),
            "COVERAGE_FILE": str(data_file),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, (kind, result.stdout, result.stderr)
    data = CoverageData(basename=str(data_file))
    data.read()
    assert data.has_arcs()
    output = {}
    for context in sorted(data.measured_contexts()):
        data.set_query_context(context)
        output[context] = {
            Path(path).name: sorted([list(arc) for arc in data.arcs(path) or []])
            for path in sorted(data.measured_files())
        }
    assert any("test_first" in context for context in output)
    assert any("test_second" in context for context in output)
    return {
        "contexts": output,
        "inputs": sorted(
            line for path in (target / "inputs").glob("*.jsonl") for line in path.read_text().splitlines()
        ),
        "finished": sorted(
            line for path in (target / "inputs" / "finished").glob("*.jsonl") for line in path.read_text().splitlines()
        ),
    }


def test_recorded_dependency_tail_is_equivalent_and_faster(tmp_path: Path) -> None:
    before_source = subprocess.check_output(["git", "show", f"{BASE}:tests/dep_inputs.py"], cwd=ROOT, text=True)
    module = types.ModuleType("tests.dep_tail_before")
    module.__file__ = str(ROOT / "tests/dep_inputs.py")
    exec(compile(before_source, module.__file__, "exec"), module.__dict__)
    after_source = (ROOT / "tests/dep_inputs.py").read_text()
    outputs = {}
    timings = {"before": [], "after": []}
    for repeat in range(3):
        for label, kind in (("before", module.DepInputs), ("after", DepInputs)):
            root = tmp_path / f"{repeat}-{label}"
            root.mkdir()
            output, measured = run_tail(kind, root)
            if outputs:
                assert output == next(iter(outputs.values()))
            outputs[label] = output
            timings[label].append(measured)
    coverage = {}
    for label, source in (("before", before_source), ("after", after_source)):
        root = tmp_path / label
        root.mkdir()
        coverage[label] = coverage_output(label, source, root)
    assert coverage["before"] == coverage["after"]
    report = {
        "base": BASE,
        "workload": {"tests": 256, "overlapping_paths": 128, "pairs": 3},
        "timings": timings,
        "dependency_sha256": {
            key: hashlib.sha256(value.encode()).hexdigest() for key, value in outputs["after"].items()
        },
        "coverage": coverage["after"],
    }
    folder = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path))) / "dependency-tail"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, sort_keys=True))
    for field in ("partial_seconds", "final_seconds", "checks"):
        assert statistics.median(row[field] for row in timings["after"]) < statistics.median(
            row[field] for row in timings["before"]
        ), report

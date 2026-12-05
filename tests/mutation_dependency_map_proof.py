import hashlib
import json
import os
import statistics
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from coverage import CoverageData

from scripts.ci_mutation import stats_dependencies
from tests.test_ci_mutation_dependency_map import reference_dependencies


@pytest.mark.feature("mutation-stats-dependency-map-one-query")
@pytest.mark.parametrize("branch", [False, True])
def test_dependency_map_cpu_on_matched_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, branch: bool) -> None:
    root = tmp_path / "source"
    root.mkdir()
    paths = {f"module_{index}.py" for index in range(300)}
    for relative in sorted(paths):
        (root / relative).write_text("value = 1\n" * 200)
    nodes = [f"tests/test_bucket.py::test_case_{index}" for index in range(15)]
    data_file = tmp_path / ".coverage"
    data = CoverageData(basename=str(data_file))
    for context in [""] + [node + "|" + phase for node in nodes for phase in ("setup", "run", "teardown")]:
        data.set_context(context)
        if branch:
            data.add_arcs({str(root / relative): {(line, line + 1) for line in range(1, 200)} for relative in paths})
        else:
            data.add_lines({str(root / relative): set(range(1, 201)) for relative in paths})
    data.write()
    monkeypatch.setattr(stats_dependencies, "sys", SimpleNamespace(modules={}))
    samples: dict[str, list[float]] = {"before": [], "after": []}
    identity: set[str] = set()
    readers = {"before": reference_dependencies, "after": stats_dependencies.measured_dependencies}
    for iteration in range(4):
        order = ("before", "after") if iteration % 2 == 0 else ("after", "before")
        for mode in order:
            started = time.process_time()
            result = readers[mode](data_file, root, root, nodes, paths)
            samples[mode].append(time.process_time() - started)
            encoded = json.dumps(result, separators=(",", ":")).encode()
            identity.add(hashlib.sha256(encoded).hexdigest())
    report = {
        "branch": branch,
        "files": len(paths),
        "tests": len(nodes),
        "contexts": 46,
        "covered_lines_per_file": 200,
        "coverage_version": __import__("coverage").__version__,
        "cpu_seconds_per_bucket": samples,
        "mean_cpu_seconds": {mode: statistics.fmean(values) for mode, values in samples.items()},
        "map_digests": sorted(identity),
    }
    report_dir = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path)))
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / f"dependency-map-{'arcs' if branch else 'lines'}.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report), flush=True)
    assert len(identity) == 1, report

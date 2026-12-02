import gzip
import hashlib
import importlib.util
import json
import os
import pstats
import time
from pathlib import Path
from types import ModuleType

import pytest
from coverage import Coverage, __version__


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("sonar_xml_probe", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.timeout(300)
def test_recorded_source_parse_profile(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    profiling = "PROOF_REPORT_DIR" in os.environ
    reports = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path))) / "sonar-parse"
    reports.mkdir(parents=True, exist_ok=True)
    data = gzip.decompress((root / "tests/fixtures/sonar/recorded.coverage.gz").read_bytes())
    database = tmp_path / ".coverage"
    database.write_bytes(data)
    config = tmp_path / "coverage.ini"
    original = (root / ".github/coverage/coverage.ini").read_text()
    config.write_text(original.replace("relative_files = True", f"relative_files = True\ndata_file = {database}"))
    coverage = Coverage(config_file=str(config))
    coverage.load()
    module = _load(root / ".github/coverage/parallel_xml.py")
    fixed_clock = "import coverage.xmlreport; coverage.xmlreport.time.time = lambda: 1700000000; "
    entry = module.PART_ENTRY
    measured = (
        (
            "import atexit,cProfile,os; probe=cProfile.Profile(); probe.enable(); "
            + f"atexit.register(probe.dump_stats, {str(reports / 'worker-')!r} + str(os.getpid())); "
        )
        if profiling
        else ""
    )
    setattr(module, "PART_ENTRY", fixed_clock + measured + entry)
    started = time.perf_counter()
    assert module.main(str(config), 2, tmp_path / "profile.xml") == 0
    elapsed = time.perf_counter() - started
    by_file: dict[str, float] = {}
    if profiling:
        stats = pstats.Stats(*[str(path) for path in sorted(reports.glob("worker-*"))])
        for (filename, _, _), (_, _, own, _, _) in vars(stats)["stats"].items():
            name = Path(filename).name
            by_file[name] = by_file.get(name, 0) + own
        stats.sort_stats("cumulative").print_stats(30)
    summary = {
        "coverage_version": __version__,
        "source_run": 46836141115,
        "source_artifact": 15582681909,
        "database_sha256": hashlib.sha256(data).hexdigest(),
        "database_bytes": len(data),
        "measured_files": len(coverage.get_data().measured_files()),
        "profile_wall_seconds": elapsed,
        "worker_self_seconds": dict(sorted(by_file.items(), key=lambda item: -item[1])),
    }
    setattr(module, "PART_ENTRY", fixed_clock + entry)
    timings = []
    expected = (tmp_path / "profile.xml").read_bytes()
    for index in range(5 if profiling else 1):
        output = tmp_path / f"baseline-{index}.xml"
        started = time.perf_counter()
        assert module.main(str(config), 2, output) == 0
        timings.append(time.perf_counter() - started)
        assert output.read_bytes() == expected
    summary["baseline_merge_seconds"] = timings
    summary["xml_sha256"] = hashlib.sha256(expected).hexdigest()
    (reports / "baseline.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    assert __version__ == "7.17.0"

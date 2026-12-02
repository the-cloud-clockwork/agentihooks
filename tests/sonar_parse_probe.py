import gzip
import hashlib
import importlib.util
import json
import os
import pstats
import subprocess
import sys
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
    measuring = "PROOF_REPORT_DIR" in os.environ
    candidate = root / ".github/coverage/prepared_xml.py"
    profiling = measuring and not candidate.exists()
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
    prepared_timings = []
    parse_timings = []
    retained_rss = []
    expected = (tmp_path / "profile.xml").read_bytes()
    for index in range(5 if measuring else 1):
        output = tmp_path / f"baseline-{index}.xml"
        started = time.perf_counter()
        assert module.main(str(config), 2, output) == 0
        timings.append(time.perf_counter() - started)
        assert output.read_bytes() == expected
        if candidate.exists():
            prepared_output = tmp_path / f"prepared-{index}.xml"
            parse_seconds, merge_seconds, rss = _prepared(candidate, config, prepared_output, tmp_path / f"s{index}")
            parse_timings.append(parse_seconds)
            prepared_timings.append(merge_seconds)
            retained_rss.append(rss)
            assert prepared_output.read_bytes() == expected
    summary["prepared_merge_seconds"] = prepared_timings
    summary["source_prepare_seconds"] = parse_timings
    summary["retained_parser_rss_kib"] = retained_rss
    summary["baseline_merge_seconds"] = timings
    summary["xml_sha256"] = hashlib.sha256(expected).hexdigest()
    (reports / "baseline.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    assert __version__ == "7.17.0"


def _prepared(script: Path, config: Path, output: Path, address: Path) -> tuple[float, float, int]:
    entry = (
        "import coverage.xmlreport; coverage.xmlreport.time.time = lambda: 1700000000; "
        "import runpy,sys; script=sys.argv.pop(1); "
        f"sys.path.insert(0, {str('/home/unused')!r}); "
        "from pathlib import Path; sys.path[0]=str(Path(script).parent); "
        "runpy.run_path(script, run_name='__main__')"
    )
    started = time.perf_counter()
    process = subprocess.Popen(
        [sys.executable, "-c", entry, str(script), str(config), "2", str(output), str(address)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        ready = process.stdout.readline()
        assert ready.startswith("Prepared "), ready
        parsed = time.perf_counter() - started
        status = Path(f"/proc/{process.pid}/status").read_text()
        rss = next(int(line.split()[1]) for line in status.splitlines() if line.startswith("VmRSS:"))
        started = time.perf_counter()
        result = subprocess.run(
            [sys.executable, str(script), "--finish", str(address)], capture_output=True, text=True, timeout=300
        )
        merged = time.perf_counter() - started
        assert result.returncode == 0, result.stdout + result.stderr
        stdout, stderr = process.communicate(timeout=30)
        assert process.returncode == 0, stdout + stderr
        return parsed, merged, rss
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)

import ast
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_mutation.runner import prepare_workspace


def cpu_state() -> dict[str, Any]:
    paths = ("/sys/fs/cgroup/cpu.max", "/sys/fs/cgroup/cpu.stat")
    return {
        "affinity": sorted(os.sched_getaffinity(0)),
        **{path: Path(path).read_text() for path in paths if Path(path).exists()},
    }


def execute(
    root: Path,
    work: Path,
    reports: Path,
    mode: str,
    files: list[str],
    instrumented: bool,
    **options: Any,
) -> dict[str, Any]:
    hits = options.get("hits", True)
    workers = options.get("workers", 1)
    scope = options.get("scope", "module")
    coverage = options.get("coverage", True)
    plain = options.get("plain", False)
    output = reports / mode
    output.mkdir()
    env = {
        **os.environ,
        "READ_PROBE_OUTPUT": str(output),
        "READ_PROBE_MODE": mode,
        "READ_PROBE_SERVER_SCOPE": scope,
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "MUTATION_STATS_ROOT": str(root),
    }
    env.pop("COVERAGE_FILE", None)
    env.pop("MUTATION_STATS_CACHE", None)
    if instrumented:
        cwd = work.parent / mode
        shutil.copytree(work, cwd, copy_function=os.link)
        if coverage:
            env["MUTATION_STATS_CACHE"] = str(output / "cache")
        code = """import os
from pathlib import Path
from scripts.ci_mutation import selection
from mutmut.mutation import trampoline
selection.worker_count = lambda requested: int(os.environ['READ_PROBE_WORKERS'])
def collect(runner, test_runner, files, workers, work):
    return selection.run_stats_buckets(runner, test_runner, selection.stats_shards(work, files, workers), work)
selection.collect_file_stats = collect
if os.environ['READ_PROBE_HITS'] == '0':
    trampoline.record_trampoline_hit = lambda name: None
if os.environ['READ_PROBE_PLAIN'] == '1':
    selected = selection.selected_mutants
    def original_source(filename, source, changed):
        code, names = selected(filename, source, changed)
        return source, names
    selection.selected_mutants = original_source
selection.run_selected(Path('selection.json'), (0, 1), 'collect',
                       str(Path(os.environ['READ_PROBE_OUTPUT']) / 'stats.json'), 'read-latency', '0', '1')
"""
        env.update(READ_PROBE_WORKERS=str(workers), READ_PROBE_HITS=str(int(hits)), READ_PROBE_PLAIN=str(int(plain)))
        command = [sys.executable, "-c", code]
    else:
        command = [
            sys.executable,
            "-m",
            "pytest",
            *files,
            "-q",
            "-o",
            "addopts=",
            "-n",
            str(workers),
            "--dist",
            "loadgroup",
            "-p",
            "xdist",
            "-p",
            "pytest_asyncio.plugin",
        ]
        cwd = root
    before = cpu_state()
    start = time.monotonic()
    completed = subprocess.run(
        command, cwd=cwd, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=360
    )
    (reports / f"{mode}.log").write_text(completed.stdout)
    metadata = {
        "mode": mode,
        "status": completed.returncode,
        "wall": time.monotonic() - start,
        "before": before,
        "after": cpu_state(),
        "instrumented": instrumented,
        "hits": hits,
        "workers": workers,
        "scope": scope,
        "coverage": coverage,
        "plain": plain,
    }
    (reports / f"{mode}.json").write_text(json.dumps(metadata))
    print(json.dumps(metadata), flush=True)
    assert completed.returncode == 0, completed.stdout[-14000:]
    if instrumented:
        statistics = json.loads((output / "stats.json").read_text())
        edges = sum(len(tests) for row in statistics["results"] for tests in row["tests"].values())
        assert (edges > 0) == (hits and not plain), (mode, edges)
    cases = sorted(output.glob("browser_read_latency_case_*.json"))
    assert len(cases) == 6, [path.name for path in cases]
    return metadata


@pytest.mark.timeout(850)
def test_measure(tmp_path: Path) -> None:
    root = Path.cwd()
    reports = Path(os.environ["PROOF_REPORT_DIR"]) / "browser-read-latency"
    reports.mkdir(parents=True, exist_ok=True)
    files = [f"tests/swarm_ledger/browser_read_latency_case_{index}.py" for index in range(3)]
    for file in files:
        shutil.copy(root / "tests/swarm_ledger/browser_read_latency_case.py", root / file)
    targets = {
        "scripts/swarm_ledger/ledger_server.py": {"swarm_part", "api_services", "do_GET"},
        "scripts/swarm_ledger/api/resources.py": {"swarm_read"},
        "scripts/swarm_ledger/api/routes.py": {"swarm_read"},
    }
    changes = {}
    for file, names in targets.items():
        tree = ast.parse((root / file).read_text())
        lines = [
            line
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names
            for line in range(node.lineno, (node.end_lineno or node.lineno) + 1)
        ]
        changes[file] = {"lines": lines, "tests": files}
    work = tmp_path / "instrumented"
    work.mkdir()
    prepare_workspace(root, work, list(targets), files)
    (work / "selection.json").write_text(json.dumps(changes))
    (reports / "scope.json").write_text(json.dumps(changes))
    execute(root, work, reports, "unit", files, False)
    execute(root, work, reports, "stats", files, True)
    execute(root, work, reports, "no-hits", files, True, hits=False)
    execute(root, work, reports, "plain-serving", files, True, plain=True)
    execute(root, work, reports, "stats-repeat", files, True)
    execute(root, work, reports, "function-server", files, True, scope="function")
    execute(root, work, reports, "three-buckets", files, True, workers=3)
    execute(root, work, reports, "stats-last", files, True)
    execute(root, work, reports, "unit-repeat", files, False)
    execute(root, work, reports, "unit-three", files, False, workers=3)
    execute(root, work, reports, "no-coverage", files, True, coverage=False)

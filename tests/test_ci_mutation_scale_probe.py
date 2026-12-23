import json
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

LIMIT = 1536 * 1024 * 1024
CHILD = """
import json, resource, sys, time
from pathlib import Path
resource.setrlimit(resource.RLIMIT_AS, ({limit}, {limit}))
folder = Path(sys.argv[2])
start = time.monotonic()
count = "out of memory"
try:
    if sys.argv[1] == "before":
        parts = []
        for file in sorted(folder.glob("part-*.json")):
            parts.append(json.loads(file.read_text()))
        count = sum(len(part["results"]) for part in parts)
    else:
        from scripts.ci_mutation.stats import load_parts
        count = len(load_parts(folder, "k")[0])
except MemoryError:
    held = len(parts) if sys.argv[1] == "before" else 0
    parts = None
    count = f"out of memory after {{held}} of 10 parts"
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
print(f"{{sys.argv[1]}}: results {{count}}, peak {{peak}} MiB, {{time.monotonic() - start:.1f}} s")
"""


@pytest.mark.timeout(600)
def test_the_real_size_of_the_planning_step(tmp_path: Path) -> None:
    folder = tmp_path / "parts"
    folder.mkdir()
    for index in range(10):
        results = []
        for result in range(3):
            lists = {
                f"t{result}_{test}": [f"scripts/pack_{name % 40}/mod_{name}.py" for name in range(1205)]
                for test in range(482)
            }
            results.append({"tests": {"f": ["t"]}, "durations": {"t": 1.0}, "cpu": 1.0, "dependencies": lists})
        part = {"key": "k", "part": index, "parts": 10, "results": results, "split": ""}
        (folder / f"part-{index}.json").write_text(json.dumps(part))
    size = sum(file.stat().st_size for file in folder.iterdir()) // 1_000_000
    lines = [f"input {size} MB in 10 parts, limit 1536 MiB"]
    for mode in ("before", "after"):
        argv = [sys.executable, "-c", CHILD.format(limit=LIMIT), mode, str(folder)]
        done = subprocess.run(argv, capture_output=True, text=True, timeout=250)
        lines.append(done.stdout.strip() or f"{mode}: exit {done.returncode} {done.stderr[-300:]}")
    warnings.warn("SCALE " + " | ".join(lines), stacklevel=1)
    assert "before: results out of memory" in lines[1], lines
    assert "after: results 30," in lines[2], lines

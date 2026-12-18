import json
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

from scripts import type_gate as t

head = Path(".")
wanted = set(sys.argv[1:])
every = t.sources(head)
missing = wanted - set(every)
for path in sorted(missing):
    print(f"NOTSOURCE {path}")
wanted &= set(every)
checks = []
for run in t.runs(every):
    graded = [i for i, p in enumerate(run) if p in wanted]
    if graded:
        checks.append(run[: graded[-1] + 1])
with ThreadPoolExecutor(1) as pool:
    reports = list(pool.map(partial(t._check, head), checks))
root = head.resolve()
counts = {path: 0 for path in wanted}
for diagnostics in reports:
    for d in diagnostics:
        if d["severity"] != "error":
            continue
        path = Path(d["file"]).resolve().relative_to(root).as_posix()
        if path in wanted:
            counts[path] += 1
            line = d["range"]["start"]["line"] + 1
            print(f"TYPEERR {path}:{line} [{d.get('rule', '')}] {d['message']}".replace("\n", " "))
baseline = json.loads(Path("tests/TYPE_BASELINE.json").read_text())
over = 0
for path in sorted(counts):
    allowed = baseline.get(path, 0)
    mark = "OVER" if counts[path] > allowed else "ok"
    over += mark == "OVER"
    print(f"COUNT {mark} {path} {counts[path]} allowed {allowed}")
sys.exit(1 if over else 0)

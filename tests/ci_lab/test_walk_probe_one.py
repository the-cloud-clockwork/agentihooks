import json
import os
import subprocess
import sys
from pathlib import Path

CHILD = r"""
import cProfile, hashlib, io, json, os, pstats, resource, sys, time
from pathlib import Path
from scripts.ci_lab.expand_mutation import resources_of, tracked
from scripts.ci_mutation.scope import module_name
from scripts.ci_mutation.stats_cache import UNKEYED, StatsInputs

def peak(): return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
root = Path.cwd()
out = {}
t = time.monotonic()
paths = tracked(root)
present = [p for p in paths if (root / p).is_file()]
modules = {module_name(Path(p)): p for p in paths if p.endswith(".py")}
resources = resources_of([p for p in present if p not in UNKEYED])
out["setup"] = time.monotonic() - t
t = time.monotonic()
hashed = {p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in present}
out["hash every file"] = time.monotonic() - t
out["peak before"] = peak()
inputs = StatsInputs(root, modules, resources, {})
prof = cProfile.Profile() if sys.argv[1] == "profile" else None
if prof: prof.enable()
t, c = time.monotonic(), time.process_time()
found = inputs.every_module()
out["walk"], out["walk cpu"] = time.monotonic() - t, time.process_time() - c
if prof:
    prof.disable()
    text = io.StringIO()
    pstats.Stats(prof, stream=text).sort_stats("tottime").print_stats(16)
    out["profile"] = [" ".join(l.split())[-110:] for l in text.getvalue().splitlines()[7:26]]
out["peak after"] = peak()
records = inputs.records[False]
every = set(modules.values())
sets = {}
def add(value): return sets.setdefault(frozenset(value), len(sets))
t = time.monotonic()
index = {p: i for i, p in enumerate(sorted({*paths, *found}))}
rows = {p: [s, add(d - every if u else d), bool(u), add(inputs.discovered.get(p, ()))] for p, (s, d, u) in records.items()}
text = json.dumps({"paths": list(index), "sets": [sorted(index[p] for p in s) for s in sets], "files": rows})
out["encode"] = time.monotonic() - t
t = time.monotonic()
json.loads(text)
out["decode"] = time.monotonic() - t
out.update({"files": len(present), "modules": len(modules), "closure": len(found), "records": len(records), "json MB": len(text) / 1e6,
  "distinct sets": len(sets), "in distinct": sum(map(len, sets)), "dep refs": sum(len(r[1]) for r in records.values()),
  "discovered refs": sum(map(len, inputs.discovered.values())), "dynamic": sum(bool(r[2]) for r in records.values())})
print("PROBE" + json.dumps(out))
"""


def test_walk_probe_one() -> None:
    lines = [Path("/sys/fs/cgroup/cpu.max").read_text().strip(), str(os.getloadavg())]
    for mode in ("plain", "profile"):
        done = subprocess.run(
            [sys.executable, "-c", CHILD, mode], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(Path.cwd())}
        )
        lines.append(done.stdout.partition("PROBE")[2] or done.stderr[-1500:])
    for line in lines[2:]:
        lines.append(json.dumps(json.loads(line), indent=1) if line.startswith("{") else line)
    raise AssertionError("WALK PROBE\n" + "\n".join(lines))

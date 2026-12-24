import json
import os
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

PAIRS = 5
root = Path.cwd()
rows: list[dict[str, float | str | int]] = []


def round_of(case: str, pair: int) -> None:
    running = []
    for part in (0, 1):
        output = root / f"pair/{case}-{pair}-{part}"
        log = (root / f"pair-{case}-{pair}-{part}.log").open("w+")
        command = [sys.executable, "tests/mutation_stats_cost_probe.py", "save", "--engine", case, "--root", "inputs"]
        command += ["--part", f"probe-parts/group-0/part-{part}.json", "--output", str(output)]
        running.append((part, log, output, subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)))
    for part, log, output, process in running:
        _, status, usage = os.wait4(process.pid, 0)
        log.seek(0)
        text = log.read()
        assert status == 0, text
        save = float(re.search(r"phase: cache save ([0-9.]+) s", text)[1])
        rows.append({"case": case, "pair": pair, "part": part, "save": save, "cpu": usage.ru_utime + usage.ru_stime})
        shutil.rmtree(output)


for pair in range(PAIRS):
    for case in ("before", "after") if pair % 2 == 0 else ("after", "before"):
        round_of(case, pair)
for row in rows:
    print("PAIR", json.dumps(row))
for field in ("save", "cpu"):
    medians = {c: statistics.median(r[field] for r in rows if r["case"] == c) for c in ("before", "after")}
    wins = sum(
        a[field] < b[field]
        for a in rows
        for b in rows
        if a["case"] == "after" and b["case"] == "before" and (a["pair"], a["part"]) == (b["pair"], b["part"])
    )
    print("SUMMARY", field, medians, f"after lower in {wins} of {PAIRS * 2}")

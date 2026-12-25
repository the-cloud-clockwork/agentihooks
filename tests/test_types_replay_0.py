"""Throwaway, never landed: the earlier type checks of 25 December counted both ways."""

import json
import os
import resource
import subprocess
import time
from pathlib import Path

import pytest

from scripts import type_gate

HEADS = [
    ("4283f3d274b6eabbe910df8c9010498690dd391b", "96181566d2f1dbdb1a41b3d77a105336df11e484", "FAILURE"),
    ("fb8cbf101bb38a268861b6e723cc426b6bcf9875", "a2963c83e76ae549c852498b4e00fa9304d85b0a", "SUCCESS"),
    ("60f4eb871c6cd4e53f6cb5b7392cccf1bb75c4c5", "d7f33a8b73a01e961f7aeca6d20ebdd5cd16e03d", "SUCCESS"),
    ("efc830376b404ba0c15e0c168920043dc0bc66c4", "af8e595ec85916c68215c206b3dd5705b5d2f396", "SUCCESS"),
    ("71ce285c7fd6eb921e029393153fea4cb5131493", "1a4b700e7b1e764c68684d1ee5bb53e93101563d", "SUCCESS"),
    ("109f401322fad508c5d49751f1b18a12c41d4906", "8555ece2c53ec202ea11d4f041a140018e23843e", "SUCCESS"),
]
BUDGET_S = 600


def _tree(sha: str, folder: Path) -> Path:
    subprocess.run(["git", "fetch", "--quiet", "--depth", "1", "origin", sha], check=True)
    subprocess.run(["git", "worktree", "add", "--quiet", "--detach", str(folder), sha], check=True)
    return folder


@pytest.mark.timeout(840)
def test_replay(tmp_path: Path) -> None:
    began, rows = time.monotonic(), []
    for sha, base_sha, conclusion in HEADS:
        if time.monotonic() - began > BUDGET_S:
            rows.append({"head": sha[:10], "skipped": True})
            continue
        head, base = _tree(sha, tmp_path / sha), _tree(base_sha, tmp_path / f"b{sha}")
        recorded, held = type_gate.load(head) or {}, type_gate.load(base) or {}
        checked = type_gate.graded(base, head, False) | type_gate.edited(held, recorded)
        files = [path for path in type_gate.sources(head) if path in checked]
        allowed = {path: min(count, recorded.get(path, 0)) for path, count in held.items()}
        seconds, refused, counts = [], [], []
        ways = [lambda: type_gate.compared(head, files, allowed)]
        if conclusion == "FAILURE":
            ways.append(lambda: type_gate.settled(head, type_gate.measure(head, files), allowed))
        for way in ways:
            start = time.monotonic()
            found = way()
            seconds.append(round(time.monotonic() - start, 1))
            counts.append(found)
            refused.append(sorted(path for path, count in found.items() if count > allowed.get(path, 0)))
        rows.append(
            {
                "head": sha[:10],
                "was": conclusion,
                "graded": len(files),
                "new_s": seconds[0],
                "old_s": seconds[-1] if len(seconds) > 1 else None,
                "same_refused": bool(refused[0]) == (conclusion == "FAILURE") and refused[0] == refused[-1],
                "refused": refused[-1][:3],
                "only_new": refused[0][:3] if refused[0] != refused[-1] else [],
                "other_counts": sorted(
                    p for p in counts[0].keys() | counts[-1].keys() if counts[0].get(p) != counts[-1].get(p)
                )[:5],
                "peak_mb": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024,
                "workers": type_gate.worker_count(),
            }
        )
        for folder in (head, base):
            subprocess.run(["git", "worktree", "remove", "--force", str(folder)], check=True)
    pytest.fail("\n".join(f"REPLAY {json.dumps(row)}" for row in rows) + f"\nREPLAY cpus {os.cpu_count()}")

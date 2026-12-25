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
    ("390b1ca0c0bef8bd207c58c3046b3dbcc3b0ca08", "75851effa84b2e11a32ff623272affc3e9eb83d2", "FAILURE"),
    ("8571f2a9055ab3ae619a9d142434001e721015e0", "c0470658a3bfc0fb994617dce4e5d4891731235b", "SUCCESS"),
    ("0c8eeeb2df2a64975b06d3b808793904d890b15b", "7c78bd2a554ffa27eb17f56e48ce219554af8006", "SUCCESS"),
    ("4906faf1dce7db8a3e04394e6829d21b9cd8badf", "ebdc133f7e86d61032470b7623497a9469ad987d", "SUCCESS"),
    ("6de6ecec98772b77f6cab5afb9f713bcab9777af", "af8e595ec85916c68215c206b3dd5705b5d2f396", "SUCCESS"),
    ("af5fb0f89345000429315025e8c8a06d4bf785b5", "ad5851bccec37bd0674314605ab222507bd83973", "SUCCESS"),
    ("a222a8fb1a16f5e18f35cb37962e21461cb994d1", "ad5851bccec37bd0674314605ab222507bd83973", "SUCCESS"),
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

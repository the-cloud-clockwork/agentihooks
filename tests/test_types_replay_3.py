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
    ("934ba6bac7bc3e8a335d9148def60722372fad2f", "9195c347d1be3525b14c277ea1a8d1595353b047", "SUCCESS"),
    ("49af789582a083dfff728d9bc800b62f9f3cedc8", "c0470658a3bfc0fb994617dce4e5d4891731235b", "SUCCESS"),
    ("fed3cd17024d78f0239adb727acf59558bba4156", "ad5851bccec37bd0674314605ab222507bd83973", "SUCCESS"),
    ("7b7e2ca1a7e1f85b31d84d7740fedf71949c8e6b", "af8e595ec85916c68215c206b3dd5705b5d2f396", "SUCCESS"),
    ("7dab4a79e934d378ee22f5d3aa8a0b2f46853243", "3f67078d5d6cae8fc549481726bd5d4be2fef35f", "SUCCESS"),
    ("1cb408c8e37783b8fbbf0f1eaf7c8cd23087b2bb", "50fae5e432008ba5c160209760a7139a3358a7ff", "SUCCESS"),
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

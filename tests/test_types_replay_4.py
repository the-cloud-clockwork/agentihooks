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
    ("eedd94e06b231716971f44bfdc14e3c6d1c3542f", "069b319ee638fe4f095f8225657ed8a6df46c596", "SUCCESS"),
    ("22dfc304259832d5e2000b190691a0618133beb7", "12f19637e0be0e392f715fa84b0a8c7de20d6f17", "SUCCESS"),
    ("282cd57de4f5746ad0628a97985df4613df8415c", "ebdc133f7e86d61032470b7623497a9469ad987d", "SUCCESS"),
    ("bd4ced4e141695db4ea5209382b93dd58e0320f7", "f43f383b4458e8edee1a154d27f54d79cf0a068e", "SUCCESS"),
    ("8df5b28fd87c1853b7689e8d674f5bcb0afeeb85", "275454bdf9889d572db4113079e7b0856a725314", "SUCCESS"),
    ("ae80965be671231d0b1e81910d001963e31f1b51", "45b1658b8e45538c9adace13c5f728aa44400585", "SUCCESS"),
    ("7fa7bbb0e5f79a752a9e05833bdb1a736031cf73", "ad5851bccec37bd0674314605ab222507bd83973", "SUCCESS"),
    ("32f1a76503491a7e68b2df7bed13fae0dcd1f070", "368f532827be2d7ba0f09ee3494127de6726d50e", "SUCCESS"),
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

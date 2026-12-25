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
    ("1e432ec72e10afdae327cd69f216a1d5266bde8e", "069b319ee638fe4f095f8225657ed8a6df46c596", "SUCCESS"),
    ("2f5665278f1a57212aaa149cc66696f3af6dbf7d", "3d334412869ce0c0884a5688734f57db0a7bbd6f", "SUCCESS"),
    ("89cd459776848612e433a221698fb00c55056d9b", "3f67078d5d6cae8fc549481726bd5d4be2fef35f", "SUCCESS"),
    ("31c4115d1f2e668b4defc18109025e2280a4b859", "a2963c83e76ae549c852498b4e00fa9304d85b0a", "SUCCESS"),
    ("9f8098ea32faea1bc9805fe5f25487e55cdf0ed6", "b2db5feddc3f6cc9fb19a48f8b11c5126b449bd1", "SUCCESS"),
    ("ac6ab0184032a663b587d24f70e47172634d63f4", "ebdc133f7e86d61032470b7623497a9469ad987d", "SUCCESS"),
    ("9d470b13e91b0a4bb73da21c0ccbb62e562938f7", "ad5851bccec37bd0674314605ab222507bd83973", "SUCCESS"),
    ("7d05a1f0e3297e429cd6b989952223b94d6100f5", "209e5f1e6fb8b69cb99771b81d27ca49748754d4", "SUCCESS"),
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

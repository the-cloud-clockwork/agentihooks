"""Throwaway, never landed: the earlier type checks of 25 December counted both ways."""

import json
import os
import resource
import subprocess
import time
from pathlib import Path

import pytest

from scripts import type_gate

HEADS = [('e779b6a33f816c9961e633ee82ebd45e687eb9dd', '50fae5e432008ba5c160209760a7139a3358a7ff', 'FAILURE'), ('b72e27620cf0e6da09d0b86f3f503f5aff6f458a', 'c61df7ed7f2b06e94bfbcb541a0b9c7de5ddecb5', 'FAILURE'), ('28dcfb06e266ab7e493ff2f7cf2a4b19c4cb5ffa', '275454bdf9889d572db4113079e7b0856a725314', 'FAILURE'), ('e0f562f4b419ac560df813608cbf2bfaddf67499', 'd7f33a8b73a01e961f7aeca6d20ebdd5cd16e03d', 'FAILURE'), ('af8e595ec85916c68215c206b3dd5705b5d2f396', '9195c347d1be3525b14c277ea1a8d1595353b047', 'SUCCESS'), ('eedd94e06b231716971f44bfdc14e3c6d1c3542f', '069b319ee638fe4f095f8225657ed8a6df46c596', 'SUCCESS'), ('6f499231924d25a7d946ffcf308294d22854ec68', 'c0470658a3bfc0fb994617dce4e5d4891731235b', 'SUCCESS'), ('49af789582a083dfff728d9bc800b62f9f3cedc8', 'c0470658a3bfc0fb994617dce4e5d4891731235b', 'SUCCESS'), ('ac6ab0184032a663b587d24f70e47172634d63f4', 'ebdc133f7e86d61032470b7623497a9469ad987d', 'SUCCESS'), ('9d470b13e91b0a4bb73da21c0ccbb62e562938f7', 'ad5851bccec37bd0674314605ab222507bd83973', 'SUCCESS'), ('7d05a1f0e3297e429cd6b989952223b94d6100f5', '209e5f1e6fb8b69cb99771b81d27ca49748754d4', 'SUCCESS')]
BUDGET_S = 690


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
        for way in (lambda: type_gate.compared(head, files, allowed), lambda: type_gate.settled(head, type_gate.measure(head, files), allowed)):
            start = time.monotonic()
            found = way()
            seconds.append(round(time.monotonic() - start, 1))
            counts.append(found)
            refused.append(sorted(path for path, count in found.items() if count > allowed.get(path, 0)))
        rows.append(
            {
                "head": sha[:10], "was": conclusion, "graded": len(files), "new_s": seconds[0], "old_s": seconds[1],
                "same_refused": refused[0] == refused[1], "refused": refused[1][:3], "only_new": refused[0][:3] if refused[0] != refused[1] else [],
                "other_counts": sorted(p for p in counts[0].keys() | counts[1].keys() if counts[0].get(p) != counts[1].get(p))[:5],
                "peak_mb": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024, "workers": type_gate.worker_count(),
            }
        )
        for folder in (head, base):
            subprocess.run(["git", "worktree", "remove", "--force", str(folder)], check=True)
    pytest.fail("\n".join(f"REPLAY {json.dumps(row)}" for row in rows) + f"\nREPLAY cpus {os.cpu_count()}")

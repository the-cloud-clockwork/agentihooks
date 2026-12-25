"""Throwaway, never landed: the earlier type checks of 25 December counted both ways."""

import json
import os
import resource
import subprocess
import time
from pathlib import Path

import pytest

from scripts import type_gate

HEADS = [('4283f3d274b6eabbe910df8c9010498690dd391b', '96181566d2f1dbdb1a41b3d77a105336df11e484', 'FAILURE'), ('390b1ca0c0bef8bd207c58c3046b3dbcc3b0ca08', '75851effa84b2e11a32ff623272affc3e9eb83d2', 'FAILURE'), ('60f9f31c41fe033dbecb7a6d22ea5157f741e0df', '96181566d2f1dbdb1a41b3d77a105336df11e484', 'FAILURE'), ('934ba6bac7bc3e8a335d9148def60722372fad2f', '9195c347d1be3525b14c277ea1a8d1595353b047', 'SUCCESS'), ('1e432ec72e10afdae327cd69f216a1d5266bde8e', '069b319ee638fe4f095f8225657ed8a6df46c596', 'SUCCESS'), ('8571f2a9055ab3ae619a9d142434001e721015e0', 'c0470658a3bfc0fb994617dce4e5d4891731235b', 'SUCCESS'), ('4808bf65c0af5bbfdd47e72a75f8eea0752d6590', '3f67078d5d6cae8fc549481726bd5d4be2fef35f', 'SUCCESS'), ('8df5b28fd87c1853b7689e8d674f5bcb0afeeb85', '275454bdf9889d572db4113079e7b0856a725314', 'SUCCESS'), ('7b7e2ca1a7e1f85b31d84d7740fedf71949c8e6b', 'af8e595ec85916c68215c206b3dd5705b5d2f396', 'SUCCESS'), ('dfba17938c83cd2323fed8a0414264d5297304c2', '512d998d3bdd66dbd90c7d2674cd2b4233fa2715', 'SUCCESS'), ('109f401322fad508c5d49751f1b18a12c41d4906', '8555ece2c53ec202ea11d4f041a140018e23843e', 'SUCCESS')]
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

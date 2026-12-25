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
    ("60f9f31c41fe033dbecb7a6d22ea5157f741e0df", "96181566d2f1dbdb1a41b3d77a105336df11e484", "FAILURE"),
    ("6f499231924d25a7d946ffcf308294d22854ec68", "c0470658a3bfc0fb994617dce4e5d4891731235b", "SUCCESS"),
    ("1e50b6354baea87c86b7915e70595d021d3fb8a3", "ad5851bccec37bd0674314605ab222507bd83973", "SUCCESS"),
    ("1586a7acd3189c6fb2eb9afd08096b72a3312a1f", "52968da554fbc2b7cdeeca5c5350cb2fcd1971cb", "SUCCESS"),
    ("4808bf65c0af5bbfdd47e72a75f8eea0752d6590", "3f67078d5d6cae8fc549481726bd5d4be2fef35f", "SUCCESS"),
    ("0cbd9c0d1c2e704f0116194d2fe51eb1f6a65497", "0acbd5abe654595ab4512ffe8d92ab6278b4abe7", "SUCCESS"),
    ("4f0bce366632ee24c9d1ab2302cd4316275c8737", "af8e595ec85916c68215c206b3dd5705b5d2f396", "SUCCESS"),
    ("dfba17938c83cd2323fed8a0414264d5297304c2", "512d998d3bdd66dbd90c7d2674cd2b4233fa2715", "SUCCESS"),
    ("a9fecea91a028d1c6449bf031b6bf89623245c30", "ad5851bccec37bd0674314605ab222507bd83973", "SUCCESS"),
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

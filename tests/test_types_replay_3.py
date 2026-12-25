"""Throwaway, never landed: the earlier type checks of 25 December counted both ways."""

import json
import os
import resource
import subprocess
import time
from pathlib import Path

import pytest

from scripts import type_gate

HEADS = [('a2fed84671261e314022c20df563da13d81259ff', '9195c347d1be3525b14c277ea1a8d1595353b047', 'SUCCESS'), ('27ac7605c70443d4c14b102233270df918c345db', 'a2963c83e76ae549c852498b4e00fa9304d85b0a', 'SUCCESS'), ('3f79527a16fd50fb7687e5699311659aa2ca23e4', '96181566d2f1dbdb1a41b3d77a105336df11e484', 'SUCCESS'), ('3ef6f10d83a825b25f6de395bed29afe0ddfe639', '75851effa84b2e11a32ff623272affc3e9eb83d2', 'SUCCESS'), ('bd4ced4e141695db4ea5209382b93dd58e0320f7', 'f43f383b4458e8edee1a154d27f54d79cf0a068e', 'SUCCESS'), ('fb8cbf101bb38a268861b6e723cc426b6bcf9875', 'a2963c83e76ae549c852498b4e00fa9304d85b0a', 'SUCCESS'), ('fed3cd17024d78f0239adb727acf59558bba4156', 'ad5851bccec37bd0674314605ab222507bd83973', 'SUCCESS'), ('0cbd9c0d1c2e704f0116194d2fe51eb1f6a65497', '0acbd5abe654595ab4512ffe8d92ab6278b4abe7', 'SUCCESS'), ('4f0bce366632ee24c9d1ab2302cd4316275c8737', 'af8e595ec85916c68215c206b3dd5705b5d2f396', 'SUCCESS'), ('af5fb0f89345000429315025e8c8a06d4bf785b5', 'ad5851bccec37bd0674314605ab222507bd83973', 'SUCCESS'), ('1cb408c8e37783b8fbbf0f1eaf7c8cd23087b2bb', '50fae5e432008ba5c160209760a7139a3358a7ff', 'SUCCESS'), ('a9fecea91a028d1c6449bf031b6bf89623245c30', 'ad5851bccec37bd0674314605ab222507bd83973', 'SUCCESS')]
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

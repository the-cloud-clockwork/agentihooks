"""Throwaway, never landed: the earlier type checks of 25 December counted both ways."""

import json
import os
import resource
import subprocess
import time
from pathlib import Path

import pytest

from scripts import type_gate

HEADS = [('60c42a6cd55a8d60b5afba5f4813ce4f9d397162', '36eba474356ccf2f6fd2da517e8857fda5b4d676', 'FAILURE'), ('02a3f25c47147f1729c11dfd15f297354993b9db', '368f532827be2d7ba0f09ee3494127de6726d50e', 'FAILURE'), ('4d8aebf013432c6a1d85ba9321a1e091d9ff2c08', '6a6161372cb541a27f5c8746fece2fdc50142172', 'FAILURE'), ('ad5851bccec37bd0674314605ab222507bd83973', '9195c347d1be3525b14c277ea1a8d1595353b047', 'SUCCESS'), ('8078988e278d28f7029bcabb7f26e1e38a8cbfa9', '069b319ee638fe4f095f8225657ed8a6df46c596', 'SUCCESS'), ('7f8261aedb1ced6355261eb0d23c34c87a534643', '1a4b700e7b1e764c68684d1ee5bb53e93101563d', 'SUCCESS'), ('1e50b6354baea87c86b7915e70595d021d3fb8a3', 'ad5851bccec37bd0674314605ab222507bd83973', 'SUCCESS'), ('1586a7acd3189c6fb2eb9afd08096b72a3312a1f', '52968da554fbc2b7cdeeca5c5350cb2fcd1971cb', 'SUCCESS'), ('9f8098ea32faea1bc9805fe5f25487e55cdf0ed6', 'b2db5feddc3f6cc9fb19a48f8b11c5126b449bd1', 'SUCCESS'), ('60f4eb871c6cd4e53f6cb5b7392cccf1bb75c4c5', 'd7f33a8b73a01e961f7aeca6d20ebdd5cd16e03d', 'SUCCESS'), ('6de6ecec98772b77f6cab5afb9f713bcab9777af', 'af8e595ec85916c68215c206b3dd5705b5d2f396', 'SUCCESS'), ('7dab4a79e934d378ee22f5d3aa8a0b2f46853243', '3f67078d5d6cae8fc549481726bd5d4be2fef35f', 'SUCCESS')]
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

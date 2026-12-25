"""Throwaway, never landed: the earlier type checks of 25 December counted both ways."""

import json
import os
import resource
import subprocess
import time
from pathlib import Path

import pytest

from scripts import type_gate

HEADS = [('4678b58e9b57cb6dd547d77dcaf87170c79ebd37', 'aaaccb7ee334c5a6e97b960260bd2d62e1272b16', 'FAILURE'), ('289e76ba02a5d27eddbcfd9f3a09a7607b6803f5', 'ad5851bccec37bd0674314605ab222507bd83973', 'FAILURE'), ('e385aeace0134ab0e0e68e32b48f422997ff0e59', '9195c347d1be3525b14c277ea1a8d1595353b047', 'SUCCESS'), ('2bf2f9ddbb449ad9fe42bf7bc22cf9b8d25944f1', '96181566d2f1dbdb1a41b3d77a105336df11e484', 'SUCCESS'), ('22dfc304259832d5e2000b190691a0618133beb7', '12f19637e0be0e392f715fa84b0a8c7de20d6f17', 'SUCCESS'), ('282cd57de4f5746ad0628a97985df4613df8415c', 'ebdc133f7e86d61032470b7623497a9469ad987d', 'SUCCESS'), ('31c4115d1f2e668b4defc18109025e2280a4b859', 'a2963c83e76ae549c852498b4e00fa9304d85b0a', 'SUCCESS'), ('ae80965be671231d0b1e81910d001963e31f1b51', '45b1658b8e45538c9adace13c5f728aa44400585', 'SUCCESS'), ('efc830376b404ba0c15e0c168920043dc0bc66c4', 'af8e595ec85916c68215c206b3dd5705b5d2f396', 'SUCCESS'), ('71ce285c7fd6eb921e029393153fea4cb5131493', '1a4b700e7b1e764c68684d1ee5bb53e93101563d', 'SUCCESS'), ('a222a8fb1a16f5e18f35cb37962e21461cb994d1', 'ad5851bccec37bd0674314605ab222507bd83973', 'SUCCESS')]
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

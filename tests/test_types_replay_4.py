"""Throwaway, never landed: the earlier type checks of 25 December counted both ways."""

import json
import os
import resource
import subprocess
import time
from pathlib import Path

import pytest

from scripts import type_gate

HEADS = [('766ed0c83c4632bad126bd4f30ba508a2db39483', 'ebdc133f7e86d61032470b7623497a9469ad987d', 'FAILURE'), ('20947588a3406f821b10d36115a9ae805650c3c4', '34ee754c317efd3ebee4aa4c2d215fa8bc97be7b', 'FAILURE'), ('783d4772ed5bcd00e5b081136a62937b04fab58d', '3d334412869ce0c0884a5688734f57db0a7bbd6f', 'FAILURE'), ('96181566d2f1dbdb1a41b3d77a105336df11e484', '9195c347d1be3525b14c277ea1a8d1595353b047', 'SUCCESS'), ('cadeefd611e4865b2c0d1b3c84fe252253c0a067', '96181566d2f1dbdb1a41b3d77a105336df11e484', 'SUCCESS'), ('2f5665278f1a57212aaa149cc66696f3af6dbf7d', '3d334412869ce0c0884a5688734f57db0a7bbd6f', 'SUCCESS'), ('89cd459776848612e433a221698fb00c55056d9b', '3f67078d5d6cae8fc549481726bd5d4be2fef35f', 'SUCCESS'), ('0c8eeeb2df2a64975b06d3b808793904d890b15b', '7c78bd2a554ffa27eb17f56e48ce219554af8006', 'SUCCESS'), ('4906faf1dce7db8a3e04394e6829d21b9cd8badf', 'ebdc133f7e86d61032470b7623497a9469ad987d', 'SUCCESS'), ('7fa7bbb0e5f79a752a9e05833bdb1a736031cf73', 'ad5851bccec37bd0674314605ab222507bd83973', 'SUCCESS'), ('32f1a76503491a7e68b2df7bed13fae0dcd1f070', '368f532827be2d7ba0f09ee3494127de6726d50e', 'SUCCESS')]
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

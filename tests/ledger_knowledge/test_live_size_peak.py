"""Proof run only, never landed: the refresh of the warm job on an empty index at the live ledger's chunk count."""

import os
import subprocess
import sys
import warnings
from pathlib import Path

CHUNKS = 179_456
CHILD = f"""
import sys
from pathlib import Path
from scripts.ledger_knowledge.chunks import Chunk
from scripts.ledger_knowledge.index import HashEmbedder, KnowledgeIndex

def high():
    return int(next(l for l in open("/proc/self/status") if l.startswith("VmHWM")).split()[1]) // 1024

def text(a):
    return " ".join(f"w{{a * w % 9973}}" for w in range(1, 61))

chunks = [Chunk(f"n{{a}}#0", f"n{{a}}", "", "note", "n", text(a)) for a in range({CHUNKS})]
path = Path(sys.argv[1])
before = high()
found = KnowledgeIndex(path, HashEmbedder()).refresh(chunks, 1)
print(before, high(), path.stat().st_size >> 20, found.added)
"""


def test_the_first_refresh_at_live_size_stays_small(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-c", CHILD, str(tmp_path / "k.sqlite3")],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path.cwd())},
    )
    assert done.returncode == 0, (done.returncode, done.stderr[-500:])
    before, peak, size, added = map(int, done.stdout.split())
    said = f"LIVE SIZE: before {before} MiB, peak {peak} MiB, file {size} MiB, stored {added}"
    warnings.warn(said, stacklevel=1)
    assert added == CHUNKS
    assert peak - before < 256, said

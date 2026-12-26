"""Measure the memory the lab scheduler takes to answer repeated expansions from one stored dependency manifest.

`python -m scripts.ci_lab.manifest_measure PACKED --commit SHA [--expansions N]` stores the packed manifest file of
that commit and one outside note in a temporary object folder, asks `scheduler.StoredManifests` for it once per
expansion, each answer dropped before the next, and prints one JSON object: the expansions, the highest resident set
size of the process in bytes and, over a second untouched `StoredManifests`, the peak and the remaining bytes
tracemalloc traced. The resident size is read before tracing starts, so it leaves out the memory of tracing itself.
"""

import argparse
import json
import resource
import sys
import tempfile
import tracemalloc
from collections.abc import Sequence
from pathlib import Path

from scripts.ci_lab import scheduler
from scripts.ci_lab.objects import LocalObjects, Objects, manifest_folder

EXPANSIONS = 8
REPO = "measured/manifest"
KIB = 1024


def unfetched(slug: str, commits: Sequence[str]) -> tuple[str, bytes] | None:
    """Stand in for the manifest search: the measured manifest is stored, so no other is known."""
    return None


def expand(objects: Objects, commit: str, expansions: int) -> scheduler.StoredManifests:
    """Ask new stored manifests for the commit's manifest once per expansion and return them, or raise ValueError when
    they answer none."""
    stored = scheduler.StoredManifests(objects, unfetched)
    for _ in range(expansions):
        if stored(REPO, [commit]) is None:
            raise ValueError(f"no manifest stored for {commit}")
    return stored


def measure(packed: Path, commit: str, expansions: int = EXPANSIONS) -> dict[str, int]:
    """Return the expansions and the resident, traced peak and traced remaining bytes they took."""
    with tempfile.TemporaryDirectory() as folder:
        objects = LocalObjects(Path(folder))
        objects.write_once(f"{manifest_folder(REPO)}{commit}.json", packed.read_bytes())
        scheduler.note_outside(objects, REPO, commit, ["tests/test_measured.py"], ["docs/measured.md"])
        expand(objects, commit, expansions)
        resident = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * KIB
        tracemalloc.start()
        try:
            kept = expand(objects, commit, expansions)
            remaining, peak = tracemalloc.get_traced_memory()
            del kept
        finally:
            tracemalloc.stop()
    return {"expansions": expansions, "max_rss": resident, "traced_peak": peak, "traced_kept": remaining}


def main(argv: Sequence[str] | None = None) -> int:
    """Print the measurement of one packed manifest file as JSON."""
    parser = argparse.ArgumentParser(prog="manifest_measure", description=__doc__)
    parser.add_argument("packed", type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--expansions", type=int, default=EXPANSIONS)
    args = parser.parse_args(argv)
    print(json.dumps(measure(args.packed, args.commit, args.expansions)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

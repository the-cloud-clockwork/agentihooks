"""Live check that the mutation jobs live in one workflow: Proofs holds all of them and Tests only the job that starts
them."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
START = "test.yml/mutation-start"
HELD = {
    f"proofs.yml/{job}"
    for job in (
        "mutation-stats-seed",
        "mutation-plan",
        "gate-mutation-stats",
        "mutation-refine",
        "mutation-probe",
        "mutation-replan",
        "mutation-shard",
        "gate-mutation",
    )
}


def misplaced(root: Path = ROOT) -> list[str]:
    """Name the mutation jobs Tests holds and Proofs lacks by the class table, read at the root or from dev where a
    package ships no table."""
    from scripts.ci_runner_classes import TABLE
    from scripts.feature_checks import pages_from_home

    table = root / TABLE
    text = table.read_text() if table.is_file() else pages_from_home.read(pages_from_home.CLASSES)
    jobs = json.loads(text).keys()
    return sorted({job for job in jobs if job.startswith("test.yml/mutation") and job != START} | (HELD - jobs))


def single(root: Path = ROOT) -> bool:
    """Whether every mutation job is in Proofs and none is in Tests."""
    return not misplaced(root)

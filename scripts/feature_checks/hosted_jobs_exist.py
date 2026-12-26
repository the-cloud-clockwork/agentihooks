"""Live check that every job the installed list keeps on a hosted machine is still a job of some workflow."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def gone(root: Path = ROOT) -> list[str]:
    """Name the listed jobs that the class table lacks, read at the root or from dev where a package ships no table."""
    from scripts.ci_runner_classes import PINNED_HOSTED, TABLE
    from scripts.feature_checks import pages_from_home

    table = root / TABLE
    text = table.read_text() if table.is_file() else pages_from_home.read(pages_from_home.CLASSES)
    return sorted(PINNED_HOSTED - json.loads(text).keys())


def kept(root: Path = ROOT) -> bool:
    """Whether the installed list names no job whose workflow is gone."""
    return not gone(root)

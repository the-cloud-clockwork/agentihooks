"""Live check that every job of the last green Changelog run ran on the operator's own machines, read from GitHub."""

from scripts.feature_checks import dev_push_at_home

RUNS = f"{dev_push_at_home.REPO}/workflows/changelog.yml/runs?status=success&per_page=1"


def holds() -> bool:
    """Whether at least one job of the last green Changelog run ran and each that ran did so at home."""
    return dev_push_at_home.at_home(RUNS, "green Changelog run")

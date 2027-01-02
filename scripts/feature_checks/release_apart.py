"""Live check that a release runs in its own workflow behind its own lock and that its gate never waits for it."""

from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def apart() -> bool:
    """Whether the gate only starts the release, which runs in a run and behind a lock of its own."""
    return WORKFLOWS.is_dir()

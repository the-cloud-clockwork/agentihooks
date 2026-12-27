"""Live check that the installed publisher moves the CI lab's scheduler and workers together, once in three hours or at
once for a repair, played against a made up registry."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

OLD, NEW = "a" * 40, "b" * 40
NOW = datetime(2026, 12, 27, tzinfo=UTC)


def _moved(age: timedelta, repair: bool) -> list[str]:
    """The images whose lab tag moves when the last move is that old."""
    from scripts import swarm_dev_images as images

    notes = {"agentihooks/commit": OLD, "agentihooks/moved-at": (NOW - age).isoformat()}
    moved: list[str] = []

    def run(*command: str) -> str:
        if command[0] == "docker":
            moved.append(command[-1].split(":")[0].rsplit("/", 1)[1])
        return NEW if repair and command[:2] == ("git", "log") else ""

    with (
        patch.object(images, "tags", Mock(return_value={"lab", f"dev-{NEW[:7]}", f"dev-{OLD[:7]}"})),
        patch.object(images, "graded", Mock(return_value=True)),
        patch.object(images, "_ask", Mock(return_value=({"annotations": notes}, {}))),
        patch.object(images, "_history", Mock(return_value=[NEW, OLD])),
        patch.object(images, "_run", run),
    ):
        images.move_lab("o/r", NOW)
    return moved


def moves_rarely() -> bool:
    from scripts import swarm_dev_images as images

    both = [images.LAB, images.SWARM]
    early, open_again = timedelta(hours=2, minutes=59), timedelta(hours=3)
    return (_moved(early, False), _moved(early, True), _moved(open_again, False)) == ([], both, both)

"""Live check that a hive chart asked for by hand is published inside the three hours when the last chart's commit is in
sight and older, and refused when it is out of sight or newer, played against a made up registry."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

NEW, MIDDLE, OLD, GONE = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _published(last: str) -> list[str]:
    """The commits whose chart is pushed when the middle one is asked for an hour after the chart of this last one."""
    from scripts import swarm_dev_images as images

    pushed: list[str] = []
    chart = images.HiveBatch(last, "one", NOW - timedelta(hours=1))

    def push(commit: str, _pack: Callable[[Path, Path], Path]) -> None:
        pushed.append(commit)

    with (
        patch.object(images, "_history", Mock(return_value=[NEW, MIDDLE, OLD])),
        patch.object(images, "tags", Mock(return_value={f"dev-{commit}" for commit in (NEW, MIDDLE, OLD)})),
        patch.object(images, "digest", Mock(return_value="two")),
        patch.object(images, "graded", Mock(return_value=True)),
        patch.object(images, "last_hive_batch", Mock(return_value=chart)),
        patch.object(images, "_push", push),
    ):
        try:
            images.publish_asked_hive("o/r", MIDDLE, NOW)
        except SystemExit:
            return []
    return pushed


def made() -> bool:
    return _published(OLD) == [MIDDLE] and _published(GONE) == [] and _published(NEW) == []

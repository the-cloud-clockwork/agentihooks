"""Live check that the installed publisher of the dev charts follows a dev without a further push, played against a made
up registry and clock."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

OLD, NEW = "a" * 40, "b" * 40
START = datetime(2026, 12, 24, tzinfo=UTC)


def _published(green: bool) -> list[tuple[str, timedelta]]:
    """The charts a follow of the last push publishes, each with its time since the last chart."""
    from scripts import swarm_dev_images as images

    clock = [START]
    charts: dict[str, Any] = {
        "services": images.Batch(OLD, "one", "one", START),
        "hives": images.HiveBatch(OLD, "one", START),
    }
    pushed: list[tuple[str, timedelta]] = []

    def pack(kind: str) -> Callable[..., Path]:
        def packed(batch: Any, chart: Path, destination: Path) -> Path:
            charts[kind] = batch
            pushed.append((kind, clock[0] - START))
            return destination

        return packed

    def push(commit: str, packed: Callable[[Path, Path], Path]) -> None:
        packed(Path(), Path())

    def pause(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)

    own = {"head_sha": NEW, "run_number": 1, "status": "completed"}
    with (
        patch.object(images, "short_runs", Mock(return_value=[own])),
        patch.object(images, "tags", Mock(return_value={f"dev-{NEW[:7]}", f"dev-{NEW}", f"sha-{NEW}"})),
        patch.object(images, "digest", Mock(return_value="two")),
        patch.object(images, "graded", Mock(return_value=green)),
        patch.object(images, "_history", Mock(return_value=[NEW, OLD])),
        patch.object(images, "last_batch", lambda: charts["services"]),
        patch.object(images, "last_hive_batch", lambda: charts["hives"]),
        patch.object(images, "package", pack("services")),
        patch.object(images, "package_hive", pack("hives")),
        patch.object(images, "_push", push),
        patch.object(images, "move_lab", Mock(return_value=images.Outcome("Lab kept"))),
    ):
        images.follow("o/r", NEW, now=lambda: clock[0], sleep=pause)
    return pushed


def published_once() -> bool:
    """Whether the newest green images are published once, for the services and for the hives, when their waiting time
    ends, and a commit whose short set is red never is."""
    from scripts import swarm_dev_images as images

    due = [("services", images.WINDOW), ("hives", images.HIVE_WINDOW)]
    return _published(True) == due and _published(False) == []

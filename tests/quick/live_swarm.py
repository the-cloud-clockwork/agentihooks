"""One registered quick swarm on the test's own home: a master known by its pane and a worker known by its variables."""

from collections.abc import Mapping
from pathlib import Path

from scripts.quick import member, paths, registry

QUICK_ID = "quick-ab12cd34"
MASTER = f"master@{QUICK_ID}"
WORKER = f"eng-1@{QUICK_ID}"
MASTER_PANE = "w1:p1"
WORKER_PANE = "w1:p2"


def up(folder: Path, environ: Mapping[str, str]) -> None:
    """Register the quick swarm kept in ``folder`` as a live one."""
    seats = (
        registry.Seat(1, "master", MASTER_PANE, "claude", f"{QUICK_ID}-master"),
        registry.Seat(2, "eng-1", WORKER_PANE, "claude", f"{QUICK_ID}-eng-1"),
    )
    registry.save(folder, registry.Swarm(QUICK_ID, "/work", seats))
    paths.create(folder, ["master", "eng-1"])
    paths.register(environ, QUICK_ID, folder)


def stop(folder: Path, environ: Mapping[str, str]) -> None:
    """Take the quick swarm down the way quick stop does."""
    registry.path(folder).unlink()
    paths.unregister(environ, QUICK_ID)


def launched(folder: Path) -> dict[str, str]:
    """The variables a launched worker carries."""
    return {
        member.QUICK_ENV: QUICK_ID,
        member.SEAT_ENV: "eng-1",
        member.DIR_ENV: str(folder),
        "AGENTIHOOKS_AGENT_NAME": f"{QUICK_ID}-eng-1",
    }

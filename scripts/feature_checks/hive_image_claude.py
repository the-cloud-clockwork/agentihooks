"""Live check that the claude the hive image ships, which a fresh home starts, knows the Opus 5.6 name."""

import mmap
from pathlib import Path

LOCK = Path("/opt/swarm-node/versions.lock")
CLAUDE = Path("/usr/local/bin/claude")
MODEL = b"claude-opus-5-6"


def named() -> bool:
    """Whether the image's own claude holds the model name; CannotTell on a machine that runs no worker image."""
    from scripts.swarm.lab_start_check import CannotTell

    if not LOCK.is_file():
        raise CannotTell("cannot tell, this machine does not run the worker image")
    with CLAUDE.open("rb") as binary, mmap.mmap(binary.fileno(), 0, access=mmap.ACCESS_READ) as held:
        return held.find(MODEL) >= 0

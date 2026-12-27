"""The front door lease as its own hive keeps it on disk, so the front door and its slave know without the store whether
they may still act.

The hive's beat writes the file after the store confirmed the renewal, with the boot clock it read before it asked. Only
clock readings of this machine are compared, and a file of an earlier boot has run out.
"""

import json
import os
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

NAME = "front-door-lease.json"
MARGIN_S = 60
LEAST_GRACE_S = 150
BOOT_CLOCK = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


@dataclass(frozen=True)
class Lease:
    """acting is the seat that acted at the renewal, renewed_at the boot clock before it and lasts_s its length."""

    epoch: int
    acting: str
    boot: str
    renewed_at: float
    lasts_s: int


def clock() -> float:
    return time.clock_gettime(BOOT_CLOCK)


def boot() -> str:
    """This boot of the machine, empty where the system does not name it."""
    try:
        return BOOT_ID.read_text().strip()
    except OSError:
        return ""


def lasts_s(grace_s: int) -> int:
    """How long one renewal holds: the grace after which another master takes over, less the margin."""
    return grace_s - MARGIN_S


def path(slug: str) -> Path:
    home = Path(os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    return home / "swarm" / slug / NAME


def write(slug: str, lease: Lease) -> None:
    kept = path(slug)
    kept.parent.mkdir(parents=True, exist_ok=True)
    staged = kept.with_name(f"{NAME}.{os.getpid()}.{threading.get_ident()}")
    staged.write_text(json.dumps(asdict(lease)))
    staged.replace(kept)


def read(slug: str) -> Lease | None:
    """The lease this machine holds, or None when no beat ever wrote one here."""
    try:
        return Lease(**json.loads(path(slug).read_text()))
    except FileNotFoundError:
        return None


def holds(lease: Lease) -> bool:
    return lease.boot == boot() and clock() - lease.renewed_at < lease.lasts_s

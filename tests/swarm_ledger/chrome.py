"""The one place where the tests start Chrome, so its shared memory stays off the runner's drive where memory has room."""

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Playwright

MEMORY = Path("/dev/shm")
ROOM = 512 << 20
DRIVE_FLAG = "--disable-dev-shm-usage"


def in_memory() -> bool:
    """Whether MEMORY has ROOM free. A page whose shared memory runs out of room crashes, so less than that is no room."""
    return MEMORY.is_dir() and shutil.disk_usage(MEMORY).free >= ROOM


def launch(playwright: "Playwright", program: str | None = None) -> "Browser":
    """Chromium, or the program that starts it, without Playwright's own DRIVE_FLAG, which puts shared memory in files
    under /tmp, where MEMORY has room."""
    dropped = [DRIVE_FLAG] if in_memory() else None
    return playwright.chromium.launch(executable_path=program, ignore_default_args=dropped)
